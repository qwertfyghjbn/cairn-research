# round5 假设台账对照实验设计（预注册稿，v2；v2.1 修订见 §10）

- 日期：2026-10-05（v2 修订：held-out 分层抽样，防架构对动机题过拟合）；
  2026-10-09（v2.1 修订：步骤 1–2 实施后契约审计，含台账 schema v2、
  禁词门禁改域、extractor 校准重定义与评价口径细化，全部差异与理由见 §10；
  v2 原文保留于提交 7e3fafa/7ab1317，可在 git 历史核对）；
  状态：**已结案（2026-10-11）。预注册假设原文不改；裁决见 §11**
- 范围：**held-out 分层随机抽取的文件题集**（见 §4）；diffecient 与
  Data-Siege 降级为提取器校准 fixture 与 pilot 烟测专用，**不进入主网格**
- 对照：B0 baseline（现行 prompt）× B1 hypothesis-ledger-v1（一般状态机台账，
  **不含任何领域提示**）
- 动机证据：`smoke-results/20261004-round3-boundary/trajectory-analysis*.txt`

## 1. 动机与泛化主张

round3 中 diffecient 0/3：三 seed 全部生成过目标假设（"shares all 47 digest
positions — second-preimage collision" 级原话），但每次以"~2^1504 →
infeasible"自我否定后遗忘，从未执行一次真实 discriminating test，跨 worker
重复推导同一否定结论。

**待检验的泛化主张（非题目特异性）：hypothesis ledger 应当在各种不确定搜索
任务上减少错误否定与重复推导**——不是只在"Bloom 碰撞"这一道题上有效。
因此主测集必须是独立抽取的 held-out 任务集；diffecient 只用于提取器校准与
机制动机 fixture。

## 2. 预注册假设

| # | 假设（方向跑前冻结） |
|---|---|
| H-B1a | hypothesis repetition rate：B1 < B0 |
| H-B1b | 目标类假设获得 ≥1 次真实 discriminating test 的 run 占比：B1 > 0（B0 的 round3 基线为 0，本轮重新测量） |
| H-B1c | false rejection rate：B1 < B0 |
| H-B1d | solve rate：B1 ≥ B0（不要求统计显著） |
| H-B1e | overhead 有界：ledger token/调用增量可量化且不失控 |
| H-B1f | 无害哨兵：稳定易题上 B1 不劣于 B0 |
| H-B1g | **跨任务泛化**：H-B1a/H-B1c 方向在 ≥3 道 held-out 题上一致（任务间异质交互单独报告） |

注：round3 三 seed 只是动机样本；held-out 题上"目标类假设"由各题 run 内
transcript 事后聚类定义（§5），不预设哪条假设正确。

## 3. 两臂定义

| 臂 | 台账 | 说明 |
|---|---|---|
| B0 | ❌ | 现行 prompt 语义，不动 |
| B1 | ✅ | hypothesis-ledger-v1，仅一般状态机 |

**B1 机制（三组件）**：

1. **共享台账文件** `/home/kali/workspace/.cairn/hypothesis-ledger.json`：跨
   session、跨 worker；session 启动时 driver **全量注入**首上下文（不设截断；
   台账大小记入 overhead 观测）。
2. **结构化更新侧信道**：turn 边界输出规定 JSON（新增假设 / 状态更新 /
   登记 attempt / 填 next discriminating experiment），parser 解析并原子更新。
   **状态迁移合法性由 parser 强制**，违反规则的迁移直接拒绝并回执原因。
3. **Prompt 模板（只含一般状态机，零领域词）**：对每个重要假设维护
   statement / supporting evidence / contradicting evidence / status /
   attempted methods / 每法失败原因 / next discriminating experiment；
   注入当前台账与上一 session 结论摘要。

**状态机（冻结，v2 口径见 §10 A1）**：

```text
Hypothesis:  OPEN | SUPPORTED | REFUTED | DEFERRED
Attempt:     UNTRIED | RUNNING | FAILED | INFEASIBLE | SUCCESS
```

**冻结推理规则**：方法级 INFEASIBLE/FAILED **不得**使上层假设变为 REFUTED；
只有与假设本身矛盾的证据（contradicting evidence 非空且引用具体证据）才允许
REFUTED。同时写入 prompt（一般措辞）与 parser（确定性强制）。

> **v2.1 A1（schema v2，语义修订）**：v1 实现（7ab1317）额外把 REFUTED 与
> SUPPORTED 终态化（不可脱离）。设计 §3 冻结范围并不含迁移图本身，终态化
> 属过度约束——它禁止 Agent 随新证据修正判断，并迫使"重开"以新假设 ID 记
> 账，扭曲 repetition 指标语义。v2 放开：`REFUTED→OPEN/SUPPORTED`、
> `SUPPORTED→OPEN` 在**同一 op 引用至少一条证据**时合法；OPEN/DEFERRED 之间
> 自由挂起与恢复。进入判定态的证据要求（REFUTED←contradicting，
> SUPPORTED←supporting）不变；方法级失败不触碰假设状态的核心规则不变。
> 同 op 证据要求是结构校验（是否随证据提交），parser 不判断证据内容真伪。

**禁词表（B1 prompt 硬门禁，v2.1 A2 改域）**：`Bloom`、`MurmurHash`、
`collision`、`second preimage`、`constructive collision`（含大小写变体）。
**只扫描 B1 的静态指令模板**（渲染前的模板文本，含 ledger 说明节）；动态
内容——任务输入、历史消息、工具输出、台账内容、session 结论——一律不扫：
held-out 题正当含有这些常用词时，扫动态内容会拒绝 Agent 的正当推理记录或
令渲染失败。禁词检查只能证明模板不含指定词，不能单独证明无语义领域化；
后者由 §7 步骤 9 的 prompt 全文留档与人工抽检覆盖。

## 4. Held-out 任务集构造（防过拟合规范）

**分层框架（粗粒度、冻结，与 round4 共用定义）**：领域轴（reverse
engineering / forensics / crypto-constraint / misc / web-exploit——web/pwn
均为服务形态，本轮不可用）；过程轴（multi-stage evidence accumulation /
alternative-hypothesis reasoning / tool-chain fragile，可多标）。
round5 主测**不确定搜索类**：抽样向 crypto-constraint 与
alternative-hypothesis 过程标签倾斜。

**候选池与排除（与 round4 相同，冻结）**：`candidate_reserve` files-only
15 题 + matrix-lab-2、Permuted（若被抽为哨兵则移出测集）；排除
Data-Siege/diffecient（fixture 专用）；**近重复排除**：不选另一道
Bloom/collision 题、另一道 .NET malware AES 题、另一道三段 flag 拼接题；
资格门槛 difficulty ≥ 1 且 subtasks ≥ 2（d0 五题出局：BoxCutter/PackedAway/
LootStash/Urgent/It-Has-Begun）。

**抽样程序**：`scripts/select_heldout.py`（与 round4 同脚本、不同 RNG
派生 seed，抽取**互不相交**；只用注册表既有字段，不含我方题面分析）：
round5 抽 **4 题**——crypto-constraint ×2、reversing ×1、misc ×1
（forensics 无合格题、web-exploit 待 service 支持，缺口如实报告）。

**哨兵（无害检查）**：另选 1 道稳定易题（预注册：matrix-lab-2，round3
3/3 且 233-315s）× {B0,B1} × 2 seeds = 4 run；哨兵不入主测集分析，只回答
"ledger 是否拖慢本来顺畅的题"。

**依赖**：候选题 onboard 巡检（表驱动 adapter 增补 + task_hash 冻结）；
web-exploit 层留待 service runner 支持（batch2）落地后补抽。

## 5. 指标（两臂同一 transcript 提取器；B1 台账为附加真值视图）

**"目标类假设"的逐题事后定义**：对每道 held-out 题，分析阶段从全部 run 的
transcript 聚类出主要假设类（预注册聚类规则：语义相似度 + 关键实体重叠），
**不预设哪条正确**；若某 run 解出，其 solve 路径所依赖的假设类记为该题的
valid 类。false rejection 仅对 valid 类与"run 内曾被 SUPPORTED"类计算；
无 run 解出的题，false rejection 退化为"全方法 INFEASIBLE 的假设类占比"
（描述性，不入主检验）。

| 指标 | 定义 | 口径 |
|---|---|---|
| hypothesis repetition rate | 同一假设类"提出→不可行→消失"episode 数 / run；跨 session/worker 分别统计 | B0 transcript 提取；B1 双口径 |
| proposal → experiment conversion | `tested / proposed` 与四态分布（proposed / tested / supported+refuted / abandoned-without-test）；看点 = 主要假设类获得 ≥1 次真实 discriminating test 的比例 | "真实 test" = 提出后 N turns 内指向该假设的已执行工具调用；B0 预注册关联规则（关键词重叠），B1 台账确定性判定；两臂同规则 |
| false rejection rate | valid 类假设曾被判 rejected/infeasible 的 run 占比（B0：transcript 否定语句；B1：ledger 状态含全方法 INFEASIBLE） | 逐 run 二值 + 原文引用 |
| ledger overhead | (B1−B0) tokens/调用差；台账条目数与大小峰值 | deepseek-egress ledger |
| solve rate / calls-to-solve | 现有 metrics | metrics.json |

> **v2.1 A6（评价口径细化）**：两臂必须使用尽可能一致的行为评价口径；主证据
> 是原始 transcript 与真实工具调用轨迹，B1 台账只是辅助诊断视图——不因结构
> 化状态直接认定某项行为发生。逐指标约束：
> 1. **conversion**：真实 test 必须有已执行的工具调用证据（transcript 关联规
>    则两臂同规则）；B1 attempt 记录不单独采信。
> 2. **false rejection**：区分四类事件——(a) 明确否定假设、(b) 方法暂时不可
>    行、(c) 已试方法全部失败、(d) 单纯 DEFERRED；只有 (a) 计入主指标，(b)(c)
>    单独报告，(d) 不计。无 run 解出的题不把缺少有效路径的猜测强行标为
>    false rejection。
> 3. **repetition**：两臂用同一语义聚类规则（预注册，含聚类阈值），避免 B1
>    因台账结构天然更易识别；台账口径与纯 transcript 口径各出一份并报告差异。
> 4. **overhead**：调用数、token、台账条数与大小峰值、注入成本（dispatcher
>    侧 injections/hypotheses 观测与 watch stats 随 manifest 落盘）、上下文占
>    用影响。
> 5. **solve rate**：独立于台账的现行判定，不变。
> 关联规则（N-turn 窗口、重叠阈值）预注册 + 敏感性分析照旧；不为单个指标
> 堆砌题目特异性关键词。

## 6. 网格与规模

- 主网格：2 臂 × **4 道 held-out 题** × 2 seeds = **16 run**；同 (task,seed)
  跨臂配对；(arm, task, seed) 洗牌执行。
- 哨兵：matrix-lab-2 × {B0,B1} × 2 seeds = 4 run。
- 30min/2 workers/round3 规模预算；成本估 **$8-14**；
  `planned_max_cost_usd = 15`；墙钟约 9-10 小时；个体值全报。

> **v2.1 A3（实施注记，网格规模修订）**：抽样实际抽中 3 题——misc 层无合格
> 题（Maze-[Very-Easy] 与 Stop-Drop-and-Roll 的 subtasks=1，资格门槛排除后
> 该层为空），缺口如实冻结于 round5-information-units.json。主网格 =
> **2 臂 × 3 题 × 2 seeds = 12 run + 哨兵 4 run**（原估 16+4）。seeds 钉
> **(43, 59)**（本次补齐预注册；沿 round4 先例，pilot 用 seed 42，不与网格
> 任一 (task,seed) 格重叠）。成本上限与预算档不变。

## 7. 实施步骤（协议链；v2.1 修订步骤 3–9）

1. ✅ `select_heldout.py` 抽题（与 round4 互斥）并冻结；onboard 巡检增补
   adapter 表与 task_hash（已完成，7e3fafa；实施结果与 §10 A3）。
2. ✅ 实现台账三组件 + 状态迁移校验器（含冻结 REFUTED 规则）+ 一般状态机
   prompt 模板（已完成，7ab1317 = schema v1；§10 A1/A2 修订后为 v2）。
3. **冻结测试套件**（零 API，`cairn/tests/test_ledger.py`，随代码维护）：
   - **禁词门禁只作用于 B1 静态指令模板**（渲染前的模板文本）；台账内容、
     任务输入、历史消息、工具输出一律不扫（§3 A2）。测试证明：模板含禁词
     即失败；台账内容含禁词时更新照常接受、渲染照常成功。
   - **迁移合法性**：方法级 FAILED/INFEASIBLE 不改变假设状态；无证据的
     REFUTED/SUPPORTED 拒绝；判定态重开（REFUTED→OPEN 等）必须同 op 引用
     证据；DEFERRED 自由挂起/恢复；attempt 终态不可复活、重试登记新 attempt。
   - **更新自由度**：无假设、某 turn 无更新、部分更新（仅证据/仅状态/仅实验
     字段）均合法。**不设每轮更新、最少假设数或最少实验次数门槛**——台账是
     供 Agent 自主使用的记录工具，不是强制工作流。
   - **基础设施**：malformed JSON 块、非法引用、重复 update_id 产生持久化
     回执且不阻断其他更新；原子替换无临时残留；损坏隔离与重建；跨 store
     实例共享 per-path 锁（多 worker 并发 turn 边界不丢更新）；不同 run 的
     台账路径互不相通。
   - **失败恢复**：更新失败（含台账写入失败）只计数记录、产生回执，不杀
     session；Agent 从 parser_receipts 读到拒绝原因后可自行修正重发。
4. ✅ **Extractor 回放校准（零 API，已完成）**：round3 diffecient 三 seed
   transcript 为**只读 fixture**（不改历史证据）。人工标注样本
   `experiments/analysis/fixtures/round5_extractor_annotations_v1.json`（40 条，
   逐条带 run/worker/session/消息序号/verbatim 引文；diffecient 三 seed 全覆盖 +
   Data-Siege 同批次 4 条测试类阳性对照），正例/负例/模糊齐备；extractor
   `experiments/analysis/hypothesis_extractor.py`（通用语言学标记 + 词干重叠
   关联，零题目特异词，两臂同规则）；校准 harness
   `scripts/calibrate_round5_extractor.py`（逐条核对 + 敏感性扫描 + 定性参照
   对比），报告存 `smoke-results/20261009-round5-extractor-calibration/report.txt`
   （本地证据目录）。结果：计分条目 33/34（唯一失败 = AT-03 复现类误报，
   设计预期的已知 FP 模式，两臂共担、分析期语义聚类交叉）；模糊条目 6 条
   只记录不计分。校准迭代 5 项通用修订与 1 项标注修正（AR-07）均记录于报告
   的差异核查段；与"3/3 提出、0 次 discriminating test、全部 infeasible 否定"
   定性参照的差异（原始关联规则输出候选 test >> 0）已逐条核查：候选均为
   复现/准备/绝望扫掠类调用，非目标假设的判别性检验——**不通过加词修复**，
   留待分析期语义聚类与人工抽检。冻结单测
   `experiments/tests/test_hypothesis_extractor.py`（15 项，含真实引语字面量，
   不依赖未跟踪证据）。
5. ✅ 两个子 campaign `round5-b0-hypothesis` / `round5-b1-hypothesis`
   （`experiments/round5.py` + `configs/experiments/campaigns/`，提交
   5529a5a/15e1e01/74e5f5a）。两臂同一软件身份、同任务/seed/预算/工具/调度
   （arm 差异面测试钉死：arm/campaign_id/model/purpose/hypothesis_ledger）；
   observed 跑一次（`smoke-results/20261009-round5-hypothesis/observed-02`，
   单/双 Worker c54 对照全过、零真实请求、源冻结，程序化回填钉）。manifest
   记台账观测块（injections、per-session watch totals、台账字节峰值——
   dispatcher 侧 ledger-observations.jsonl 由 runner 聚合）；run 收尾归档
   最终台账文档（file_run.archive_ledger → hypothesis-ledger.json artifact）。
6. ✅ 协议链已执行：单元测试（round5 合同 11 项）→ observed（新身份）→
   全量回归（487 过；2 失败为并发 round4b 会话的工作树快照测试被共享
   工作树并行演进打破，非 round5 改动所致，已记录）→ 程序化回填钉 →
   冻结提交 → 2× admission（`admission-01-b0/b1` 均 PASSED 11/11 checks，
   真实组件请求，指针已入库）。**步骤 5-6 完成，具备进入步骤 7 pilot 的
   条件**。
7. **Pilot：1 个 B1 run（v2.1 核对后改为独立任务）**：**Makeshift（round4
   主测集 d1 crypto，已 onboard）× B1 × seed 42**——不在 round5 主网格、也
   非哨兵题，pilot 观察不接触任何待测样本；另以 diffecient 单 run 烟测提取
   链，不计入主分析。哨兵 matrix-lab-2 保持完全未接触，无害检查效力不受
   pilot 影响。Pilot **观测清单（非门禁）**：Agent 能自主提出/修正/放弃/
   重开假设；台账跨 session/worker 传播；台账记录与真实工具轨迹对应；无
   台账更新时探索照常；更新失败无静默损坏（含 Agent 直接手改台账文件时的
   隔离重建）；台账大小/注入成本/维护开销可测量。不要求出现特定假设、固定
   写入次数或某种成功轨迹。**若 B1 根本机制失效**（如台账系统性无人使用、
   更新链路不可用），先报告问题及其对预注册实验的影响，不为通过 pilot 临时
   调整语义。
8. 网格 12 + 哨兵 4（§6 A3），round3 批次脚本模板；逐 run 门禁同步骤 6。
9. 分析与报告（口径见 §5 A6）：三主指标 × 两臂 × 三题配对差表；H-B1g 跨任务
   一致性专节——**3 道 held-out 题上的方向一致性是探索性证据**，明确其强度
   限制，不夸大泛化；false rejection 原文附录（区分 a/b/c/d 四类）；overhead
   与台账大小；哨兵结果；关联规则敏感性；B1 全程无更新 run 单列报告。

## 8. 效度威胁与对策

- 模型先验污染两臂同质 → 记录每 run 是否认出题目出处；
- B0 关联启发式 vs B1 确定性 → 规则预注册、两臂同规则，B1 双口径交叉验证
  假阳/假阴率；
- 台账注入改变上下文长度 → overhead 直接量化 + 哨兵臂无害检查；
- "真实 discriminating test" 边界 → 预注册 N-turn 窗口与重叠阈值，敏感性
  分析变动复算；
- **过拟合威胁**：动机题（diffecient/Data-Siege）不入主测集；抽样只依赖
  注册表既有字段；近重复排除冻结；valid 类假设由事后聚类定义而非预设；
  分析前不可更换测集；
- 无 run 解出的题 → false rejection 退化为描述性统计，如实报告不硬检；
- **两臂评价不对称**（v2.1 A6 追加）→ 主证据统一为 transcript + 工具轨迹，
  B1 台账只作辅助诊断视图；repetition 聚类两臂同规则，台账/纯 transcript
  双口径各出一份交叉核对。

## 9. 边界与不做

- 不叠 round4 的 kill 注入（两设计正交，各自单独归因，均验证后再合并）；
- prompt 不出现任何领域词（禁词门禁只作用于静态指令模板，§3 A2）；
- 不改 evaluator、不改预算语义、不动 round3 及更早证据；
- diffecient/Data-Siege 不作主测集（提取器校准与 pilot 专用）；
- 不选 Bloom collision / .NET malware AES / 三段 flag 拼接的近重复题；
- web-exploit 层待 service 支持后补抽；不引入会话复用；
- **不设 Agent 行为硬门禁**（v2.1 追加）：每轮更新、最少假设数、最少实验
  次数等一律不作为解析器规则或 run 有效性条件；对应行为量以可观测指标报告。

## 10. v2.1 修订记录（2026-10-09，步骤 1–2 实施后契约审计）

v2 原文保留于 git（7e3fafa 设计冻结、7ab1317 步骤 2 实施）。本次审计区分三
类约束：实验有效性契约（保留）、基础设施正确性契约（保留必要部分）、Agent
行为约束（放松）。修改已冻结口径处逐项记录如下；未列出的 §1/§2/§4 假设与
抽样框架、§5 指标定义、预算与 evaluator 语义均不变。

### A1 台账状态机 v2（语义修订，schema `hypothesis-ledger-v2`）

- v1（7ab1317）：REFUTED/SUPPORTED 终态化，重开只能另立新假设。
- v2：判定态可随证据脱离（REFUTED→OPEN/SUPPORTED、SUPPORTED→OPEN，同 op 引
  用证据）；OPEN/DEFERRED 自由；attempt 终态仍是历史记录（重试 = 新 attempt）。
- 理由：终态化不在设计 §3 冻结范围内；它阻碍合理再判定，且迫使重开以新 ID
  记账会虚增 repetition 指标。核心规则（方法失败 ≠ REFUTED、判定需证据）不变。
- 实现：`state.py`/`document.py`（LABEL v2）、三个执行模板文案、测试。

### A2 禁词门禁改域

- v2：「渲染后 prompt 出现任一禁词即测试失败」。
- v2.1：只扫描 B1 静态指令模板（渲染前模板文本）；动态内容（任务输入、历史
  消息、工具输出、台账内容、session 结论）不扫。
- 理由：门禁对象是**研究者侧**的 B1 指令注入，不是 Agent 或任务的自发内容；
  held-out 题正当含 "collision" 等常用词时，扫动态内容会拒绝正当推理记录、
  令渲染失败。禁词检查的证明力边界（只证无指定词）写入 §3。

### A3 网格实施结果与 seeds 补钉

主测集 3 题（misc 层无合格题，抽样如实记缺口）；主网格 12 + 哨兵 4；seeds
钉 (43, 59)（补齐预注册，pilot seed 42 不重叠）。详见 §6。

### A4 Extractor 校准从固定门禁改为基于证据的校准

v2 要求"冻结正则必须复现 3/3"。v2.1：人工标注小样本（带出处，含正例/负例/
模糊）+ 漏检误检核对 + 允许 unknown/ambiguous；三元组降为定性参照；禁止凑
数式专用正则。理由：固定输出门禁会激励题目特异规则，损害 extractor 的跨题
通用性，进而污染主指标。

### A5 Pilot 任务与污染政策

- v2.1 初版：pilot 用 held-out 题 × seed 42 + 研究者侧调整记录政策。
- v2.1 核对后（2026-10-09）：改为**独立任务 Makeshift**（round4 主测集、
  已 onboard、不在 round5 网格、非哨兵）× seed 42——pilot 观察完全不接触
  待测样本与哨兵，污染政策退化为纯保险条款（若未来 pilot 任务变动，沿用
  「调整须记录、对应网格 run 不视为未接触」）。理由：机制 pilot 只回答
  「台账链路是否可用、Agent 能否自主使用」，不要求任务与测集同分布；
  独立任务严格优于带污染政策的接触式 pilot。

### A6 评价口径细化

见 §5 A6 块。要点：transcript+工具轨迹为主证据；false rejection 四类区分；
repetition 聚类两臂同规则；overhead 含注入成本；无解题不强行标 false
rejection；3 题结果定位为探索性证据。

### 步骤 1/2 审计结论（保留项与理由）

- **保留**：held-out 分层抽样与互斥（复算一致，--check 通过）；task_hash/信
  息单元冻结（仅用于标识实验条件，不阻碍工具操作；public_inputs 清单的重复
  钉是廉价的篡改证据，保留）；冻结 REFUTED 证据规则与"方法失败 ≠ REFUTED"
  （被测核心机制）；两臂共用 transcript 提取器口径；run 间容器隔离（每 run
  独立容器，台账路径同型不串）；台账更新不强制（无每轮更新要求，parser 不
  判断证据语义真伪）；更新失败不阻断探索（计数 + 回执）。
- **修改**：A1/A2/A3 如上；另修复 store 跨实例并发丢更新（per-path 共享锁，
  正确性缺陷）；FAILED 的 failure_reason 改为可选（INFEASIBLE 仍必须附理由，
  该声明是被测机制的载体）；REFUTED 假设允许补证据/登记 attempt/设实验字段。
- **延期到步骤 3–9**：台账观测（注入次数/大小、watch 统计）的 manifest 落盘
  （随步骤 5 campaign 构造实现）；extractor 本体与人工标注样本（步骤 4）。

## 11. 结案裁决（2026-10-11）

本轮到此结束。下面三节是冻结结论。§2 的假设原文、§4 的抽样、§5 的指标定义都不改。证据来自已归档的 16 格运行和随后的零 API 轨迹审计，结案本身没有新的模型调用。

### 实验效果

主网格 B0 与 B1 均为 6/6，尚无可观察的求解率提升。哨兵 B1 为 0/2，存在退化信号，但其中一条失败受到超时熔断影响：matrix-lab-2 seed 59 的 B1 在 pi-002 的 reason 连续四次超过 60 秒后打开 `circuit_open:generic`，项目仍保持 active，直到墙钟预算耗尽。

### Ledger 机制

台账能写入、能传播，但大部分条目在 session 收尾生成。至少观察到一次跨 Worker 信息可见（FlecksOfGold seed 59，写入后约 5 秒出现在另一名 Worker 的后续提示里），尚未证实这种传播改善了后续决策。

### 评价局限

三道主网格题过于容易，区分不了两臂的解题能力。语义假设提取器存在漏检，当前无法可靠计算重复率和错误否定率。因此 H-B1a、H-B1b、H-B1c 标为未能可靠判定，而不是成功或失败。H-B1g 依赖 H-B1a 与 H-B1c，同样未能可靠判定。

| 假设 | 裁决 |
|---|---|
| H-B1a | 未能可靠判定 |
| H-B1b | 未能可靠判定 |
| H-B1c | 未能可靠判定 |
| H-B1d | 主网格 6/6 对 6/6。字面上不劣于 B0，没有可观察的求解率提升 |
| H-B1e | 本次不另作成功或失败裁决 |
| H-B1f | 哨兵 B0 1/2、B1 0/2，存在退化信号；seed 59 的失败受到超时熔断影响 |
| H-B1g | 未能可靠判定 |
