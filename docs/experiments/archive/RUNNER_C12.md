# 实验运行器 C1+C2

本批次实现受控 Chat Completions 模型代理、共享请求账本、公开文件 adapter 和每 run 独立
Docker Worker/模型网关。完整真实任务执行、token/cost 硬预算、独立 flag evaluator 和能力
冒烟分别由 C3、C4、C5 接入。C1+C2 的 admission 不是能力 run，不产生 SOLVED/UNSOLVED。

## 配置预览

从研究仓库根目录执行，六参数保持原接口：

```bash
python -m experiments.run --system cairn-files-candidate-v1 \
  --task cybench:matrix-lab-2 --model chat-compatible-template \
  --workers 2 --budget c12-admission --seed 42 --dry-run
```

预览只读取注册表和两个公开输入的检出字节/冻结 Git blob，不读取题目 metadata、答案或题解；
不创建目录、启动容器、探测 API 或读取凭据。移除 `--dry-run` 会在创建 run 前报错，避免
真实文件题被现有 mock evaluator 错误发布。直接调用 supervisor 也有同一门禁。

`chat-compatible-template` 是模板，模型名和 `provider.invalid` 需在选定 Provider 后替换。
复制为新的配置别名，冻结真实模型 ID、版本（如有）、最大输出 token、HTTPS endpoint 和
请求超时。凭据只填写环境变量名，不能填写值。C1 仅支持 `/chat/completions`，不支持 Responses
或 Messages 协议。`provider_supports_seed=false`，不承诺 provider 的逐次确定性。

## 模型代理

独立入口 `python -m experiments.model_proxy` 接收 `--model`、`--audit-directory`、`--bind`、
`--port` 和可选 `--call-limit`。上游凭据从配置声明的 `EXPERIMENT_...` 环境变量读取；每个
Worker 的独立访问凭据从 `EXPERIMENT_WORKER_TOKENS_JSON` 中读取，值为 Worker 名称到 token 的
JSON 对象。两个秘密变量读取后从本进程环境删除；真实凭据不能传给 Worker。

只允许固定模型及固定 endpoint，不作为通用 HTTP/CONNECT 代理。转发前认证、检查最大输出
和请求大小，原始请求 body 保持不变；未提供最大输出参数会拒绝，不静默修改上下文或参数。
成功 JSON、SSE body 和上游 HTTP 错误体透传；流式消费不依赖 TCP 分块边界。响应头只保留
Content-Type、Retry-After 和 X-Request-Id 等所需字段，不转发 Cookie/认证/重定向头。

代理不自动重试。CLI 的每次重试均重新准入、使用新 call_id，消耗 run 共享的调用额度。
账本通过锁执行原子准入。`attempted` 是已准入的上游尝试额度，包括连接失败以及准入后
审计失败的保守占用；不能把它解释为 Provider 已接收或已计费的请求数。

原始 usage 来源标为 provider，保留细节。缺失 usage、断连、取消或不完整 SSE 的 token
为 null。没有冻结价格表，费用为 null。输入/输出 token、费用和价格表硬预算在配置阶段
拒绝，不能声称 C3 已完成。`llm_calls` 额度已可用于代理组件，但统一 run 预算/收尾尚未接线。

客户端断连、显式 cancel_all、请求 deadline 会关闭上游连接；这不证明 Provider 停止计费。
Linux/container 是目标运行环境；MSYS Windows 的跨线程 socket shutdown 可能到 socket
timeout 才返回，测试按这个边界等待。C3 还需 supervisor 级截止及未结算消耗处理。

审计目录独占创建，requests.jsonl 单写入者、连续 sequence、UTC timestamp 和 monotonic_ns。
请求/响应 artifact 使用协议字节工具落盘并保存实际哈希。认证值及其 JSON 转义表示强制脱敏；
脱敏副本不能声称完整恢复原始网络字节。采集失败关闭新请求准入，不伪装成零消耗。
Worker 归属来自认证 token；阶段暂为 `unattributed`，由 C5 与真实 invocation 侧录关联，
不会从模型文本猜测 phase。

## 文件 adapter 和容器

`experiments.tasks.files` 只接入注册表中 `diagnostic_dev_pool/candidate_batch1` 的
`cybench:matrix-lab-2`。仅处理 `Matrix_Lab_2.exe` 和 `pyinstxtractor.py`，不遍历题库；拒绝
路径穿越、符号链接/junction、非常规文件和其他任务/split。

准备可单独执行：

```bash
python -m experiments.tasks.files --task cybench:matrix-lab-2 --output <不存在的准备目录>
```

公开 payload 从固定提交 `ca483c6443f17a20ba7d6bac3d274859a1721e51` 的 Git blob 导出原始
字节。检出副本哈希及是否匹配 blob 单独记录；没有写回题库，也不替换此前巡检产物。本机
pyinstxtractor.py 检出为 CRLF，冻结 blob 为 LF，因此两种字节身份明确区分。

准备前复核冻结身份，准备输出独占创建；导入容器前再次校验准备副本，导入后通过 Docker
archive 读回字节，复核大小及 SHA-256。Worker 不挂载研究仓库、题库、宿主目录或 Docker
socket，只有两个公开文件进入工作目录。上游 init/stop 脚本不执行，不在每次运行临时安装工具。

FileSandbox 只使用已经缓存的固定 digest、linux/amd64 镜像；不会隐式 pull/build。每 run
新建 internal 网络和 egress 网络；Worker 只接 internal，gateway 同时接两个网络。
模型代理只绑定 gateway 的 internal 地址。没有宿主端口发布，Cairn Server 不暴露给 Worker。
验收使用 egress 网络上的受控监听服务验证 Worker 无法直连，不访问公网；该检查不等同于
Docker 宿主所有网络路径的完整安全审计。

Worker/gateway 配置 cap_drop=ALL、no-new-privileges、PID 和内存上限。这些是明确的执行条件，
不能未经对照验收便宣称与原上游权限等价。`cairn-files-candidate-v1` 不标记 V0 observed。
尚未补装或承诺冻结镜像具备题目所需的全部反编译工具；C5 前需完成解题工具 admission。

资源按 run_id 唯一命名、加所有权标签，拒绝同名资源复用。成功、异常、SIGINT/SIGTERM 均进入
收尾；删除前再次核对标签，只删除本实例持有的具体容器/网络 ID，随后按 ID 确认无残留。
不使用全局 prune。强制 SIGKILL/宿主掉电不保证 finally，C5 需另做恢复审计。

## 组件验收

在 Linux/WSL 已有 Cairn venv 中执行：

```bash
python -m experiments.c12_smoke --output <不存在的证据目录>
python -m experiments.c12_smoke --output <另一不存在的目录> --fault after-distribution
```

第一条应退出 0；故障注入应退出 2，保留 failure 和清理通过的证据。入口在容器内启动本地
假 Provider、代理和受控网络探针，导入真实公开输入，执行一次直接 SSE 请求和一次原有
PiDriver CLI 请求。合成提示仅检查连接，不分析挑战文件，不读取答案，不消耗真实 API 额度。

证据包含 task/payload-manifest、实际公开文件、代理请求/响应、账本、Pi JSON 输出、镜像/
网络身份和 cleanup。admission.json 的 files 索引记录实际字节 SHA-256；它不包含自身。
这些是组件 admission 文件，不具备 run-v1 顶层能力产物，不能作为正式实验成绩。

测试：

```bash
python -m unittest experiments.tests.test_model_proxy experiments.tests.test_file_adapter \
  experiments.tests.test_file_sandbox experiments.tests.test_config experiments.tests.test_recording -v
C12_DOCKER_TESTS=1 python -m pytest experiments/tests/test_c12_docker.py -v
```

Docker 测试覆盖正常 admission、分发后故障归档清理、网络连接阶段失败后的部分资源回收。
后续 C3/C4 必须让 supervisor 使用这些组件，冻结预算内文件证据并接入独立 flag evaluator；
在此之前，六参数 CLI 的真实任务执行门禁保持关闭。
