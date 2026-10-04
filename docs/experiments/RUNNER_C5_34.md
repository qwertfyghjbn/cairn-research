# C5-3+C5-4：本地模型合同、行为对照与恢复

本批次保持全离线：容器使用 `network_mode=none`，模型入口仍为每 run 的 Unix socket。
不连接云 API、不下载权重或依赖、不执行真实网络渗透，也不执行真实题 EXE。
C5-3 的真实推理准入当前为 BLOCKED；C5-4 使用确定性假 Provider 和人工文件验收。

## C5-3 的实现与门禁

新增 `experiments/model_proxy/local_contract.py`、`local_provider.py` 和
`experiments/local_model_admission.py`：

- 流式计算已有本地模型公开文件的实际大小和 SHA-256，冻结权重、tokenizer、配置、镜像
  digest 及 adapter/计量软件 SHA-256；真实 adapter 初始化时复核软件身份。
- 候选 Transformers/Qwen2 adapter 只监听所在隔离 namespace 的 loopback；模型加载指定
  本地目录，设置 `local_files_only=True`、`trust_remote_code=False`。不提供任意上游 URL。
- `/cairn/count` 使用推理时相同的 chat template/tokenizer，覆盖 system、历史消息、工具
  schema、tool arguments/results；响应绑定请求 bytes 与计量合同 SHA-256。网关在推理
  准入前据此预留输入，再使用 `max_new_tokens` 约束生成，禁止静默截断 context。
  Pi 文本数组以换行拼接，历史工具参数从 JSON string 解码为 object，以匹配缓存 Qwen2
  模板；原始 HTTP bytes 不改写，计数和生成使用同一派生视图。
- 原 RequestLedger 增加逐请求可信计数预留。失败/取消继续保留预留，实际 usage 未知时
  保持 null；不使用 fixture 的输入上界和价格证明真实推理。
- adapter 支持 JSON 和生成结束后打包的 SSE；后者目前是 buffered SSE，不承诺逐 token
  实时流。工具输出仅解析本地 function tool；贪心解码拒绝不支持的 seed/采样参数。
  断连通过 stopping criteria 请求取消，停止延迟取决于推理 step；尚未真实验收。
- API 费用与硬件成本均为 null；没有费用硬预算的真实合同。声明 seed 不受 Provider 支持。
- `require_admission` 拒绝假 Provider、BLOCKED、未执行真实推理、合同不匹配及失败检查。
  当前没有签发真实模型 profile，也没有放宽现有运行器的离线 fixture 门禁。

本地核验命令（在 repo 根目录的 WSL 环境执行；只检查已有文件和缓存镜像）：

```bash
cairn/.venv/bin/python -m experiments.local_model_admission \
  --model-directory <已有的本地模型目录> \
  --runtime-image <已缓存的镜像@sha256:digest> \
  --output <新的组件证据目录>
```

该入口当前执行权重身份、隔离运行时依赖和清理核验；缺条件返回非零并写 BLOCKED。
即使依赖齐备，也不会只凭包可导入就签发真实准入。真实 JSON/SSE、工具调用、输入/输出
计量、缺失 usage、超时、取消与 CLI 重试全合同仍须执行；adapter 未经真实推理验证。
后续需要提供已准备好的离线推理环境及其固定镜像身份，再完成服务接线和上述真实验收。
不能用宿主开放网络服务或假响应绕过这一步，C5-5 尚不可开始。

## C5-4 的行为对照

```bash
cairn/.venv/bin/python -m experiments.c54_observed --output <新的对照证据目录>
```

单 Worker 使用 `fixture:c5-tools`；双 Worker 使用 `fixture:c5-concurrent`，预算为
`c54-fixture`，seed 为 42。假 Provider 固定发出 read/bash/write，只处理人工 PE 字节
与公开人工 Python 文件。双 Worker 的 0.2 秒响应延迟是冻结的受控重叠窗口。

reference 关闭 `observed_client` 与 `ObservedBackend`，保留原有 Cairn 客户端调用；双方
使用相同受限 owned backend、BudgetPiDriver、网络、资源与外部采集。实际 Docker exec
命令由相同的独立入口记录，凭据脱敏；Pi 原始 session、请求/响应和 prompt 哈希归档。
比较范围仅覆盖该固定受限文件环境，不能解释为全局 V0 或无采集执行的等价性。

原始 artifact 不做规范化。派生比较明确声明 Pi 当前时间、session/toolCall IDs、Cairn
临时图路径 UUID 及并发记录顺序等差异；多 Worker 主要核对图语义和实际工具 session
并发。短模型请求是否重叠另作观测值，不作为必然事件；共享预算并发准入由原子性测试验证。
耗时、侧录字节和模型预算分别列示，单轮时间差不能作为可推广的性能开销结论。

## C5-4 的恢复机制

每个离线 run 在输出目录的父目录建立 `.cairn-recovery/<run_id>/`，权限限制在研究侧：

1. 不可覆盖的 owner 双副本保存随机 nonce、boot ID 和 supervisor 的 PID/start_ticks。
2. 创建资源前先落盘 immutable plan；Docker 标签绑定 nonce、run 与 plan SHA-256。
   创建后记录实际 ID。JSONL journal 具有 sequence/hash chain；损坏不修复、不续写。
3. 独立 watchdog 不属于正常 RunProcessScope 清理集合；supervisor SIGKILL 后仍可恢复。
   子服务使用 parent-death signal；进程按 PID/start_ticks/boot 核验，并通过 pidfd 发信号。
   watchdog 提前退出使运行停止并记录基础设施失败；正常 watchdog 收尾和清理结论先于
   run 发布，不会在发布成功结论后才发现 watchdog 清理失败。
4. Gateway 只接受持续增长的私有租约 sequence；失联约 4 秒关闭准入、取消在途请求。
   即使 supervisor 和 watchdog 同时丢失，Gateway 也会停止模型入口。
5. 恢复核验名称、nonce、plan、已记录 ID、镜像、网络和挂载，再清理本 run 的资源。
   创建已完成但 ID 尚未落盘时，通过已落盘 plan 和标签验证发现；不同 nonce 的同名
   资源拒绝删除。不执行全局 prune。
6. 恢复报告与可取得的网关脱敏审计另存 `recoveries/`；不续跑、不续写原 run，不把
   SIGKILL 后的未发布目录重新发布。owner/plan 无法证实时保留资源并报告失败。

故障测试的 bytes 不变核对覆盖已经落盘的 run 文件和 artifact；排除尚在终止的私有
`_runtime` 工作区。子服务终止期间可能继续追加其私有日志；这些文件不是已发布证据。

手动恢复入口（supervisor 与 watchdog 均已退出后）：

```bash
cairn/.venv/bin/python -m experiments.runtime.recovery recover --journal <journal目录>
```

进程记录使用 owner nonce 的 HMAC；损坏时不发送信号，也不声称进程已全部回收。
journal 链损坏可以使用未损坏的 immutable owner/plan 恢复容器；两份合法 owner 冲突
时拒绝恢复。恢复目录属于私有运维记录，不能复制进 Worker 或公开模型输入。

故障矩阵命令：

```bash
cairn/.venv/bin/python -m experiments.c54_recovery_smoke --output <新的故障证据目录>
```

覆盖 supervisor SIGKILL、journal 截断、watchdog+supervisor 丢失时的租约关闭、dispatcher
退出、Gateway 退出、watchdog 单独退出、volume/Worker 创建后但 ID 落盘前中断及同名
不同 nonce 保护。watchdog 注入退出时清理保障标记失败，但容器实际删除仍须独立通过。
这是本机进程/容器故障证据；未验证主机真实掉电或 Docker daemon 故障下的耐久性。
