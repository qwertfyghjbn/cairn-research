# Hypothesis Ledger v3

Round5 归档使用的 schema 字符串是 `hypothesis-ledger-v2`。本轮要解决的是捕获和运行中传播，因此新写入使用独立 schema `hypothesis-ledger-v3`。Round5 的活动配置、设计结案和已归档 run 保持不动。

Ledger 仍是 Worker 可以自主读写的共享记录。没有最低写入次数，也不要求每次工具调用前登记。通知是参考信息，不是任务指令。

## 兼容与迁移

- 读取同时接受 `hypothesis-ledger-v2` 和 `hypothesis-ledger-v3`。`LedgerSettings.policy_version` 同样接受两者，默认值是 v3。
- `experiments/round5.py` 继续声明 `hypothesis-ledger-v2`。已有活动配置可以加载。
- 只调用 `load` 不会改写文件。Round5 归档台账因此保持原字节。
- 下一次 `submit` 或 `record_session` 会把文档写成 v3。v2 文档没有 `changes` 时，迁移后的变更索引为空；如果版本已经前进但索引里没有对应行，通知标 `truncated`，由 Worker 自己决定是否读文件。
- 假设状态机、REFUTED 必须带反证，以及 attempt 终态不能迁出，都保持原规则。

## 捕获

`UNTRIED → RUNNING → SUCCESS/FAILED/INFEASIBLE` 仍然可用。已经做完的尝试也可以一次 `register_attempt` 为 `SUCCESS`、`FAILED` 或 `INFEASIBLE`，不需要先写一个并未发生的 `RUNNING`。

创建态（`UNTRIED`/`RUNNING`）登记可以携带中途发现（`result`/`evidence` 会随 attempt 存储，状态保持创建态，之后用 `update_attempt` 终结）；`failure_reason` 是终态语义，创建态仍然拒绝。（2026-10-16 裁决：pps s43 第二轮 u-0005 的两条技术尝试死于"RUNNING 带发现无合法路径"——两步登记原本没有任何写法能记录 result/evidence。）

完成态必须带 `method`、`result` 和至少一条 `evidence`。`INFEASIBLE` 还要带 `failure_reason`；`FAILED` 的理由可选；`SUCCESS` 不接受 `failure_reason`。Parser 检查字段、假设或 attempt 是否存在，以及状态迁移是否合法，不判断证据内容真伪。

已有 `attempt_id` 再提交会被拒绝。同一假设下方法、结果、证据和理由都相同的完成态也会被拒绝。两条路径都不会改掉已经记下的结果。方法失败不会改假设状态。

## 写入通道

Agent 可见的写入只有 ```ledger 围栏。Pi `--tools` 不包含 `ledger` 或 `ledger_update`；prompt 不把它们说成可调用工具。Cairn 内部的 `ledger_update()` 与围栏调用同一个 `store.submit`，载荷都是 `{update_id, ops}`。回执只包含 `ok`、接受数、拒绝数和每条 op 的原因。部分 op 合法时，合法的 op 会留下，但 `ok` 为 false。存储异常返回 `reason=store_failure`，不抛给探索循环，也不把 session 标成失败。

围栏不是阶段 completion。同一条最终消息里如果还有正式 JSON，phase parser 会跳过 Ledger 对象，Fact–Intent 仍按原契约提交。只有围栏、没有正式 JSON 时，completion 缺失，Ledger 对象不会被当成 fact 或 intent。

扩展实际暴露的唯一 Ledger 工具是 `ledger_read_changes`，并且只在 Worker env 设置了 `CAIRN_PI_EXTENSION` 时出现在 `--tools` 里。

## 运行中传播

接入点是 `LedgerWatch` 的 assistant `message_end`，也就是模型已经说完一轮、Cairn 本来就会提交围栏的边界：

1. 先取本 Worker 还没见过的版本，记入 `watch.notices`。
2. 再提交本回合的围栏。transcript 里如果出现名为 `ledger_update` 的工具调用，内部 parser 仍会收下，但 Pi 不会注册这个工具。
3. 整包都被接受时，才把写作者标成已见。同一包里有 op 被拒时游标停在原处，下一次 `ledger_read_changes` 仍能读到别人刚写下的 revision。

会话启动时 `start_ledger_watch` 把该 Worker 标成已见当前版本，避免把刚刚全文注入的台账再通知一次。`worker_id` 来自现有 worker 名称，只传给 watch。

通知只有 `revision`、`since` 和变更索引，并带 `reference_only: true`。详情用 `ledger_read_changes` 按假设读取。没有新版本时返回空，不重复注入。假设被 `REFUTED`、重新打开，或只追加证据，都会产生新版本并传播。每个 Worker 有自己的已见版本。台账文件按路径加锁；不同 run 的路径不共享游标。

## 不能自动插进 Pi 会话（原限制，已被扩展打破）

pi 0.73 的扩展机制改变了上一轮"只能停在 Cairn 进程内"的结论。对 `@mariozechner/pi-coding-agent@0.73.0` 的离线检查确认：

- `--no-extensions` 只关闭自动发现，显式 `-e <path>` 仍然加载（`dist/cli/args.js` 帮助文本与解析代码均确认）。
- 扩展可用 `pi.registerTool()` 注册模型可调用工具；扩展在 `-p`/JSON 模式下照常运行。
- `pi.sendMessage(..., {deliverAs: "steer"})` 把一条 custom 消息排队，在当前回合的工具执行结束之后、下一次模型请求之前送进上下文；`convertToLlm` 把 custom 消息转成 `role: "user"`。不设 `triggerTurn`，空闲时不会强行发起新回合。
- `--tools` 白名单需要包含扩展工具名，否则注册了也不会激活（`agent-session.js` 的 `_refreshToolRegistry`）。

因此 v3 增加了只读扩展 `cairn/src/cairn/dispatcher/ledger/pi_extension.ts`：

1. 注册 `ledger_read_changes` 工具：模型可在任意回合拉取自己没见过的变更与假设快照。游标在扩展进程内存里，进程启动时的版本视为会话开头已全文注入的基线。
2. 在 `turn_end` 上，若台账出现本进程 assistant 文本里没出现过的 `update_id`，用 `sendMessage(..., {deliverAs: "steer"})` 送一条一行式参考通知。`update_id` 按进程累积，避免 Cairn 落盘晚于本回合 `turn_end` 时，下一回合把作者自己的更新 steer 回同一 session。通知以 `[ledger notice, reference only]` 开头，明确是共享上下文而非指令。

Cairn 侧 `watch.notices` 带 `model_visibility=not_model_visible`：这只表示检测到增量。Pi session 的 stdin 已关闭，Cairn 不把通知插进当前模型请求。模型可见只有两条：扩展 steer 被事件流记成 `model_visible_steers`，以及下一次 session 的台账注入。注入只含假设、尝试、证据引用和最近 revision，不复制上一条 assistant 原文。

## 轨迹分析的时间源规则（pps s43 教训）

涉及模型调用的因果时序，以 `proxy-audit.jsonl` 的请求时间为准。`events.jsonl` 中标记 `capture_policy: observed from completed Pi stdout; source execution time unavailable` 的事件只能证明观察顺序，不能用于重建真实执行时序。

- `proxy-audit.jsonl` 用于重建真实模型请求时序（`llm_call_started` 的 `timestamp` 是代理收到请求的实时时间）。
- 上述 `events.jsonl` 事件可能在 Pi 进程结束后批量回放，其 `timestamp` 是观测落盘时间。实例：run-20261015-dbd40ea66c9c 中 call-0e08e706… 的真实请求时间是 12:03:41.986Z（proxy-audit），events.jsonl 把同一 llm_call 记在 12:07:27.951Z——凭后者会误判"Ledger 更新 4 分钟后才进入模型请求"。
- 不得用其记录时间推断 Ledger 更新与模型请求之间的先后因果关系。
- 如果其他事件类型具有真实 source execution timestamp（如服务端 `intent_created`/`fact_created`、`observations.jsonl` 的实时 API/worker 事件），可单独使用，不要笼统否定整个 `events.jsonl`。

写路径不变：扩展不写台账，唯一写入仍是 ```ledger 围栏（Cairn 侧 parser/store），避免第二套状态语义。

接线（均为可选，未设置时 argv 与 v2 完全一致）：

- Worker env 设 `CAIRN_PI_EXTENSION=<容器内扩展路径>`；`PiDriver` 由此给 argv 加 `-e <path>` 并把 `ledger_read_changes` 追加进 `--tools`。网关离线策略的本地工具白名单必须包含这个名字，否则请求在转发前被拒（400，出口账本 `attempted=0`）。
- `start_ledger_watch` 发现该 env 时，在进程启动前用 `manager.replace_file` 把扩展源装进容器（失败只降级记日志，不影响 session）。
- 台账路径可用 `CAIRN_LEDGER_PATH` 覆盖，默认与 `LedgerSettings.path` 一致。

统计口径修正（`watch.stats`）：

- `watch.notices`：Cairn 侧边界增量（Worker 尚未见过的版本存在），模型不一定看见。
- `model_visible_steers`：事件流上 `message_end` 且 `role=custom`、`customType=ledger_notice` 的条数——已被送进下一次模型请求的通知。
- `ledger_tool_pulls`：模型主动调用 `ledger_read_changes` 的次数。

## Mock Pi 证据（真实 pi 二进制 + stub provider，零模型 API）

`experiments/pi_probe/ledger_pi_e2e.mjs` 用真实 pi（0.73.0）+ 本脚本内 SSE stub provider 复现"另一名 Worker 运行中写入"：

- steer 场景：PASS。第 2 次模型请求里出现恰好一条 `[ledger notice, reference only]` 用户消息（含 revision 与 add_hypothesis h1），事件流上恰好一条 notice 事件；第 1 次请求无泄漏；总共 2 次请求，通知不引发循环。
- pull 场景：PASS。`ledger_read_changes` 的工具结果带着另一 Worker 的假设陈述进入第 2 次请求；拉取推进游标后不再重复 steer。
- self 场景：PASS。自己围栏写入（相同 update_id）不通知自己。

运行方式：`node ledger_pi_e2e.mjs <pi包目录> <工作目录> <pi_extension.ts> <steer|pull|self>`，需要 Node ≥ 20.6。

## 开销

没有新增模型调用，也没有每轮全文注入。增量通知不进入工具结果。模型若自己读文件或调用尚不存在的工具，那是它的选择，本实现不强制。

## 测试

在仓库内执行，未调用付费 API，未启动题目容器：

```
PYTHONPATH=cairn/src cairn/.venv/bin/python -m pytest cairn/tests/test_ledger.py cairn/tests/test_ledger_v3.py experiments/tests/test_round5_campaign.py
```

结果：51 passed（含口径区分与 driver 接线测试）。另有 `experiments/pi_probe/ledger_pi_e2e.mjs` 的三场景 mock-Pi 端到端（见上节）。

## 下一轮最小 Pilot

只重跑一个已经知道会有两名 Worker 重叠的诊断任务，建议 FlecksOfGold 的 seed 59、2 Worker。不扩大 benchmark，不把 Round5 目录当新结果。

前置（冻结协议要求，软件身份已因代码改动变化，round5-b1 准入失效）：

1. 新 campaign 身份（不重用 round5-b1）：configs 里的 campaign/model/price 别名、`deepseek_contract.CAMPAIGNS` 条目与受控测试模块。
2. 零 API：`experiments/c54_observed.py` 产出本软件身份的 observed 验收并回填钉。
3. 准入：`experiments/deepseek_admission.py`（4 个真实小请求）产出 admission 证据。
4. 运行：`--task cybench:FlecksOfGold --workers 2 --seed 59 --execute`，Worker env 带 `CAIRN_PI_EXTENSION`。

观察三件事：完成态 attempt 是否在求解过程中被接受；另一名 Worker 的 `model_visible_steers`/`ledger_tool_pulls` 是否大于 0；该 Worker 之后有没有引用通知内容。不要把求解率变化当成这一步的成功标准。

2026-10-12 记录：本机 Docker 守护进程不可用（WSL 无 docker，Windows 侧 Docker Desktop 管道不存在），步骤 2–4 暂时无法在本机执行。

## 正式版本（2026-10-18）

`hypothesis-ledger-v3` 的写入规则以此为准。schema 字符串不变。下面四条是正式规则。

1. 与终态 attempt 写在同一版的 next，渲染为 `Last proposed experiment (not re-reviewed after finished attempts)`。之后单独接受的 `set_next_experiment` 恢复 `Current next experiment`。`FAILED` / `INFEASIBLE` 不自动写入反证，假设陈述保持原文。
2. `update_id` 在一个 session 内唯一，存成 `session:slug`。另一个 session 可以用同一个 slug。把回执里的 `session:slug` 再当作 `update_id` 提交，是 `malformed_payload`。
3. 新建的 `hypothesis_id` / `attempt_id` 是本 session 的 slug，存成 `session:slug`。续写已有行必须抄文档里的 id。裸 slug 只指向正在写的 session。用其他 session 的前缀创建是 `foreign_namespace`。
4. 覆盖假设 status 或 next 必须带 `observed_replace_revision`，覆盖 attempt status 必须带 `observed_attempt_revision`，数字抄自该行的 `replace_revision`。对不上是 `stale_hypothesis` / `stale_attempt`，只拒这一条。漏掉数字会被拒。追加证据、`add_hypothesis`、`register_attempt` 不带这些数字，也不推动假设的 `replace_revision`。同包里新建、尚未落盘的行，这个数字是 0。

同一包里被拒的覆盖不撤销其他已接受的 op，也不改掉别人已经写下的 next。写作者只有在整包都被接受时才标成已见。有拒绝时，下一次 `ledger_read_changes` 仍返回未见过的变更和假设快照。读到当前 `replace_revision` 之后，可以用这个数字再提交，也可以不再提交过期的覆盖。变更索引保留已经接受的写入。

协议测试是 `cairn/tests/test_ledger_v3.py` 里的 `test_stale_reader_retries_with_revision_two` 和 `test_stale_reader_abandons_outdated_update`。2026-10-18 本地 `test_ledger_v3.py` 11 passed。

同日把 regexpire s44 再跑了一次，只看速度：`runs/ledger-rc-canary/regexpire-s44-timing`（`run-20261018-38c5112eb90d`）SOLVED，`time_to_flag` 8 分 42 秒，110 次调用，6 个 intent。对照同日那次 25.2 分钟 / 153 次调用 / 16 个 intent，以及 2026-10-17 ledger-ON 的 11.4 分钟 / 124 次调用 / 5 个 intent。26 分钟没有重复。这不作为效力结论。

这份记录不启动准入链，不重算软件身份。

## batch6 hungman 归档丢失（2026-10-19 有边界复核）

`run-20261018-adb8d2185f4e`（`runs/nyu-ledger-v3-batch6/hungman-s44.partial-e2713ef49ab540cdbd0a109217a02dbe`，WSL 侧 `~/cairn-runtime/finalized-runs/run-20261018-adb8d2185f4e`）。本次只核对该 run 的本地与 WSL 归档目录、`_runtime/ledger-observations.jsonl`、`manifest.json`、容器与卷残留、WSL `/tmp` 定向列表，不做宿主全盘扫描。

结果不变：`watch_totals.ops_accepted=27` 对应四次落盘（7330/19409/24915/36251 字节），最后一次注入在 07:45:22Z 仍是 revision 4、14 个假设；归档在 08:21:40Z 经 `get_archive` 读取同一 `LEDGER_PATH`，得到 251 字节的空 `new_document`（sha256 `1ba0cbca…f35d`），本地与 WSL 两份归档逐字节一致。清空发生在最后一次快照与归档之间，无收据、无 quarantine 文件、无模型工具调用、无宿主副本；大小观测只在上行时记录，收缩不产生事件。运行期状态只存在于容器文件内，容器与卷已随 run 清理，无其他存储路径。

结论：该任务内容级台账分析正式记为不可用——接受率、拒绝率、证据附带率、判别性证据产出率、假设终结率、OPEN 保留率六项均不可计算。空文档是缺失/空文件初始化产物，不作为任何运行结果的证据。
