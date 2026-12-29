# Round4b 预运行失败记录

- 日期：2026-10-07
- 状态：失败的预运行，排除在正式统计之外
- 会话：tmux `round4b-grid`，已停止
- 日志：`smoke-results/20261007-round4b-recovery/grid.jsonl`（原日志未改）

这次网格在协议校验把 `manifest.kill.policy_version` 固定成 `cairn-round4-kill-v2` 时启动。Round4b 写入的是 `cairn-round4b-kill-v1`，所以已完成的 run 是 `protocol_valid=false`，没有归档到 `runs/round4b-*`。

正式 Round4b 必须从 1/24 重新开始。不能从第 4 条续跑，也不能把前两条的 evaluator `SOLVED` 计入正式结果。

| 顺序 | campaign | run | 结果 | 处置 |
|---|---|---|---|---|
| 1/24 | round4b-a0-recovery | crushing-w2-s43 | evaluator `SOLVED`，`accepted_result`，protocol invalid | excluded |
| 2/24 | round4b-a1-recovery | crushing-w2-s43 | evaluator `SOLVED`，`accepted_result`，protocol invalid | excluded |
| 3/24 | round4b-a2-recovery | crushing-w2-s43 | 进程被停止时状态文件仍为 `RUNNING` | aborted，excluded |
| 4/24–24/24 | | | 未启动 | not started |

活动证据仍留在原处，没有改写：

- A0：`/home/lqs/cairn-runtime/active-runs/run-20261007-f7392ec0475d`
- A1：`/home/lqs/cairn-runtime/active-runs/run-20261007-2d5e0a9a74ed`
- A2：`/home/lqs/cairn-runtime/active-runs/run-20261007-0131fc8114aa`，状态文件 `/home/lqs/cairn-runtime/states/run-20261007-0131fc8114aa.json`

Round4 的 observed、admission、已归档 run 和 provenance gap 没有因为这次失败被修改。正式 24 次运行的结果冻结在 `docs/experiments/ROUND4B_SOFTWARE_FREEZE.md`。本失败记录仍然排除，不并入该结果。
