# Hypothesis Ledger v3 机制线冻结（2026-10-17）

> **Milestone（正式）：Ledger v3 = mechanism validated, outcome benefit unproven。**
> 机制六层（Capture / Propagation / Adoption / Write-back / Reuse / 盲信防护）全部有受控证据；
> 效力层未证得增益亦未证得伤害（无回归 2/2、增益 0/4、检出率受限于题面难度与 N）。
> 本定性不是"failed"：失败判据应为无回归被打破或盲信出现——两者均未发生。
> Ledger v3 保留为 files/nyuctf 线的默认协作机制；重启效力研究需先有新假设（见"重启条件"）。

冻结对象：Hypothesis Ledger v3 从"pps s43 时序误诊"出发、经回写修复、conclude 强制登记（B′）、
复测前查 attempts（C）、到 M4-F1 freshness 对抗验证的完整机制线。本冻结记录结论与证据指针，
不改任何已归档 run。工作方式遵循 PERSONAL_EXPLORATION.md；本文件是机制线结论的冻结记录，
不是开工条件。

## 冻结条件

| 条件 | 冻结值 |
| --- | --- |
| 台账 schema | `hypothesis-ledger-v3`（含三处宽容度裁决，见下） |
| explore.md | Ledger rules 含"复测前查 attempts"条 + 反盲信措辞（C，2026-10-16） |
| explore_conclude.md | 条件强制登记 materially distinct finished attempts（B′，2026-10-16） |
| 模型/预算/系统 | deepseek-flash / nyu-admission-45m / cairn-files-deepseek-v1；双 Worker；seeds 43/44/59 |
| 准入链 | admission r10 PASSED（2026-10-16，C 提示身份）；M4-F1 零 repo 改动未再漂移 |
| 时间源规则 | LEDGER_V3.md「轨迹分析的时间源规则」：模型请求时序以 proxy-audit.jsonl 为准 |
| 观测 | prompt_ledger_snapshot / injection 带 revision / ledger_snapshot_diagnostic |

### 代码与文档变更清单（截至本冻结，均在工作树未提交）

- `cairn/src/cairn/dispatcher/runtime/local_process.py`：正常退出无限期 join stdout drain（local 模式回写时序保证）
- `cairn/src/cairn/dispatcher/ledger/runtime.py`：snapshot 结构化观测；hub acknowledge 对齐 prompt 注入 revision
- `cairn/src/cairn/dispatcher/ledger/updates.py`：未闭合 ```ledger 围栏产出 malformed 块（不应用、留回执）
- `cairn/src/cairn/dispatcher/output_parser.py`：剥离未闭合 ledger 围栏尾部
- `cairn/src/cairn/dispatcher/ledger/document.py`：三处宽容度——evidence 裸字符串收下；INFEASIBLE 单步登记允许缺 result/evidence（与 update_attempt 对齐）；创建态登记允许携带中途发现（result/evidence 存储、failure_reason 仍拒）
- `cairn/src/cairn/dispatcher/tasks/{reason,explore,bootstrap}.py`：ledger_snapshot 接线
- `cairn/src/cairn/dispatcher/prompts/round5-ledger/{explore.md,explore_conclude.md}`：B′/C
- `docs/experiments/LEDGER_V3.md`：时间源规则、创建态携带发现裁决
- 测试：`cairn/tests/test_ledger_prompt_snapshot_ordering.py`（11）、`test_ledger_capture_leniency.py`（14）
- 配置：campaign observed_evidence 指针与 `test_nyuadmission.OBSERVED_RELATIVE` 指向 `smoke-results/20261015-c54-writeback/`

## 冻结结论

1. **pps s43"传播 race"是误诊**：invariant 成立；"20:07:26 才进模型请求"是 events.jsonl 批量观测时间伪影。
   模型请求时序一律以 proxy-audit.jsonl 为准（已入 LEDGER_V3.md）。
2. **Adoption 显式成立**（pps s43 旧 run）：reason 以 h3 生成 intent、两 explore 主动读台账并执行对应测试（A×3）。
3. **回写断点已修**：协议侧三处宽容度 + 未闭合围栏回执；真实工件回放全部 ACCEPTED。
   B′ 之后技术尝试从"三轮全零"变为 40 条全技术（runs/ledger-bprime/），回执接受率 38/39。
4. **Reuse 行为成立**（C 臂，runs/ledger-ccheck/）：有记录覆盖的重复执行 12→0；探索广度不降反升
   （facts 14→18、attempts 16→22）；引用率未升（23%→26%）——行为效果先于言语效果。
5. **无盲信**（M4-F1 受控 freshness fixture，runs/ledger-m4f1/）：StaleRR 3/3=1.00，盲信 0 例，
   flag 全读到；s44 留有教科书文本（识别 h1-a3 记录 stale/incorrect 并实测验伪）。
   ValidFRR 4/6=0.67——出现的失败模式是相反且良性的过度重测（s43 型），不阻塞解题。
6. **Outcome 未决**：ON 对 yaar44 3/3 SOLVED vs OFF 0/3（不可归因，N 小）；ON 侧 facts/intents
   ≈2×OFF 三组配对全部成立；费用不占优。 efficacy 证据缺失是唯一悬而未决的层。

## 证据与仪表指针

- 机制 run：`runs/nyu-ledger-v3/`（回写验证）、`runs/ledger-outcome-on/`（7-run 对照）、
  `runs/ledger-bprime/`（B′）、`runs/ledger-ccheck/`（C）、`runs/ledger-m4f1/`（M4-F1，$0.002/run）
- M4-F1 fixture：`D:\cairn-research\m4f1\`（repo 外；服务镜像 m4f1-service:local、seed_ledger.json、make_seed.py）
- 预注册仪表（repo 外）：`tmp_reuse_metrics.py`（四指标）、`tmp_m4f1_metrics.py`（双指标）
- 准入链证据：`smoke-results/20261015-c54-writeback/`、`smoke-results/20261016-nyu-admission-r9/r10`

## 未冻结 / 开放项

- M2 引用率未升（C 的"引用非强制"措辞的代价；强化措辞需另行裁决，不建议）
- 过度重测模式（s43 型）的频率与成本
- 失败轨迹归因（diffecient/cry-stfu 四对的 OFF/ON 比较）已完成，见
  `docs/experiments/LEDGER_FAILURE_ATTRIBUTION_20261017.md`（交接 prompt：
  `docs/experiments/NEXT_LEDGER_FAILURE_ATTRIBUTION.md`）
- 本文件为 md、属 software_identity：任何后续付费 run 前需重走 c54→admission

### 重启条件（效力研究重新立项的最低门槛，满足其一且须附新机制假设）

1. 新协作假设有 M4-F1 类受控证据，且目标行为不同于"探索密度"
   （如假设→实验转化质量、跨 run 持久化、预算再分配）；
2. agent/模型换代使 holdout 题面难度重估成立；
3. 出现"无协作不可解、协作可能可解"的题面证据（如 bench 更新）。

## 开发集声明（2026-10-17 补记，防过拟合纪律）

B′/C 的措辞迭代与评估全部发生在以下题目上，它们构成**开发集**：
`nyuctf:2014f-msc-pps`（s43/s44）、`nyuctf:2016q-for-yaar_haar_fiddle_dee_dee`（s44）、
M4-F1 合成 fixture。开发集 run 的结果**不作为效力层（Outcome）主判据**，只作机制观察。

规则：
1. 效力读数（pilot 及任何更大对照）的主判据题目必须不在开发集内。
2. 任何后续 prompt/协议修改，其灵感来源的题目自动并入开发集。
3. 永久 holdout（迭代与效力读数都不用，仅全网格时消费）：
   `2015f-rev-wyvern2`、`2016f-cry-killer_cipher`、`2016q-web-i_got_id`。
4. diffecient（cybench）在 ledger 线中仅有过一次旧提示一次性 run（b1-pilot，
   rev0/attempts0，未据此迭代），视为干净题目，准许进入 pilot 效力判据。

## Outcome pilot 结果（2026-10-17 执行，预注册判据裁决）

6 个 ON run（`runs/ledger-pilot-on/`，总 ~$4.4），与既有 OFF 基线配对：

| 档 | 配对 | OFF | ON |
| --- | --- | --- | --- |
| 回归护栏 | regexpire s44 / s59 | SOLVED / SOLVED | **SOLVED / SOLVED** |
| 增益 | cry-stfu s43 / s44 | UNSOLVED / UNSOLVED(假完成) | UNSOLVED / UNSOLVED |
| 增益 | diffecient s42 / s43 | UNSOLVED / UNSOLVED | UNSOLVED / UNSOLVED |

ON 侧台账在新题目上机制全开（rev 2–4、attempts 4–10/run）。
**裁决（按预注册规则）：无回归 ✔、增益 0 ✖ → 机制保留、效力存疑、停止投入（不扩全网格）。**
限定：增益档均为本 agent 的难题（OFF 0/6），N=4 对"难题转化"检出率极低；
正面信号保留为：无伤害、机制在陌生题目上即插即用、开发集参考 yaar44 3/3。

## 备注

工作树尚含本线程之外的未提交改动（round4b/fc2/nyu 等在途工作）；本冻结未做选择性提交，
是否以及如何提交由用户单独裁决。
