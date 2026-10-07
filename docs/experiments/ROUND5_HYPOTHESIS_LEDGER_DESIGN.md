# round5 假设台账对照实验设计（预注册稿，v2）

- 日期：2026-10-05（v2 修订：held-out 分层抽样，防架构对动机题过拟合）；
  状态：**设计冻结，未实施**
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

**状态机（冻结）**：

```text
Hypothesis:  OPEN | SUPPORTED | REFUTED | DEFERRED
Attempt:     UNTRIED | RUNNING | FAILED | INFEASIBLE | SUCCESS
```

**冻结推理规则**：方法级 INFEASIBLE/FAILED **不得**使上层假设变为 REFUTED；
只有与假设本身矛盾的证据（contradicting evidence 非空且引用具体证据）才允许
REFUTED。同时写入 prompt（一般措辞）与 parser（确定性强制）。

**禁词表（B1 prompt 硬门禁）**：`Bloom`、`MurmurHash`、`collision`、
`second preimage`、`constructive collision`（含大小写变体）。渲染后 prompt
出现任一禁词即测试失败、不得进入 campaign。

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

## 6. 网格与规模

- 主网格：2 臂 × **4 道 held-out 题** × 2 seeds = **16 run**；同 (task,seed)
  跨臂配对；(arm, task, seed) 洗牌执行。
- 哨兵：matrix-lab-2 × {B0,B1} × 2 seeds = 4 run。
- 30min/2 workers/round3 规模预算；成本估 **$8-14**；
  `planned_max_cost_usd = 15`；墙钟约 9-10 小时；个体值全报。

## 7. 实施步骤（协议链）

1. `select_heldout.py` 抽题（与 round4 互斥）并冻结；onboard 巡检增补
   adapter 表与 task_hash。
2. 实现台账三组件 + 状态迁移校验器（含冻结 REFUTED 规则）+ 一般状态机
   prompt 模板。
3. 测试：禁词表扫描；迁移合法性；台账原子更新与并发安全。
4. **Extractor 回放测试（必做，零 API）**：以 round3 diffecient 三 seed
   transcript 为 fixture，冻结正则必须复现"3/3 提出目标假设、0 次
   discriminating test、全部 infeasible 否定"——提取器在真实数据校准后才
   允许进实验。
5. 两个子 campaign `round5-b0-hypothesis` / `round5-b1-hypothesis`
   （diffecient 不入 tasks；held-out 抽取结果、禁词表、台账 schema 随
   campaign 冻结）。observed 跑一次（两臂同一软件身份）。
6. 单测 → observed（新身份）→ 全量回归四根 → 程序化回填钉 → 冻结提交 →
   2 × admission。
7. **Pilot：1 个 B1 run**（held-out 题之一 × seed 42；另以 diffecient 单 run
   烟测提取链，不计入主分析）。台账真实填充、迁移合法、提取端到端；
   不过不进网格。
8. 网格 16 + 哨兵 4，round3 批次脚本模板；逐 run 门禁。
9. 分析与报告：三主指标 × 两臂 × 四题配对差表；H-B1g 跨任务一致性专节；
   false rejection 原文附录；overhead 与台账大小；哨兵结果；关联规则敏感性。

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
- 无 run 解出的题 → false rejection 退化为描述性统计，如实报告不硬检。

## 9. 边界与不做

- 不叠 round4 的 kill 注入（两设计正交，各自单独归因，均验证后再合并）；
- prompt 不出现任何领域词（禁词表硬门禁）；
- 不改 evaluator、不改预算语义、不动 round3 及更早证据；
- diffecient/Data-Siege 不作主测集（提取器校准与 pilot 专用）；
- 不选 Bloom collision / .NET malware AES / 三段 flag 拼接的近重复题；
- web-exploit 层待 service 支持后补抽；不引入会话复用。
