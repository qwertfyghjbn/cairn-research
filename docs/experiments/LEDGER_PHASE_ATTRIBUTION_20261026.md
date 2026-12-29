# Ledger 阶段协议归因与调度消融（2026-10-26）

数据来源（全部为已归档工件，无新模型调用）：

| 条件 | 运行 | 调度器 | V4-Lite | v4lite_gate | seed |
| --- | --- | --- | --- |---|---|
| A-palo | run-20261018-6304e7bf17a5 | 原异步 Review | 无（v3 台账，无闭环义务） | 未配置 | 44 |
| A-killer | run-20261018-02d24aaf5813 | 原异步 Review | 无 | 未配置 | 43 |
| B-palo | run-20261025-d1c0b8f2ab30（r1）→ run-20261025-c2a0796a5262（r2） | 阶段式 + Planner-Closer | enforce | enforce | 43 |
| B-killer | run-20261025-82fe602ea1fa | 阶段式 + Planner-Closer | enforce | enforce | 43 |

四次运行共同配置：deepseek-flash、2 Worker、192 次调用预算、round5-ledger Prompt、hypothesis-ledger-v3。A 与 B 的 pi 系统提示逐字节一致（仅差 Current date 行）。r1 是 Closer 修复前的运行，仅用于「分类义务注入」的对比。

## 1. Planner-Closer 分类质量

两次维护各一次模型调用，全部 target 一次分类完成，无拒绝、无重试：

- B-palo phase-2：4 个 pending，接受 6 条 op（4×classify_target + 2×set_next_experiment），2 条 `scope_unchanged`（带 scope_key）+ 2 条 `replace_next`，`repeats_avoided=2`。
- B-killer phase-2：6 个 pending，接受 9 条 op，3×`scope_unchanged` + 3×`replace_next`，`repeats_avoided=3`。

证据支持核对（新 next 是否引用已登记 attempt 的具体结果）：

- B-palo h-in 的新 next「Follow h-in-a4: parse the .init_array constructor at 0x8222810（objdump renders .data shifted）」直接引用 SUCCESS attempt h-in-a4 的结论（0x8048210 是 __libc_start_main 的 PLT 桩、.init_array 构造器）。rc4-keystream 的新 next（查 0x8227560..0x8227574 的实际填充）针对 rc4-a1/a2 两条 FAILED 的真实缺口（静态解码对不上 hash、运行时 SIGSEGV）。有据。
- B-killer h-sparse 新 next（mod 103 代数关系）来自 a-ge/a-mapping 的「96/96 符号映射歧义」结果；h-keystream-eq 新 next（明文语言模型）来自 a1 的等位统计。有据。
- 弱点一条：B-killer 对 h-flag-not-in-file 的 a1 已记 INFEASIBLE（取不到外部材料），新 next 仍写「Recall or obtain the … write-up」。方向与已判不可行的方法相邻，属于分类质量里唯一可挑剔处。

## 2. Maintenance-to-Action Adoption

- B-palo：维护 13:46:15 完成，Reason 随即（13:46:26）创建 i004/i005，两条描述直接采用维护后的 next（i004=解析 raw .init_array；i005=把 flag 与 argv 解耦/查结构体实际填充）。**采纳成立**。但执行窗口只剩约 45–65 秒，i004/i005 未 conclude、无 rev4、无新 Fact，预算即耗尽。
- B-killer：维护 13:52:14 完成后第一波 Reason（13:52:47 的 i002/i003）是通用复核方向，未采用维护 next；第二波（13:55:34 的 i004/i005）两条描述携带台账具体证据（值集 {6,26,34,69,76,94,96}、4514=74×61），与 h-sparse/h-keystream-eq 的新 next 对齐。第一波完整执行并产出 f002/f003；第二波仅约 90 秒即耗尽，未 conclude。

结论：维护结论确实进入了后续规划，不存在「模型忽略新证据」；但两次运行里直接采纳维护方向的那批 Intent 都是在预算尾部派发的。**palo 全程无维护后完整执行机会；killer 有一波完整机会、一波没有**。若把这两次当作「维护无效果」的判据，会把执行机会不足误读为采纳失败。

## 3. Reason 调用与预算占比

按请求分类（代理请求逐条标记；「携带分类义务」= 提示中含 _classification_turn）：

| 运行 | explore | bootstrap | reason | 维护会话 | 携带分类义务的请求 |
| --- | --- | --- | --- | --- | --- |
| A-palo | 138 | 48 | 6 | 0 | 0（gate 未配置） |
| A-killer | 139 | 41 | 12 | 0 | 0 |
| B-palo r1（Closer 修复前） | 90 | 38 | 11 | 0 | **53（27.6%）** |
| B-palo r2 | 114 | 64 | 12 | 2 | 2 |
| B-killer | 128 | 55 | 7 | 2 | 2 |

- 阶段协议没有降低 Reason 的绝对次数（A-killer 12 vs B-killer 7；A-palo 6 vs B-palo 12，后者含 2 次合同失败重试）。Reason 占比在两种调度下都是小头（3%–6%）。
- 真正省下来的是 r1 那种形态：53 个 Worker 请求（27.6% 预算）带着分类义务却零产出；r2/killer 把同一义务收敛为 2 个请求的专用维护会话并实际完成分类。
- r2 的 bootstrap 占比偏高（64 vs A-palo 48）属于会话内工具轮次差异，与调度协议无关。

## 4. Intent 质量

- A-palo（seed 44）：i002–i005 为「表征 f001 / 独立复证 / 攻 0x8048210 结构体校验级 / 静态反推期望结构体」，聚焦且互不重复。
- B-palo：i002/i003 与 A 期同型（表征/复证）；i004/i005 来自维护后的台账证据，方向比 A 期 i004/i005 更具体（点名 .init_array 与结构体填充来源）。
- A-killer：9 条 Intent 覆盖方案识别、统计弱点、共享源流、base-103、题源回收，多样性最好。
- B-killer：5 条，前两条为通用复核，i004/i005 携带具体证据值。
- 两代的新 Intent 都有 from-fact 依据、无凭空方向；差异在数量与多样性（A-killer 9 条 > B-killer 5 条），原因是阶段协议下每阶段只判一次、且预算尾部已无新机会。

## 5. 重复失败探索

- B-palo：rc4-a1（静态解码）与 rc4-a2（改检查强跑）失败后，后续方向转为「查实际填充来源」，未重复；h-in-a3（NOP 三处检查）失败后 i005 转向解耦 argv，未重复。
- B-killer：7 条 attempt 无 FAILED（2 SUCCESS 组 + 1 INFEASIBLE），无重复。
- A 期同样未观察到对已失败方法的重复执行。
- 结论：这两题上「重复失败方法」不是主要损耗；台账 + 分类（repeats_avoided 2/3）至少在结构上封住了 next 的原地重提。

## 6. Novel Evidence per Call

新 Fact（不含 origin/goal）与台账 attempt：

| 运行 | 新 Fact | 台账 attempt | 新 Fact/192 | attempt/192 |
| --- | --- | --- | --- | --- |
| A-palo | 4 | 4 | 0.021 | 0.021 |
| A-killer | 7 | 11 | 0.036 | 0.057 |
| B-palo r2 | 3 | 7 | 0.016 | 0.036 |
| B-killer | 3 | 7 | 0.016 | 0.036 |

单位调用的图证据产出，阶段协议没有提高，两题都低于 A 期。台账 attempt 密度与 A-killer 持平（0.036）、高于 A-palo。Fact 变少的解释需要拆开：r2 换掉了 2 条 invalid_field 拒绝（FAILED attempt 漏 result，属预期拒绝、不动契约），但这只影响 attempt 行不直接影响图 Fact；更主要的是 r2/killer 的完整执行波次比 A 期少（A-killer 有 4 波 explore，B-killer 2 波＋1 波饿死），预算被 bootstrap 轮次与尾部空转吃掉。**不能把 Fact 下降单独归因于调度，也不能归因于那两条拒绝。**

## 7. 调度消融对照（A/B）

可比性声明（必须连同结论一起读）：

1. A 期代码为 2026-10-18 版：异步 Review、无阶段门、无 V4-Lite（台账停在纯 v3，两台 A 运行无 obligations 字段）；B 期为 2026-10-25 版：阶段协议 + V4-Lite enforce + 真实 Closer。**因此本对照测的是「阶段协议 + V4-Lite 闭环」捆绑包 vs「异步 Review、无闭环」，不是调度器的单独效应。**归档中没有「V4-Lite + 异步 Review」组合的运行（V4-Lite 落地晚于异步 Review 被替换），且当前代码中异步派发已被存根化，无法在不回退代码的情况下补做严格 A 组。
2. A-palo 是 seed 44，B-palo 是 seed 43（Provider 不支持 seed，模型侧不受影响，但记录在案）。
3. 系统 Prompt 逐字节一致（差 Current date）；Prompt 组同为 round5-ledger，差异在于 B 期按 gate 注入闭环段。

结果：

| 指标 | A-palo / A-killer | B-palo r2 / B-killer |
| --- | --- | --- |
| 状态 | UNSOLVED ×2 | UNSOLVED ×2 |
| 完整 explore 波次 | 2 / 4 | 1 / 2（各外加一波饿死） |
| 新 Fact | 4 / 7 | 3 / 3 |
| abandoned | 2 / 0 | 0 / 0 |
| 闭环处理 | 无此机制（义务不存在） | 2 次 100% 分类完成，repeats_avoided 2/3 |
| 重复判决/重复领取 | 未观测（无阶段事件） | 0（每阶段恰一次判决） |
| 分类义务开销 | — | 2 请求/次 vs r1 的 53 请求 |

捆绑包的净效应：调度稳定性与闭环收尾是明确的改善（每阶段一次判决、无重复领取、义务全部落地、义务收敛到专用会话）；探索产出（Fact/调用）在两题上都低于 A 期，主要来自完整波次减少与预算尾部饿死，而非方向质量下降。

## 8. 追加归因：初始化与前期执行为何多花预算却不见产出（2026-10-26）

按 session 画像（assistant 轮次 = 一次 LLM 调用；tool_calls ≈ 轮次）：

| 运行 | bootstrap 会话 | 第一波 explore | 第二波 | 尾波 | 尾波结局 |
| --- | --- | --- | --- | --- | --- |
| A-palo | 47 轮 | 45+44 | 12+37 | —（无尾波，i005 未结论） | 预算耗尽前完成 |
| A-killer | 40 轮 | 40+21 | 34+15 | 若干 1–3 轮小会话 | i008/i009 未结论 |
| B-palo | **64 轮** | 32+41 | — | 16+26 | 429 中断，0 结论 |
| B-killer | **54 轮** | 47+49 | — | 14+17 | 429 中断，0 结论 |

逐层解释：

1. **bootstrap 的开销是循环形状的，不是固定值。** 它的硬约束只有 120 秒墙钟，而每次工具往返约 2 秒，所以调用次数上限实际是「120 秒内能塞多少轮」。r2 的 bootstrap 会话 63 次 bash 里约 44 次是同一模式的「cp 到 /tmp → 改 0x86c3–0x86cf 附近一个字节 → 校验 hex → 运行」的字节补丁循环。这一段本质上是探索工作，却发生在 bootstrap 角色里：不进台账、不立 Intent、不产生 conclusion，最终只压缩成 1 条表征 Fact。**bootstrap 的产出上限就是 1 条 Fact，边际调用的证据产出≈0。**r1 是 38 轮、A-palo 47、B-killer 54——轮次差异的主因是每轮耗时（见 §9 逐轮时序：B 期每轮快 0.4–0.5 秒，同样的 120 秒就多出 14–17 轮），任务提示本身只差 ledger 注入段的约 800 字符（§9 第 1 项）。
2. **每个 explore 会话也是「整块计价」：** 120 秒超时下每会话 32–49 轮 + conclude，无论中途发现多少，付费相同。证据只在 conclude 落账那一刻入账。
3. **波次算术因此变得苛刻。** 192 − bootstrap(54–64) − reason(7–12) − 维护(2) ≈ 114–129 次调用，只够 1 个完整波（2×~45 ≈ 90–96）加一个被拦腰斩断的尾波（31–42 次）。尾波在所有四次运行里都是结构性地注定失败：预算恰在会话中途耗尽（429），无 conclude、0 Fact。A 期同样有尾波损耗（i005/i008/i009 未结论），但 A 期 bootstrap 便宜 7–24 次，正好差出半个到一个完整波。
4. **阶段协议本身的开销可以排除。** 维护 2 次调用；r2 的 reason 12 次里有 2 次合同失败重试（killer 为 0）；冻结/派发不耗调用。B 比 A 多花的初始化预算全部落在 bootstrap 循环方差上（palo +17、killer +14），这个量 ≈ 一个完整 explore 会话。
5. 所以「初始化多花、产出不涨」不是调度器新增成本，而是两个核算错位：**一是 bootstrap 在错误的记账单位里干探索的活**（多花的 17 次若发生在 explore 角色，是一半结论的证据量；发生在 bootstrap 角色，产出恒为 1 条 Fact）；**二是部分波次付全价拿零产出**（尾波 42 次调用 0 结论）。B 期两题恰好同时抽中长 bootstrap 循环和被斩断的尾波，两个错位叠加，把「结论 Fact/调用」压到低于 A 期。

可选的对策（未实施，仅记录）：给 bootstrap/explore 会话加「剩余预算感知」的轮次上限；bootstrap 一旦能写出表征 Fact 即提前 conclude；派发前检查剩余预算是否够一个最小完整波，不够就不开新 Intent 而是留作维护/收尾。三者都不动 Prompt、模型与台账规则。

## 9. 小规模历史轨迹审查（2026-10-26，只读归档，无新调用）

### 9.1 Bootstrap 的完整提示、工具配置与启动参数（A vs B）

- **系统提示**：四个运行逐字节一致，仅 Current date 行不同（10-18 vs 10-25）。
- **任务提示（bootstrap 会话首条 user 消息）**：A→B 增加约 811 字符，全部集中在台账注入段。A 期渲染为「No hypotheses recorded yet… + Parser receipts (none) + (ledger file …; revision 0, 0 hypotheses)」；B 期换成 V4-Lite 的 `render_planner_section` 格式：`# Planner view` 头、空账 free-turn 指令（"No open closure. An empty ledger reply is allowed."）、一条完整的 `add_dependency` 围栏模板、以及 `(ledger file …; revision 0; gate enforce)` 标注。其余正文（Task/Output Requirements/Rules/Context）无差异。palo 与 killer 两题的 diff 形状相同。
- **工具配置**：完全一致。两次运行的 bootstrap 请求都是同一组 8 个工具（read/write/edit/bash/grep/find/ls/ledger_read_changes），逐名相等。
- **启动环境**：worker env 键完全相同（EXPERIMENT_MAX_OUTPUT_TOKENS、EXPERIMENT_WORKER_ID、PI_API_KEY/PI_BASE_URL/PI_MODEL/PI_PROVIDER_API），task_types 相同（bootstrap/reason/explore），common_env 都只有 CAIRN_PI_EXTENSION。pi 的会话启动 argv 未逐字归档，但由同一 driver 代码生成且两代之间该代码无相关变更（推断，标注）。

结论：B 期 bootstrap 的行为差异不能归因于工具或启动参数；提示差异仅约 800 字符的台账注入段（含 free-turn 指令），是否促成更长的补丁/统计循环无法由单样本证明。

### 9.2 代理请求数与会话轮次的口径统一

| 运行 | 代理请求 | 会话 assistant 消息 | 其中 error 渲染 | 真实轮次（toolUse/stop/length） | 差 |
| --- | --- | --- | --- | --- | --- |
| A-palo | 192 | 199 | 11 | 188 | 请求多 4 |
| A-killer | 192 | 189 | 2 | 187 | 请求多 5 |
| B-palo | 192 | 193 | 1 | 192 | 0 |
| B-killer | 192 | 190 | 2 | 188 | 请求多 4 |

- `error` 渲染（stopReason=error 且带 errorMessage）是 429/网关错误的会话内呈现：它们既是代理请求又占一条 assistant 消息。个别请求（每运行 0–5 条）没有留下任何会话消息（连接级失败）。无重复 id。
- 结论：**口径统一后每次运行的真实模型轮次为 187–192，与代理 192 的差 ≤5**。§8 的会话轮次统计不受影响（四个 bootstrap 会话均正常以 stop 收尾，无 error 轮）；逐类核对中 B 两运行的 bootstrap 代理数与会话轮次精确相等，A 两运行差 +1。

### 9.3 每轮耗时 vs 循环次数

bootstrap 会话逐轮时序（assistant→toolResult 为工具执行，toolResult→下一 assistant 为模型时延）：

| 运行 | 轮次 | 周期中位 | 模型时延中位 | 工具执行中位 |
| --- | --- | --- | --- | --- |
| A-palo | 47 | 2267ms | 2171ms | 62ms |
| A-killer | 40 | 2606ms | 2293ms | 99ms |
| B-palo | 64 | 1834ms | 1736ms | 65ms |
| B-killer | 54 | 1902ms | 1902ms | 73ms |

- 四个会话的结束结构一致：循环在 ~113–117 秒被 timeout 注入的 user 消息打断，随后一条 stop=stop 的收尾轮在 ~127–130 秒完成提交。**轮数 = 有效循环时长 ÷ 每轮周期**，不是不同的上限。
- 差异主要来自**每轮耗时**：B 期模型时延中位比 A 期快约 0.4–0.5 秒（1.7–1.9s vs 2.2–2.6s），工具执行中位 62–99ms 可忽略。0.45s × ~113s ≈ 差出的 14–17 轮。
- B 期更快的可能机制（推断，归档无法直接验证）：补丁/统计循环轮的输出更短（几个 token 的 bash 调用），且同一会话内重复上下文的 KV cache 命中率更高；A-palo 的首轮时延 p90 明显更高（5352ms vs 2167ms）也提示其单轮更重。

### 9.4 字节补丁循环的产出与交接

B-palo bootstrap 62 次 bash 的构成：23 次 patch_write（13 个不同偏移：0x86b3–0x8722 共 11 个 + 0x16e2c8、0x16e304）、8 次字节校验、3 次运行补丁二进制、20 次反汇编、其余为识别/strings。对照 A-palo bootstrap：**0 次补丁**（11 次运行原版 + 19 次反汇编）。killer 两代 bootstrap 都是 python 统计 heredoc 循环（A 37 次、B 52 次「分析」类），无补丁。

补丁循环的直接行为学产出：样本中补丁运行全部回到同一 banner（"First we crack the shell…"，exit=4）或 Permission denied/file 探测——**零行为突破**，产出是负结果（哪些补丁不改行为）加 13 个已排除的偏移。

交接核实（真实发生）：

- f001 明确记载可复用工作副本（/tmp/wb、/tmp/wc 等），f003 记载 /tmp/pa、/tmp/pa2、/tmp/pa3、/tmp/pa4；
- 台账 attempt 直接继承补丁方法：h-in-a2「Patch /tmp/wb to substitute known argv values…」、rc4-a2「Modify the check at 0x8048802/0x8048807 so the binary runs…」；
- 尾波 explore（i004/i005 的会话 ad30a20b、eec06ccc）的提示里出现 /tmp/wb、/tmp/wc——维护后方向的 Intent 也在复用补丁工作区；
- 补丁循环还暴露了「objdump 渲染 .data 偏移错位」这一观察，它正是 i004 方法（raw bytes 解析 .init_array）的前提。

结论：44 次补丁循环没有买到直接行为学观察，但买到三样间接产物——可复用工作副本（被后续 explore 继承）、负结果清单、「objdump 偏移错位」的关键观察。以 33% 预算计，这个交换是昂贵的；且它发生在 bootstrap 角色，绕过了台账与 Intent 的记账，只有最后压缩进 f001 的那一小部分被显式交接，其余靠工作区文件本身的持久性隐式交接。

## 10. 局限与后续

- 严格意义的调度器单独效应需要「V4-Lite gate=enforce + 异步 Review」，当前代码无法不回退实现；如要做，需临时恢复 `_dispatch_pending_review` 的旧路径并冻结版本，成本一次 192 调用运行。
- 更便宜的下一步消融是「当前代码、gate off vs enforce」：隔离 V4-Lite 闭环层本身（调度协议恒定）。
- 维护时点问题值得单独修：palo 的维护发生在预算只剩 3% 处。可考察在预算水位低于阈值时把维护提前到本阶段开头，或对「维护后至少留出一波执行预算」做硬约束。
