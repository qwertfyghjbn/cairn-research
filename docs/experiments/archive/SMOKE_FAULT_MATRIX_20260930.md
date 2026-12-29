> **已降级（2026-10-14）**：本仓库按个人探索使用。本文是历史记录，不再是开工条件或规范。见 [PERSONAL_EXPLORATION.md](PERSONAL_EXPLORATION.md)。

# 停止与异常矩阵冒烟测试（2026-09-30）

11 类场景均已观察到预期行为并通过证据复核。两个 Explore 超时场景修正观测计数后又各复跑一次，均通过。本轮共执行 13 次 case，向本地故障 provider 发送 54 个请求，真实模型 API 请求为 0；未读取 `.env`。

本轮增加测试脚本和检查，不修改 Cairn 的运行逻辑、调度、Fact–Intent 契约或默认 prompt。三个证据目录中的源代码与 prompt 前后 SHA-256 检查均为不变；这是相对于本轮开始的工作区，不代表工作区与 Git HEAD 没有此前修改。

## 测试条件

- WSL `Ubuntu-22.04-D`，Python `3.14.4`，Node `22.22.2`，原生 Codex CLI `0.159.0`，`local` 执行。
- 实际启动 Cairn Server、Dispatcher 和一个具名 Worker；各并发上限均为 1。
- Bootstrap 关闭；通过既有 `task_types` 配置分别测试 Explore 和 Reason。使用默认 prompt，未替换 Worker 为返回预设结果的 Mock Worker。
- CLI 使用独立临时 `CODEX_HOME` 和占位认证值，Responses provider 只绑定 `127.0.0.1`，无转发功能。
- 故障注入在 HTTP/SSE 层进行：停滞流、HTTP 401/503、合法 Responses SSE 中的无效模型 JSON。请求正文、原始 SSE、CLI stdout/stderr、Dispatcher 日志和图快照保留；不保存认证请求头。
- fixture 要求把不可修改的 `input.txt` 复制为 `goal.txt`。本地 provider 只能生成用于检查图写入的合成 Fact，不能完成文件目标；所有 case 均未产生 `goal.txt`。恢复成功指任务链路恢复，不表示题目 SOLVED。
- 预算为外部墙钟秒数，从 Dispatcher 启动计时；预算到期通过既有 Project status API 停止，然后执行既有外部 finalizer（TERM 5 秒、KILL 10 秒）。其余 case 在预声明的注入结果及 lease 释放出现后停止，或在请求进行中主动停止。

## 矩阵结果

下表的“通过”表示故障路径符合预期；`RUNTIME_INVALID` 是预期的实验分类，不是该故障测试失败。

| 场景 | 注入与观察结果 | 实验分类 | 本地请求数 | 复核 |
| --- | --- | --- | ---: | --- |
| 正常对照 `control` | 合法响应创建唯一预期 Fact，正常 conclude，lease 释放 | UNSOLVED | 1 | 通过 |
| 预算到期 `wall_budget` | Explore 流停滞，阶段 timeout 为 45 秒；15 秒外部预算触发取消 | UNSOLVED | 1 | 通过 |
| 项目停止 `project_stop` | 请求进行中主动停止；Explore 取消，无新增 Fact | UNSOLVED | 1 | 通过 |
| Explore 超时后恢复 | 执行阶段 3 秒超时；resume conclude 返回合法 Fact | UNSOLVED | 2 | 通过，补跑通过 |
| Explore 与 conclude 都超时 | 两阶段各 3 秒超时；不写 Fact，停止前已释放 Intent lease | UNSOLVED | 2 | 通过，补跑通过 |
| 无效 JSON 后恢复 | 执行阶段 parse failed；conclude 返回合法 Fact | UNSOLVED | 2 | 通过 |
| 持续无效 JSON | 执行与 conclude 均 parse failed；无 Fact，停止前 lease 已释放 | UNSOLVED | 4 | 通过 |
| Reason 超时 | 3 秒超时，释放 Reason lease，不调用 conclude | UNSOLVED | 1 | 通过 |
| Reason 无效 JSON | parse failed，释放 Reason lease，不调用 conclude | UNSOLVED | 1 | 通过 |
| provider HTTP 401 | 真正返回 HTTP 401，CLI 命令失败，释放 Intent lease | RUNTIME_INVALID / provider_failure | 6 | 通过 |
| provider HTTP 503 | 真正返回 HTTP 503，持续重试，最终由 30 秒外部预算停止 | RUNTIME_INVALID / provider_failure | 29 | 通过 |

表中的请求数来自首次执行证据；两次超时确认补跑各增加 2 个请求，总数为 54。

15 秒预算在 **15.047955 秒**触发；503 的 30 秒预算在 **30.107379 秒**触发。两者均在预声明的 1 秒观测容差内。这个时间是停止 API 发起时间；run 总时长另含 Server 准备、停止传播、稳定观察和清理，并非必须小于预算。

持续无效 JSON 场景在观测到 lease 释放并停止前，已发生另一轮串行任务重试，因此有 4 个请求。401 的 6 个请求和 503 的 29 个请求说明当前链路会重试；请求计数本身不能区分 CLI 内部重试与 Cairn 重新派发，原始 lifecycle 和 Dispatcher 日志供进一步分析。本轮保留这些既有行为，未修改重试策略。未来运行器必须让外部预算在 provider 故障期间继续生效。

## 停止、图与进程检查

13 次 case 均满足：停止后新增 CLI 数为 0，最终 lease 清除，停止后图在 2.2 秒观察窗口内稳定；输入字节保持不变，没有伪造目标文件或意外 runtime crash。故障失败路径没有新增 Fact；对照及恢复路径只写入对应的唯一预期 Fact。

本轮 Worker 活进程组均自行退出。外部 finalizer 的最终 `remaining` 为空、无需 TERM/KILL 信号；它还负责接管并回收已退出的孤儿/zombie。再次按 `/proc` 中 PID 和 start ticks 检查记录的进程身份，三个目录的 `cleanup-audit.json` 均通过。Dispatcher 收到 SIGINT 后的 `Aborted!` 与退出码 1 是既有 Click 关闭行为；没有强制 shutdown。

原始矩阵 `summary.json` 为 **8/10、退出码 1**：两个超时 case 的包装进程被取消后没有写 `finished`，原检查把已死的执行阶段与之后启动的 conclude 累加成并发 2。进程采样显示它们没有重叠。

已将冒烟检查改为按实际存活的 CLI 包装进程采样计算峰值，并保留 `unfinished_lifecycle_peak` 供诊断。原始结果、日志和初始 harness 快照均未覆盖；新增 `reviewed-checks.json` 与 `reviewed-summary.json` 复算后为 **10/10**。随后两场确认运行原始门禁即为 **2/2**，`max_cli_concurrency=1`、`unfinished_lifecycle_peak=2`。0.1 秒轮询属于采样证据；它不保证捕获任意短暂的亚采样间隔重叠。

## 代码、验证与证据

新增实现：

- `scripts/smoke_fault_provider.py`：loopback 故障 provider、场景定义与门禁检查。
- `scripts/smoke_fault_matrix.py`：实际 Server / Dispatcher / Worker 测试驱动、预算停止和外部清理。
- `experiments/runtime/tests/test_fault_matrix.py`：注入分类、fallback、并发误判和预算门禁回归。

验证结果：外部清理与冒烟检查单元测试 **26 通过**；Cairn 的 `test_local_execution.py` 与 `test_mock_end_to_end.py` **32 通过**；字节协议回归 **10 通过**，协议样例校验通过。脚本编译检查与 `git diff --check` 通过。

证据目录（相对仓库根 `D:\cairn-research\research_workspace\cairn`）：

| 目录 | 内容 |
| --- | --- |
| `smoke-results/20260930-stage5-fault-control` | 正常对照，原始与复核均 1/1 |
| `smoke-results/20260930-stage5-fault-matrix` | 原始 10 场异常矩阵、初始 harness 快照、复核代码与 SHA-256、复核 10/10 |
| `smoke-results/20260930-stage5-timeout-confirm` | 修正观测后的超时两场补跑、harness 快照，原始与复核均 2/2 |

每个目录及 case 均执行了 run-v1 校验，并保存 `protocol-validation.log/json`。这些是部分冒烟证据，缺少正式 `manifest.json`、`events.jsonl`、`metrics.json` 等；校验器因此拒绝它们。**不能宣称本轮证据是合规的完整 run-v1 输出。** 运行器 MVP 仍需生成完整协议文件。

## 复跑与范围

在仓库根执行，输出路径必须全新；不需要 `--env-file`：

```powershell
wsl -d Ubuntu-22.04-D -- env PATH=/home/lqs/.nvm/versions/node/v22.22.2/bin:/usr/local/bin:/usr/bin:/bin /mnt/d/cairn-research/research_workspace/cairn/cairn/.venv/bin/python /mnt/d/cairn-research/research_workspace/cairn/scripts/smoke_fault_matrix.py --output /mnt/d/cairn-research/research_workspace/cairn/smoke-results/<new-run-id>
```

默认执行全部 11 类；可用 `--cases wall_budget project_stop provider_503` 选择子集。一次完整矩阵通常需要数分钟，期间仍会运行真实本地 CLI，但不使用真实模型 API。

停止与异常这项前置检查已补齐，可以继续搭建运行器 MVP。覆盖限于本地 Codex CLI、墙钟预算和合成题；尚未验证 token/费用预算、Docker Worker 故障路径、真实网络 provider 故障，也未执行 admission pool 的文件型及服务型真实题目。本轮结果不用于比较系统解题质量。
