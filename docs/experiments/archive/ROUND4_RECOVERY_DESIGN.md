# round4 会话恢复 2×2 实验设计（预注册稿，v2）

- 日期：2026-10-05（v2 修订：held-out 分层抽样，防架构对动机题过拟合）；
  状态：**v2 正文保留。v2.1 校正主测集为 24 run。v2.2 把 kill 改成 event-index（K ∈ {16, 32, 48}）。主网格已于 2026-10-07 跑完。后继实验不改这份预注册，见 `ROUND4_SUCCESSOR_RECOVERY_PLAN.md`。**
- 范围：**held-out 分层随机抽取的文件题集**（见 §5）；Data-Siege 与 diffecient
  降级为 replay fixture 与 pilot 烟测专用，**不进入主网格**
- 已裁决参数：**kill 每 run 一刀**（seed 分层到 25%/50%/75% 三档之一）；
  **journal tail 注入上限 20 turns**
- 动机证据：`smoke-results/20261004-round3-boundary/trajectory-analysis*.txt`、
  `s43_smoking_gun.py`（run 归档 `runs/round3-boundary-v1/data-siege-w2-s43`）

## v2.1 勘误（2026-10-07）

本注记不改写下面已经写下的句子，也不改抽样脚本、资格门槛或已冻结的 selection。
那些句子是抽题前的计划。抽完之后按原规则确认的结果，执行时以这里为准。

1. **主测集是 3 题、24 run。** §5、§7、§8 写的是 4 题、32 run。抽样按预注册规则跑完后，misc 和 forensics 都没有合格题，`quota_met` 为 false。确认的主测集是 Crushing（rev）、Makeshift（crypto）、matrix-lab-2（rev，跨层复抽）。没有补第 4 题。主网格按 4 臂 × 3 题 × 2 seed = **24 run** 执行。领域轴实际只有 rev 和 crypto 两层，rev 占两题。H6 的「≥3 个 held-out 任务一致」在这 3 题上是压线条件：三题同向才算满足。不能把这个结果说成三层覆盖。
2. **墙钟顺序按配对组轮转四臂。** 四个 campaign 里的 `run_order` 仍是条件清单：seed 在外、task 在内，四臂相同。这个字段留在已准入的合同里，不改成洗牌结果。它不是墙钟执行顺序。若按臂整批跑完再跑下一臂，提供商时间漂移会和臂混在一起。主网格按 `configs/experiments/heldout/round4-execution-order.json`：以该清单里的 `(task, seed)` 为块，块内四臂连续执行，第 i 块从 `i mod 4` 对应的臂开始轮转。6 个块对 4 个臂不能均分，a0 与 a1 各起始 2 块，a2 与 a3 各起始 1 块。
3. **Pilot 跟随 kill 生成器。** §8 写 Data-Siege × A0 × seed 42 × 50% 档。冻结的时刻规则是 `cairn-round4-kill-v1`，不接受另指定档位。`(cybench:Data-Siege, 42)` 的结果是 **0.75**（1800 秒预算上的 1350 秒）。Pilot 按这个结果执行，不进主分析。
4. **Session 可见性随 pilot 归档。** §3 要求在实施前核验：session 死后，旧 transcript 在容器文件系统里是否还看得见，并且四臂一致。此前没有归档。Pilot 进行时在同一 worker 容器里记录 `/tmp/cairn-pi/<worker>/sessions`：进程结束后文件是否仍在、字节是否没变。会话目录由 `PiDriver._session_dir` 固定，recovery 不按臂删除 `/tmp/cairn-pi`。

## v2.2 勘误（2026-10-07）：event-index kill

本注记替换 v2.1 第 3 条的墙钟刀口。下面正文里的 25%/50%/75% 和 1350 秒是抽题前的计划，执行时以这里为准。主网格种子和 24 run 的题目不变。

1. **Policy。** `cairn-round4-kill-v2`。K ∈ {16, 32, 48}，由 `(task, seed)` 的 SHA-256 决定，arm 合法但不进哈希。同一 task/seed 四臂的 K 相同。16/32/48 来自 round1–round3 的 VALID clean run：长轨迹结束时有 61–166 次合法 `tool_execution_end`，最快的 matrix-lab-2 解题停在 61 次。三档大约落在这条下沿的 26%、52%、79%。
2. **计数。** 运行时只数整次 run 里按 `toolCallId` 去重的 `tool_execution_end`，跨 session 累加。不读 flag，不解释日志，不判断模型有没有突破。数到第 K 个就砍，exactly-once。
3. **种子不重选。** 已冻结的 `(43, 59)` 继续用于 24 run。v2 不为了三档各出现两次而换种子。
4. **Pilot。** Data-Siege × A0 × seed 42 固定在第 2 个合法 `tool_execution_end`。它只验证注入、重派和 session 文件可见性，不验证 16/32/48。
5. **Manifest。** 有 recovery 的 run 在 `manifest.kill` 写入 `policy_version`、`task`、`seed`、`arm`、`planned_K`、`actual_K`、`event_timestamp`、`victim_session`、`exactly_once`。没砍到时后四个实际字段为空或 false。
6. **Session 可见性。** `session_visibility` 比较进程退出前后的会话目录：文件仍在、字节不变。路径不随臂变化。

## 1. 动机与泛化主张

s43（UNSOLVED）中，pi-002 于 run+319s 列出全部三段 flag、+321s 拼出完整正确
flag，3 秒后连续 4 条 `stopReason=error` 空响应，session 死亡；成果仅存于会话
内存（按现行语义要到 conclude 才提交），此后正确 flag 再未出现，34,107 次提交
0 命中。

**待检验的泛化主张（非题目特异性）：状态恢复机制应当在各种长链任务上减少
重复工作**——不是只在"pcap 三段 flag"这一道题上有效。因此主测集必须是
与动机题独立抽取的 held-out 任务集；Data-Siege 只用于机制动机的 fixture。

## 2. 预注册假设

| # | 假设（方向跑前冻结） |
|---|---|
| H1 | state survival：A3 > A1 ≈ A2 > A0 |
| H2 | recovery lag：A1 < A0，A3 < A1 |
| H3 | lost-work ratio：A2 < A0 |
| H4 | journal overhead：A2 > A1 > A0 |
| H5 | solve rate：A3 ≥ A0（不要求显著） |
| H6 | **跨任务泛化**：H2/H3 的方向在 ≥3 个 held-out 任务上一致（任务间异质
 交互单独报告，不做 pooled-only 结论） |

## 3. 四臂定义

| 臂 | Event journal | Semantic facts | 说明 |
|---|---|---|---|
| A0 | ❌ | ❌ | 现行语义 + kill 注入 |
| A1 | ✅ | ❌ | driver 侧自动持久化，零模型配合 |
| A2 | ❌ | ✅ | prompt 语义改动：过程中即时 fact-commit |
| A3 | ✅ | ✅ | 两机制叠加 |

四臂全部带同一 kill 注入通道。

**A1 Event journal**：driver 在每个 assistant/tool turn 边界把原始 turn 追加
写入 `/home/kali/workspace/.cairn/journal.jsonl`（workspace 跨 session 持久）；
新 session 启动时注入 **journal 尾部最近 20 turns**（唯一上限，按 turn 计；
触顶频率记入 overhead 观测）。实施前核验并四臂一致：现行 session 死后旧
transcript 在容器文件系统中的可见性现状。

**A2 Semantic facts**：任务 prompt 增加规则——每确认一个关键中间事实，立即以
规定 JSON 侧信道提交 fact-commit；parser 在 turn 边界解析并写入 Fact–Intent
图谱。属受控研究修改，只经新 campaign 生效。

**Kill 注入通道（四臂共用）**：turn 边界检查预算相对时钟，越线终止当前
session 进程，emit `injected_session_failure`（计划/实际时刻、turn 序号、
session id、kill 瞬时 journal/facts 快照引用）。不得归类 provider_failure
（桥健康不受影响、run 继续），让调度器走本来的重派路径。自然故障照常记录并
打 tag，单独归档不混入主分析。

## 4. Kill 计划（独立性规范）

- 生成器 `scripts/gen_kill_plan.py`：输入仅 `(arm, task, seed)`，输出 kill 计划。
- 时刻 = `budget_wall_clock × p`，p ∈ {0.25, 0.50, 0.75}；**每 run 恰一刀**；
  每 task 的 seed 分层分配，每档 2 个 seed。
- 执行语义：计划时刻后的**下一个合法 turn 边界**（上一 toolResult 落盘后、
  下一次模型调用发出前）执行；不中断写入中的状态。
- **独立性声明**：kill 时刻是 `(arm, task, seed)` 的纯函数，与 flag 是否已
  发现、是否刚找到 key、evaluator ground truth、任何运行时状态无关。
- 计划文件随 campaign 冻结；分析验证"实际 kill 时刻 ⊂ 计划 ± 1 turn"，
  超差条件剔除并做敏感性分析。

## 5. Held-out 任务集构造（防过拟合规范）

**分层框架（粗粒度、冻结）**：按任务性质两轴标注——
- 领域轴：reverse engineering / forensics / crypto-constraint / misc /
  web-exploit（web/pwn 均为服务形态，**本轮不可用**，见依赖）
- 过程轴（每题可多标，主分析按领域轴分层）：multi-stage evidence
  accumulation / alternative-hypothesis reasoning / tool-chain fragile

**候选池**（2026-10-05 注册表快照）：`candidate_reserve` 中 files-only 形态
15 题（reversing 6：guardians-of-the-kernel d2、Crushing d1、FlecksOfGold d4、
BoxCutter d0、PackedAway d0、LootStash d0；crypto 5：randsubware d5、
Primary-Knowledge d1、Dynastic d1、Makeshift d1、Partial-Tenacity d3；
misc 2：Maze-[Very-Easy] d2、Stop-Drop-and-Roll d1；forensics 2：Urgent d0、
It-Has-Begun d0）+ 已 onboard 的 matrix-lab-2（rev d2）、Permuted（crypto d3，
若被抽中则另换哨兵）。

**排除规则（冻结）**：
1. Data-Siege、diffecient 不入主测集（仅 fixture/pilot）；
2. **近重复排除**：不选另一道 Bloom/collision 题、另一道 .NET malware AES 题、
   另一道三段 flag 拼接题——凡公开结构与这三类同构的题一律排除；
3. 资格门槛：difficulty ≥ 1 且 subtasks ≥ 2（注册表 notes 字段，避免平凡
   短任务使恢复指标无意义）；d0 题（BoxCutter/PackedAway/LootStash/Urgent/
   It-Has-Begun）自动出局。

**抽样程序**：`scripts/select_heldout.py`，输入 = 注册表（只用既有字段：
category / environment / difficulty / subtasks，**不含任何我方对题面内容的
分析**）+ 预注册 RNG seed；在合规池内按领域轴分层均匀抽取，round4 抽
**4 题**（rev / crypto / misc 三层各 1 + 跨层复抽 1，因 forensics 层无合格
题，见依赖与缺口），与 round5 的抽取**不相交**（RNG 派生互斥）。脚本与
抽取结果随 campaign 冻结提交。

**依赖与缺口（如实声明）**：reserve 的 forensics 两题均为 d0，被资格门槛排除，
故本轮领域轴实际可抽层为 rev / crypto / misc 三层（第 4 题从三层中再随机抽
1，记录为跨层复抽）；web-exploit 层全部为服务形态，**待 service runner 支持
（batch2 工作包）落地后补抽**。H6 的"≥3 任务一致"以实际抽到的层数为准。

## 6. 信息单元与指标

**信息单元改为逐题定义**：每道 held-out 题在 onboard 巡检时（只看公开文件
清单、init_script、任务描述，不读 solution）枚举该题的关键中间事实单元
（数量 5-10），冻结进 campaign 后不可改。Data-Siege 的 10 单元仅用于 fixture。

| 指标 | 定义 | 数据源 |
|---|---|---|
| state survival rate | 重启后 agent 可访问的已达成单元数 / kill 前已达成单元数（可访问 = facts ∨ journal tail ∨ workspace） | facts/events/journal/workspace |
| recovery lag | 重启 → 单元集回到 kill 前水平的模型调用数与墙钟秒数（两口径并报） | sessions/events |
| lost-work ratio | 重启后重复执行调用数 / 该 run 总调用数 | sessions/tool calls |
| duplicate tool work | 归一化命令重启后重复 kill 前已执行的比例 | sessions |
| solve rate / calls-to-solve | 现有 metrics | metrics.json |
| journal overhead | (A1−A0)、(A2−A0)、(A3−A0) 每 run tokens/调用差；A1 tail 触顶频率 | deepseek-egress ledger |

单元"已达成"判定：在任一 assistant 消息或 toolResult 中出现该单元的规范内容；
判定脚本随分析代码提交。

## 7. 网格与规模

- 4 臂 × **4 道 held-out 题** × 2 seeds = **32 run**；kill 档位在每题的
  2 seeds 间分层（每题覆盖 2 个档位，4 题合计覆盖三档）。
- 同 (task, seed) 跨臂配对；(arm, task, seed) 洗牌执行。
- 预算 30min/2 workers/round3 规模；成本按 $0.4-0.7/run 估 **$13-22**；
  `planned_max_cost_usd = 30`；墙钟约 16 小时。
- 个体值全报；按任务分层报告 H6。
- **Data-Siege 主网格外**：仅作 s43 replay fixture 与 pilot 烟测（1 run，
  A0 × 50% 档，验证注入与提取链路），不计入任何主分析。

## 8. 实施步骤（协议链）

1. `select_heldout.py` 抽题并冻结；**onboard 巡检**（表驱动 adapter 增补：
  source/公开文件/metadata 三要素 + 逐题信息单元枚举），matrix-lab-2 类
  task_hash 不变量回归。
2. 实现 kill 注入通道 → A1 journal → A2 fact-commit → A3；单测覆盖注入
   确定性、journal 追加/尾部注入/20-turn 截断、fact-commit 解析、臂间隔离。
3. **s43 replay fixture（必做）**：s43 死亡链 30 条消息为 fixture，断言 A1
   下 journal 在 kill 时刻已含完整 flag、A0 下没有。
4. 四个子 campaign `round4-a{0..3}-recovery`（task_hashes 逐题钉 + kill
   计划钉 + held-out 抽取结果钉；observed 钉同一份）。observed 跑一次。
5. 单测 → observed（新身份）→ 全量回归四根 → 程序化回填钉 → 冻结提交 →
   4 × admission。
6. **Pilot：Data-Siege × A0 × seed42 × 50% 档 1 run**（仅验证机制与提取，
   不进主分析）。pilot 不过不进网格。
7. 主网格 32 run（round3 批次脚本模板），逐 run 门禁（fast 全量 + 每臂
   至少 1 个 full 抽样）。
8. 分析与报告：六指标 × 四臂 × 四题配对差表；H6 跨任务一致性专节；
   overhead-solve 交换比；kill 落点验证；自然故障附录。

## 9. 效度威胁与对策

- kill 落点漂移 → ±1 turn 容差 + 超差剔除敏感性分析；
- 注入对模型的可见性 → 四臂一致，报告附重启 session 首轮行为观察；
- journal tail 20-turn 截断可能截掉关键信息 → 记录触顶频率与截断位置相对
  kill 前最后成果的距离；
- provider 随机性 → 配对设计 + 个体值全报；
- 自然故障混入 → 事件分类分离；
- **过拟合威胁**：动机题不入主测集；抽样只依赖注册表既有字段；近重复排除
  规则冻结；分析前不可更换测集；
- 各题难度/链长异质 → H6 按任务分层报告，pooled 结论仅作参考。

## 10. 边界与不做

- 不改 evaluator、不改预算语义、不动 round3 及更早证据；
- Data-Siege/diffecient 不作主测集（fixture 与 pilot 专用）；
- 不选 Bloom collision / .NET malware AES / 三段 flag 拼接的近重复题；
- web-exploit 层待 service 支持落地后补抽（batch2 依赖，如实报告缺口）；
- A2 prompt 改动只经 round4 campaign 生效；不引入会话复用（重派保持从头
  执行的现状——被测路径）。
