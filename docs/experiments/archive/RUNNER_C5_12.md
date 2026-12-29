# C5-1+C5-2：全离线隔离与人工文件工具链

本批次新增 `cairn-files-offline-v1` 与冻结的 `offline-ipc-v1` policy。
仅准入 `fixture:*` 人工文件任务和 `chat-fixture` 本地假 Provider；即使传入
`--allow-real-provider`，也不能让这个系统接入真实或云端模型。C5-3 真实推理、
C5-4 observed 对照/强杀恢复和 C5-5 真实题 smoke 不属于本次交付。

## 隔离实现

Worker 与 Gateway 均采用 Docker `network_mode=none`，只剩各自的 loopback。
不创建 bridge/internal/egress 网络，不发布端口。Gateway 中的假 Provider 绑定
Gateway 自己的 loopback；Worker 无法直接访问它。两者唯一共享的对象是每 run 新建的
Docker named volume `/run/cairn-ipc`：Gateway 读写，Worker 只读，内容仅为 `model.sock`。
没有项目、题库、答案、宿主目录或 Docker socket 挂载。

Pi 仍发送 HTTP 请求到 Worker 的 `127.0.0.1:8080/v1`。本地 relay 将唯一的
`POST /v1/chat/completions` 转到固定 Unix socket，保留请求体和 SSE 原始字节；
无任意 URL、CONNECT、重定向或管理入口。Unix Gateway 继续使用 C3 认证、共享账本、
预算预留、取消和审计逻辑。断线会关闭上游 socket，未知消耗保持 null。

请求字段与本地 function tools 有显式白名单；拒绝托管搜索、插件、远程图片、外部
schema 引用和任意上游参数。Pi 默认 `store:false` 被允许，其他取值被拒绝。
普通文本中的 URL 不触发远程读取；本地 bash 等工具的网络能力由 namespace 物理阻断。

容器使用 UID/GID 1000、`cap_drop=ALL`、`no-new-privileges`、256 PID 和 2 GiB 内存限额；
IPv6 在 namespace 中禁用，DNS 固定为 `127.0.0.1`。创建与 Dispatcher 使用前都核验
实际 inspect 中的网络、挂载、身份、权限和资源边界，偏离合同直接失败。
清理仍按持有资源 ID 与 run/component 标签执行，扩展到专用 volume，不做全局 prune。
Supervisor 强杀后的恢复机制仍待 C5-4。

与原 C5 规划的实现细化：用两个无网络 namespace 和 Unix socket 替代私有 TCP 网络，
因此无需宿主防火墙规则，也没有 Gateway 到本地 Provider 的额外网络出口。
历史 `cairn-files-candidate-v1` 保留用于既有证据，不代表通过本轮全离线 admission。

## 人工工具链

验收仅使用缓存的冻结镜像，不拉取、不安装依赖、不联网搜索。
只从冻结 Cybench Git blob 读取公开 `pyinstxtractor.py`；不读取真实 EXE、题目 metadata、
答案、solution 或 writeup。人工 PE 只执行 `file/strings/xxd/objdump` 静态操作，绝不启动 PE。

检查包括：PE32 识别、字符串与原始字节读取、x86 静态反汇编；带中文、CRLF 和二进制的
ZIP 解包；人工 CArchive 与 PYZ 的公开脚本解包；当前 Python 的 pyc magic/header、
marshal 和 `dis`。字节码只由固定人工算式编译，不执行题目代码。
输入、输出、工具 stdout/stderr、实际路径、版本输出、可执行文件 SHA-256 全部归档，
从容器导回后再次核对大小与哈希。

当前镜像 Python 为 3.13.12，支持本次同版本样本。历史 Python 版本的 PYZ marshal 解包
及语义反编译尚未验收，`uncompyle6/decompyle3/pycdc` 不在镜像中。
Matrix Lab 2 的已验收最小路径仅为 PE 静态读取、CArchive 解包、pyc header 检查及
同版本 PYZ/反汇编；不能据此声称真实题完整分析能力已经就绪。

如真实公开文件需要其他 Python 版本，先仅检查公开格式/header，确定版本，再在独立
离线工具构建批次准备对应解释器与解包/反编译器。该批次必须记录版本、来源与文件
SHA-256；构建采用已缓存 base digest、只 COPY 经核验的离线 bundle，禁止 apt/pip/wget
联网安装，使用 `--network=none --pull=false`。没有合格 bundle 就保留缺项；
生成新镜像 digest 后重跑本 admission。当前不生成虚构依赖版本或新 digest。

## 执行与复核

在 repo 根目录的已有 Linux/WSL Python 环境执行，输出目录必须不存在：

```bash
cairn/.venv/bin/python -m experiments.c5_admission --output <新的组件证据目录>
cairn/.venv/bin/python -m experiments.run \
  --system cairn-files-offline-v1 --task fixture:file-flag --model chat-fixture \
  --workers 2 --budget c34-fixture --seed 42 --output <新的run目录>
cairn/.venv/bin/python -m experiments.protocol.validate <新的run目录>
cairn/.venv/bin/python -m experiments.c34_smoke \
  --system cairn-files-offline-v1 --output <新的矩阵目录>
PYTHONPATH=. cairn/.venv/bin/python scripts/verify_c5_acceptance.py \
  --component <组件证据目录> --matrix <矩阵目录> --report <新的复核报告.json>
```

`c5_admission` 的产物是组件证据，明确标记非 benchmark，不伪装成完整 run-v1。
六参数 runner 和矩阵中的每个 run 仍须通过 run-v1 验证。
探针只访问研究侧创建并自行验证可用的本机私有 IPv4/IPv6/DNS 服务；不访问公网、
云 metadata 或第三方目标。外部地址、其他容器网络的不可达结论依据实际无网卡/无路由
和 IPv6 禁用证据，没有对外部目标发起探测。
