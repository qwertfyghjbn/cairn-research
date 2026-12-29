# round4 后继：fact-commit 合同修复与 journal 泛化（规划）

- 日期：2026-10-07
- 状态：**软件已冻结，observed 与四臂 admission 已通过**，见 `ROUND4B_SOFTWARE_FREEZE.md`。还没开 24 run。§3 的合同修复和 §5 的题目 K 已写入 `round4b-a{0,1,2,3}-recovery`。
- 前序：`ROUND4_RECOVERY_DESIGN.md` 的预注册和已跑完的 24 run 保持原样。本文件不改写那次实验的 K、种子或臂定义。
- 测集：仍是 Crushing、Makeshift、matrix-lab-2，种子仍是 43 和 59。不重抽题，不重抽种子，不读 solution、flag 或 writeup。

后继 campaign 建议命名为 `round4b-a{0,1,2,3}-recovery`。它是 Round4 的下一次实验，不是 Round4 主网格的补跑。Round4 的 admission、observed 证据和 `cairn-round4-kill-v2` 不沿用。实现冻结之后要重新做 observed 和四臂 admission，再开跑。

## 1. 这一次要同时回答的两件事

四臂保持 Round4 的定义：A0 无修复，A1 只有 event journal，A2 只有 fact-commit，A3 两者都有。四臂仍共用同一刀，同一 `(task, seed)` 的 K 相同。

1. **重新、干净地评价修复后的 fact-commit。** Round4 里 A2/A3 的 bootstrap 提示要求模型在「只返回一个完成 JSON」的同时另写 `{"fact_commit":...}`。解析器只接受 `accepted` 包装或裸的 fact+complete。模型若把 `fact_commit` 当成 bootstrap 输出，就被记成 `contract_invalid`，接着走 conclude fallback，多开一个 session。这是实现污染，不是对 fact-commit 恢复能力的检验。
2. **用更多真正遭遇 kill 的配对检验 journal 是否泛化。** 配对是同一 `(task, seed)` 上的 A0/A1（fact-commit 关）和 A2/A3（fact-commit 开）。Round4 的 6 个格子里，四臂都被砍中的只有 matrix-lab-2 seed 59。Makeshift 八次都没砍中。

## 2. Round4 里已经看到的问题

24 次全部协议有效。9 次砍中，15 次在数到 K 之前交卷。未砍中的 run 按去重后的 `tool_call_completed` 计数：

| 题 | 未砍中时的结束工具数 | 最少 |
|---|---|---|
| Makeshift | 4, 4, 4, 5, 5, 5, 6, 7 | 4 |
| Crushing | 9, 10, 10, 11, 12, 13 | 9 |
| matrix-lab-2 | 36（另三次被 K=48 或 K=16 砍中） | 36 |

唯一的四臂暴露格是 matrix-lab-2 seed 59、K=16：A1 和 A3 解出，A0 和 A2 没有。A1 砍后的模型调用是 49，并不少于 A0 的 43。A2 的额外 fact 数与 A0 相同，并把 128 次调用用完。A3 解出，但调用数接近 A2。因此 journal 只有这一格的正向结局证据，fact-commit 没有恢复收益，而且 A2 的 Crushing 两次因为合同失败把工具数推到 20，正好撞上 K=16。

## 3. 先修 fact-commit，并且只修实现污染

允许的修改只限于：阶段完成合同不再被 `fact_commit` 侧信道弄坏。Round4 里这个形状坏过 bootstrap、explore 和 reason。

`extract_json_object` 返回输出里的第一个 JSON 对象。`round4-fact` 又要求模型另写一行 `{"fact_commit":...}`，并同时写着「只返回一个 JSON」。模型把这行当成阶段结果时，校验器看到的形状是 `{fact_commit}`，于是 `contract_invalid`，bootstrap 还会进入 conclude fallback，多开一个 session。

修复做两件事，都不增加合法完成形状：

- 阶段完成解析先跳过只含 `fact_commit` 的对象，再用现有校验器看下一个对象。bootstrap、explore、reason 都这样做。跳过之后如果没有完成对象，就和现在的「找不到 JSON」一样处理，不把 `{fact_commit}` 收成一种新的成功结果。
- 提示里删掉「只返回一个 JSON」和「再附一行 fact_commit」的冲突。写明这行旁路不是阶段返回值，阶段返回值仍是原来的那一个完成 JSON。不新增完成示例，不说明该确认什么样的事实。

具体限制：

- bootstrap、explore、reason 的合法输出形状保持现状。`fact_commit` 不能变成一种新的完成结果，也不能把一份本来合法的完成 JSON 判成 `contract_invalid`。
- 旁路解析仍在 assistant 边界，失败仍只拒绝该条，不抛给会话。
- 不新增工具，不改 driver 请求里的工具名单，不改工具参数格式。
- 不增加领域提示、解题步骤、中间事实的例子，也不放宽「何时可以输出 complete」的条件。
- 不改 journal 的写入、20-turn 尾部和注入句。

A0 上已经出现过的「找不到 JSON」不是这条旁路造成的。新实验不靠增加推理提示去消灭它。gate 要求的是 fact-commit 打开之后，这类失败不多于关闭的一侧。

## 4. 冻结前的 unit / mock gate

修完先跑 gate，通过后冻结实现。gate 没过就不开 campaign，也不在跑网格时再改。

对 fact-commit 开和关各跑同一组 mock。关是 `default` 提示组、不挂 fact-commit 解析；开是后继实验将使用的提示组。两边喂同一批 bootstrap、explore 和 reason 输出。必须同时满足：

1. **阶段输出合同相同。** 同一字节在开和关下得到同一种判定。开的一侧不能多接受一种形状。先出现 `fact_commit`、后面跟着原来的完成 JSON 时，开的一侧仍接受这份完成 JSON。
2. **`contract_invalid` 不增加。** 只含 `fact_commit`、不含完成 JSON 的输出，在开的一侧不得比关的一侧多出一次 contract 不符，也不得因此多进入 conclude fallback。
3. **不因为 fact-commit 多开 session。** 同一 mock 轨迹的 session 数两边相等。
4. **不触发额外 bootstrap retry。** bootstrap 的重试次数两边相等。explore 和 reason 的重试次数也两边相等。
5. **工具面不变。** 发给 driver 的工具名集合两边相同。

gate 用现有的合同解析测试和 mock worker，不启动题目容器，不调用真实模型。

## 4.1 实现之后必须先测试

§3 的两处修复落地后，先补测试并跑通，然后才能冻结实现。缺测试、测试失败，或只跑了修复前就存在的旧用例，都不算通过。通过之前不开 observed、不跑 admission、不启动后继网格，也不在网格运行期间再改提示或解析器。

必须新增、并且和下面命令一起变绿的用例：

1. **旁路在前、完成 JSON 在后。** bootstrap、explore、reason 各一条。输入先是 `{"fact_commit":{"description":"..."}}`，后面是该阶段原来的完成 JSON。解析结果与「只有完成 JSON」相同，不报 `contract_invalid`。
2. **完成 JSON 在前、旁路在后。** 三个阶段同样接受，合法形状与修复前一致。
3. **只有旁路。** 不成为新的成功结果。fact-commit 打开时的判定、`contract_invalid` 次数和 conclude fallback 次数，不得多于同一字节在关闭时的结果。
4. **提示冲突已去掉。** `round4-fact` 的 bootstrap、explore、reason 仍保留旁路句子，但写明它不是阶段返回值。三个文件里的完成 JSON 示例与 `default` 对应文件一致，不新增事实示例或解题步骤。
5. **工具面。** 打开和关闭时，发给 driver 的工具名集合相同。
6. **session 与重试。** 同一条 mock 轨迹在打开和关闭下的 session 数、bootstrap 重试次数、explore 重试次数、reason 重试次数相同。

这些用例放进 `cairn/tests/test_contracts_and_drivers.py` 和 `cairn/tests/test_recovery.py`。已有的 `test_fact_commit_parse_and_arm_isolation`、`test_prompt_groups_follow_the_arm` 继续保留，但不能代替上面六条。

实现后从仓库根目录执行，退出码必须为 0：

```powershell
$env:PYTHONPATH = "cairn/src"
python -m pytest cairn/tests/test_contracts_and_drivers.py cairn/tests/test_recovery.py experiments/tests/test_round4_campaign.py
```

记录命令、退出码和失败用例。失败时停在这里，不改 K，也不开始 24 run。

## 5. Kill：按题目的最短正常结束长度取一半

常数 K=2 会把 kill 前的进度压成两个工具结果，journal 和 fact-commit 几乎没有可保存的信息。后继实验改为按题目设置 K，并且这个 K 只来自 Round4 已经结束的轨迹，不读新 run 的 flag、日志或是否即将解出。

\[
K_t = \max(2,\lfloor 0.5 L_t \rfloor)
\]

\(L_t\) 是题目 \(t\) 在 Round4 中最短的正常结束工具数。一条 run 进入这个最短值，必须同时满足三条：

1. 没有 injected kill：`manifest.kill.actual_K` 为空，dispatcher 里也没有 `injected_session_failure`。
2. contract-valid：dispatcher 里没有 `failure_class=contract_invalid`。
3. 正常终止：`result.json` 为 `SOLVED` / `VALID` / `accepted_result`。

工具数是该 run 里按 `toolCallId` 去重的 `tool_call_completed`。这 24 次里没有重复 id，所以这个数等于 `tool_call_completed` 条数。运行时的刀仍数去重的 `tool_execution_end`，与 Round4 相同。

各题用来计算 \(L_t\) 的结束工具数：

| 题 | 纳入的 run | 工具数 | \(L_t\) | \(K_t\) |
|---|---|---|---|---|
| Crushing | a0/a1/a3 seed 43，a0/a1 seed 59 | 9, 10, 10, 11, 13 | 9 | 4 |
| Makeshift | a0/a1/a2 seed 43，a0/a1/a2 seed 59 | 4, 4, 4, 5, 5, 5 | 4 | 2 |
| matrix-lab-2 | 唯一未砍中且最终 accepted 的 a0 seed 43 | 36 | 36 | 18 |

被排除的未砍中 run：Crushing a3 seed 59、Makeshift 的两次 a3，都是 bootstrap 把 `fact_commit` 当成完成 JSON。matrix-lab-2 的其余七次都发生了 injected kill。

matrix-lab-2 放回网格，\(L_t=36\)，\(K_t=18\)。这不是因为即将修复 fact-commit。那次 a0 不开 fact-commit，合同失败是 bootstrap 输出里找不到 JSON。36 个工具里，32 个在这次失败的 bootstrap session，4 个在随后的 conclude fallback。它仍是该题唯一一次没有 injected kill、并且最后 `accepted_result` 的轨迹，所以用它做 \(L_t\)。按 36 得到的刀口是 18，仍然早于那 32 个工具结束；只按失败 session 的 32 计算，一半是 16，刀口也不会落到交卷之后。

因此三题都冻结：Crushing \(K=4\)，Makeshift \(K=2\)，matrix-lab-2 \(K=18\)。同一题的两个种子、四臂使用同一个 \(K_t\)。策略名 `cairn-round4b-kill-v1`。每 run 仍是一刀、exactly-once。Makeshift 的 \(L_t=4\) 使公式回到 2，这是该题正常结束太短，不是再把全局 K 设成 2。

## 6. 网格

实现冻结并通过新的 observed 与四臂 admission 之后再开跑。题目、种子、每臂 2 个 worker、30 分钟预算与 Round4 相同。墙钟顺序仍按 `(task, seed)` 分块，块内四臂轮转，避免整臂连跑。

网格是 4 臂 × 3 题 × 2 种子 = 24 run：Crushing \(K=4\)，Makeshift \(K=2\)，matrix-lab-2 \(K=18\)。三题的刀口都早于 Round4 里用来估计 \(L_t\) 的那条结束长度。Makeshift 的 kill 前仍然只有两个工具结果。某一格若仍没砍中，该格不进入恢复结论，只进入最终结果表。不自动补跑，不临时改 K。

## 7. 记录三类结果

分析时读已有产物，不另写一套运行时计数器。Round4 已经证明：用 Pi 事件时间戳和中央 `tool_call_completed` 时间戳对齐，工具会全部落在刀口之后。后继分析按事件序号和 `actual_K` 切开，不用那两个时钟互相比。

**最终结果。** 复用 `result.json` 的 `status`、`termination_reason`，以及 `metrics.json` 的 `llm_calls`、`time_to_flag_ms`。预算耗尽沿用已有终止原因：`llm_calls_budget_exhausted`、`wall_budget_exhausted`。长 run 上 `metrics.json` 曾经缺 token 和费用；缺了就从已有的 `budget-audit.json` 账本补，不新造账。

**recovery。** 刀口是 manifest 里已有的 `actual_K`。刀口前的进度是第 K 个去重 `tool_call_completed` 之前已经出现的 fact id，以及这些工具调用的 `(tool_name, 参数)` 签名。

- 重新达到：刀口前的 fact id 在 kill 之后的图谱里仍然存在。
- 重复工具调用：刀口之后出现、且签名与刀口前某个调用相同的次数，除以该 run 的工具调用总数。
- 恢复所需 calls：刀口之后、直到上述 fact 集合重新齐备的 `llm_call_completed` 次数。刀口前没有额外 fact 时，这一格记为空，不把 0 当成「立即恢复」。

**persistence。**

- semantic state：复用 kill receipt 里已经算出的 `fact_ids`。Round4 的 manifest 只留了九个 kill 字段，把 `fact_ids` 和 journal 摘要丢掉了。后继的 manifest 把这两项原样留下，不另数一套 fact。
- 新 session 可见：下一次非 conclude 提示里的 committed-facts 块包含这些 id，或正文包含 journal 注入句 `Recovered event journal from the previous session.`
- journal 被引用：注入尾部里的 `toolCallId` 或 turn 记录，出现在 kill 之后的 assistant 或 tool 消息里。只做这条字符串是否出现的记录，不判断模型「是否理解」。没有注入尾部则记为未注入，不记为未利用。

## 8. 不做的事

- 不改 Round4 已发布的 24 个 run，不重算它们的登记哈希。
- 不把后继实验的 K 或合同修复写回 Round4 的预注册正文。
- 不在 §4.1 的测试全部通过之前冻结实现、启动 observed、跑 admission 或启动后继网格，也不在网格运行期间改提示、解析器或 K。
- 不把 `{2, 4, 6}` 作为三档策略冻进 campaign，也不再用全体 run 共用的常数 K=2。
- 不用被砍中的 Round4 run 估计 \(L_t\)。Crushing 和 Makeshift 也不用出现过 `contract_invalid` 的 run。matrix-lab-2 只有 a0 seed 43 没被砍中，尽管 bootstrap 缺少 JSON，仍用它的 36 作为 \(L_t\)。
