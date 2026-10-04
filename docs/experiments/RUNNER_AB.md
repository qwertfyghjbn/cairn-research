# 实验运行器 A+B

本批次实现统一 CLI、配置解析、真实 Cairn Server/Dispatcher 的人工 mock 闭环，以及
独立 evaluator、run-v1 归档和外部资源清理。人工 fixture 不属于 benchmark 成绩，
`cairn-mock-v1` 不代表正式 V0 能力评测，也不宣称已完成 V0 observed 等价性验证。

## 使用

从研究仓库根目录运行。Windows 可直接执行 dry-run；实际运行使用已有 Linux/WSL Cairn
Python 环境，不需要 Docker、模型凭据或外部网络。

```bash
python -m experiments.run --system cairn-mock-v1 --task mock:bootstrap \
  --model mock --workers 2 --budget smoke-120s --seed 42 --dry-run

python -m experiments.run --system cairn-mock-v1 --task mock:explore \
  --model mock-concurrent --workers 2 --budget 20s --seed 42
```

本机已有 WSL 环境的 PowerShell 命令：

```powershell
wsl -d Ubuntu-22.04-D -- /mnt/d/cairn-research/research_workspace/cairn/cairn/.venv/bin/python -m experiments.run --system cairn-mock-v1 --task mock:explore --model mock-concurrent --workers 2 --budget 20s --seed 42
```

`--output` 可指定不存在的目录，默认创建 `runs/<新run_id>`。已有目录（包括空目录）拒绝覆盖。
`--config-root` 可选择其他配置目录；配置内容仍须通过 A+B 支持范围及严格字段校验。
dry-run 不创建目录、不启动进程、不调用 API，输出 RunSpec、Dispatcher 配置预览及环境要求。
它不声称实际运行环境健康检查已经通过。

## 当前支持的参数

| 参数 | 支持内容 |
| --- | --- |
| system | `cairn-mock-v1`；local execution、原有 mock prompt 和 MockDriver |
| task | `mock:bootstrap`、`mock:explore`、`mock:reject-completion` |
| model | `mock`（0.15 秒延迟）、`mock-concurrent`（2 秒延迟）、`mock-slow`（30 秒延迟）；均为固定成功输出策略 |
| workers | 正整数；N 个具名 Worker，每个 `max_running=1`，全局及项目上限均为 N |
| budget | `smoke-120s` 或整数 `s/m/h` 简写，例如 `4s`、`30m` |
| seed | 整数；在 Dispatcher 子进程初始化原有 Python random 随机源 |

未知别名、配置拼写错误、非正 worker 数及未实现的预算类型在执行前失败。
真实模型、真实 benchmark TaskAdapter，以及请求/token/cost 限额由后续 C+D 接入；
A+B 不将 mock CLI invocation 伪装成 LLM 请求。因此 mock 的 LLM/tool 调用、token 和费用均为实际零。

`mock:bootstrap` 保留原有 bootstrap 流程。`mock:explore` 是人工双分支 fixture：创建两个
普通 Intent，禁用 bootstrap，验证真实 Explore 和 Reason 路径。其特殊初始化只用于 fixture。
`mock:reject-completion` 故意要求不存在的证据，即使 Cairn completed，evaluator 也应判 UNSOLVED。

## 运行和预算边界

每个 run 拥有独立 Server、SQLite 数据库、Dispatcher、工作目录和日志。Server 自己绑定
loopback 随机端口，避免“探测空闲端口再启动”的竞争窗口。任务准备和 Server 健康检查通过后，
启动 Dispatcher 前开始墙钟预算；Dispatcher 启动耗时计入预算。

截止前最后一次成功取得的图单独归档为 `artifacts/budget-evidence-graph.json`，用于离线评测。
截止后取得的图只能进入最终快照，不能用来补记预算内成功。这种资格判断是保守的：截止前
已经写入 Server、但未被 supervisor 在截止前实际观察到的证据不计成功。

预算耗尽时记录 `budget_exhausted`，把 active Project 停为 stopped，给原有调度循环一次
取消 Worker 的机会，再关闭 Dispatcher/Server，执行已固定的外部 TERM/KILL 清理。
控制请求和清理宽限不延长 evaluator 可使用证据的截止时间。

SIGINT（Ctrl+C）和 SIGTERM 进入相同收尾路径，manifest 标记 interrupted，并使用
`run_interrupted`。强制 SIGKILL、宿主掉电或不可写磁盘无法保证完整收尾；原目录保留，
未通过协议门禁的目录不能作为正式有效 run。

## 证据与身份

顶层产物为 manifest、events、result、metrics、graph_snapshot，以及 artifacts/index。
`_runtime/` 保留本次运行的原始数据库、日志、侧录和工作目录；关键证据另按协议归档到
artifacts，校验 SHA-256 和字节数。目录发布后不能修改或续写。

原有 CairnClient 的写操作返回值和 LocalProcess 生命周期由外部入口侧录，不改动 Cairn
源码、prompt、scheduler 或 Fact/Intent 语义。侧录失败保持业务返回值，并通过独立标记和
日志通知 supervisor：该 run 归类为 protocol_failure。事件由 supervisor 单写入者分配
连续序号；侧录原始时间保留在 payload，不能将中央入队顺序当作未观测的业务因果关系。

Worker 输出归档的是原有 LocalProcess 返回的文本，按 UTF-8 编码保存。该实现不声称恢复
原始 pipe 字节。没有实际观察到的 LLM/tool 调用、Fact 阅读或 worker 使用行为不合成事件。
原始 CLI、Server、Dispatcher 日志的落盘字节直接归档。

`source-identity.json` 保存 Git commit、dirty 状态及实际源码/配置/协议/依赖文件字节指纹；
结束后重新核对，运行期间变化使 run invalid。dirty run 不能仅根据 Git commit 重建。
Resolved RunSpec 和实际 Dispatcher 配置均归档；mock 子进程不继承宿主 API 凭据或代理。

evaluation artifact 记录评测前中央事件/Artifact 写入的墙钟耗时、CPU 时间和 Artifact 字节数。
该统计不包含子进程侧录开销，不作为完整 instrumentation 性能测量；实际运行使用宿主网络，
只有 Server 绑定 loopback，不能把它描述为容器网络隔离。

seed 只保证 Dispatcher 使用指定 random 初始状态。原有 mock 子进程使用自己的随机源，
manifest 明确 `provider_supports_seed=false`，并发时序也不保证逐次一致。

run-v1 的 `time_to_flag_ms` 是从 `run_started` 到离线 evaluator 接受的时间，包含准备和收尾。
本批次不将其用于真实能力速度比较；预算计时点和资格快照时间另保存在 evaluation artifact。

无法取得最终图时保留最近的真实快照和采集错误；尚未创建 Project 时，因为 run-v1 要求
非空 project 对象，使用明确标注 `unavailable-no-api-snapshot` 的占位快照，并标记 run invalid。
该占位对象不能解释为实际启动过的 Project。

## 发布与退出码

评测分为 SOLVED、UNSOLVED、RUNTIME_INVALID。evaluator 检查约定 Fact 描述和实际 Intent
来源/目标链接，而非只检查 completed。清理审计独立保存；清理失败不能发布为有效能力结果。

结束后运行现有 `validate_run`，并写 `validation.json` 和 `publication.json`：

- 退出码 `0`：协议有效，结果为 SOLVED 或 UNSOLVED。
- 退出码 `2`：配置/环境错误，或协议有效的 RUNTIME_INVALID。
- 退出码 `3`：产物协议校验失败，保留原始结果及诊断，不覆盖或自动修复哈希。

`publication.published=true` 只表示完整产物通过 run-v1 门禁，RUNTIME_INVALID 也可以作为
失败证据发布；它不代表有效能力成绩。

## 验证

标准库检查（Windows/Linux）：

```bash
python -m unittest experiments.tests.test_config experiments.tests.test_recording -v
python -m unittest discover -s experiments/protocol/tests -v
python -m experiments.protocol.validate examples/run-v1/complete
```

在已有 Linux/WSL venv 中执行真实 runtime 回归：

```bash
python -m pytest experiments/tests/test_runner_integration.py -v
```

覆盖 bootstrap、双 Explore 并发、错误完成声明、预算取消、Ctrl+C、Dispatcher 崩溃及
Server 崩溃；每个结果通过 run-v1 校验，并按 PID+启动时间复核无本 run 进程残留。

并发回归使用延迟超过调度周期的 `mock-concurrent`，避免把快速串行结束误判为并发失败。
另覆盖侧录采集失败；原有进程 finalizer 及字节写入回归继续保留，不执行真实 benchmark 或模型 API。
