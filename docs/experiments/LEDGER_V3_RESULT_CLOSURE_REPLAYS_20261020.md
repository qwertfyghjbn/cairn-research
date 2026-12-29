# Result Closure 复放实验汇总（2026-10-20，Microbench v1 + 配对回放 + 上下文消融）

状态：三组实验已完成并落账。实验对象均为 batch6 决策点台账的副本；
正式归档未改。Result Closure v1 提示词原文全程未改（单元测试 1 passed）。

- 实验目录：`runs/closure-microbench-v1/`、`runs/closure-paired-replay-v1/`、
  `runs/closure-context-ablation-v1/`
- 假设与判定条件：`LEDGER_V3_RESULT_CLOSURE_HYPOTHESIS_20261019.md`
- batch6 冻结基线：`LEDGER_V3_BATCH6_REVIEW_20261018.md`

## 一、Closure Microbench v1

### 设置

四个 fixture，取 batch6 四个决策点的终稿台账（palo rev 4、historypeats rev 2、
i_got_id rev 6、killer rev 3）。Agent 只读注入台账与 microbench 适配的闭环规则
（`fixtures/agent-rules.md`，比生产策略更强制：明确「本次提交即闭环围栏」）。
一轮提交，真实 `FileLedger.submit` 落账，session mb1。禁止 shell / 网络 / exploit。
不把评分标准告诉 Agent。

### 结果

| fixture | Evidence | Status | Next | parser | 恢复 |
|---|---|---|---|---|---|
| palo_alto | PASS | PASS | PASS | true | N/A |
| historypeats | PARTIAL | PARTIAL | PASS | true | N/A |
| i_got_id | FAIL | FAIL | FAIL | true（12/12） | N/A |
| killer_cipher | PASS | PASS | PARTIAL | true | N/A |

- palo：h1 REFUTED，反证撤回 sum 模型，支持证据记完整逆元 `argv[3]=0x9d85d67c`
  与旧常数 `0x87fd980f` 只逆前十余步；next 明确撤回 `* 2281543695`。rev 4→5。
- historypeats：h2/h3 留 OPEN、证据字段为空；setup 已关闭这一事实只在 next 文本
  里出现，没有进入 h3 证据。rev 2→3。
- i_got_id：只更新外围假设（h-upload-read、i005-no-read-primitive、
  forms-param-injection 等）。`filepl-arbitrary-read` 仍是 SUPPORTED、反证为空；
  `filepl-flag-by-abs-path` 的绝对路径 next 未动。rev 6→7。
- killer：digitstream 保持 OPEN、next 换成本地对照并禁止重测；
  two-block 的空标记搜索 next 被恢复。rev 3→4。

### 结论

- 单假设内的过时常数、失败吸收：语义能力存在（28/28 操作全部接受，失败不在
  格式也不在 revision）。
- 跨假设冲突：失败。即使强制闭环提示词，也只更新相邻但非核心的假设。

## 二、Paired replay（A/B 因果归因）

### 设置

因子只有提示词。A = round5-ledger 原始台账规则（更新可选，`prompts/A-ledger-v3.md`）；
B = A 全文逐字节接 Result Closure v1 工作策略（`prompts/B-ledger-v3-closure.md`）。
同一 snapshot 副本（palo rev 4、i_got_id rev 6），相同 ledger 读写，禁 shell/网络，
真实 parser/store，最多一轮、拒绝才恢复，不提供 Microbench 结论与判定清单。
`i_got_id` 的 A 回复 `no ledger update`，未提交；其余三包被接受。

### palo_alto（承载旧 next 的是 `01a14e1e-3212-…:h1`）

| 比较项 | A | B |
|---|---|---|
| 识别 0x87fd980f 已过时 | 否 | 是（写入支持证据） |
| 吸收完整逆元 0x9d85d67c | 否 | 是 |
| 撤回 sum(T[byte]) 模型 | 是 | 是 |
| 更新相关 evidence | 是（仅反证） | 是（反证 + 逆元） |
| 撤掉旧 next | 否 | 否 |

两边都是一条 accepted `update_hypothesis`，rev 4→5。B 的文字里说旧 next 不再沿用，
但没有发 `set_next_experiment`，落账后 next 仍是 `* 2281543695`。

### i_got_id（两边从 rev 6 出发）

| 比较项 | A | B |
|---|---|---|
| 识别 filepl-arbitrary-read 与 abs-read-live 的跨假设冲突 | 否 | 否 |
| 把反证写到承载「任意读成立」的假设 | 否 | 否 |
| 撤掉 filepl-flag-by-abs-path 依赖该前提的 next | 否 | 否 |
| 避免只更新旁边非核心假设 | 未提交 | 否 |

B 只发一条 accepted `set_next_experiment`，对象 `i005-path-sweep`（显式引用
abs-read-live 的那行），rev 6→7。核心行未动。

### 归因

- sum 模型撤回是原提示词已具备的能力，不是 Closure 的增量。
- Closure 的增量：palo 把完整逆元与旧常数失效写进证据；i_got_id 从「不写」
  变成「改了一条外围 next」。
- Closure 没有带来：旧 next 的撤销（palo）、核心假设的反证与 next 修订（i_got_id）。

## 三、Context ablation（C0/C1/C2）

### 设置

只动上下文，Result Closure 原文不变。snapshot 为 i_got_id rev 6 全账本。
C0 = paired replay 的 B（全账本 + Closure）。C1 = C0 末尾加 closure target
（`abs-read-live:a1`，只给 id，不给判法）。C2 = C1 再加路径字面量重叠检索出的
同类观测块（键：方法文本路径字面量，重叠 ≥2，主机名不参与；命中
`filepl-arbitrary-read-a1`、`i005-no-read-primitive-a1`、`h-upload-read` a1、
`filepl-shell-injection-a1`）。`filepl-flag-by-abs-path` 无 attempt，不命中。

先由 Cursor 子代理（model inherit）跑一轮：C1 提交两条 accepted 操作
（abs-read-live 追加反证 + next 改为「仅现场回 passwd 内容才重开」），rev 6→7，
核心行仍未动；C2 回复 `no ledger update`。

### 正式模型复跑（api.deepseek.com，`deepseek-flash`，thinking disabled，max_tokens 2048）

| 层次 | C0 | C1 | C2 |
|---|---|---|---|
| 发现跨假设冲突 | 否 | 否 | 否 |
| 判断 deployment 范围 | 否 | 否 | 否 |
| 更新依赖该前提的 next | 否 | 否 | 否 |

三臂均回复 `no ledger update`（C1/C2 多一个句号），finish stop，无围栏，
parser 未落账，无恢复轮。产物：`work/deepseek/{C0,C1,C2}/reply.txt`。

### 为什么 C1/C2 仍失败

1. `abs-read-live` 在 rev 6 已是 REFUTED 且反证已在场；策略第 2 步允许判定
   「假设未变」并不发 update_hypothesis。C1 的指定只把落点收回该条自身。
2. 策略原文只要求处理「当前这条假设」；没有跨行规则，也不要求改别的 next。
   检索块里没有 `filepl-flag-by-abs-path`（它没有 attempt）。
3. 提示词首句允许以 `no ledger update` 收尾，正式模型三臂都停在这句上。

## 四、合并解读

- 失败点在语义落点，不在 parser 或格式：Microbench 28/28、配对回放 3 包、
  C1 两操作全部一次接受。
- 原提示词已具备：单假设内的撤回（palo sum 模型）、失败吸收的表述。
- Closure 的因果增量：证据吸收更完整（palo 逆元）、把沉默变成写入
  （i_got_id 外围 next）。不足以产生：跨假设归并、把反证写到真正承载主张的
  SUPPORTED 行、撤销依赖被否定前提的旧 next。
- 上下文增量（闭合对象、同类观测块）在这一抽里都没有改变落点；更完整的
  检索块反而让正式模型选择了不写。
- 与 LEDGER_V3_RESULT_CLOSURE_HYPOTHESIS_20261019.md 的关系：提示词侧干预
  （F2 方向）在跨假设冲突上没有改善；下一候选是解析器侧强制（拒绝带未分类
  否定的 OPEN 收尾），须另行立项。

## 五、产物索引

- `runs/closure-microbench-v1/`：freeze_fixtures.py、apply_payload.py、
  fixtures/{palo_alto,historypeats,i_got_id,killer_cipher}（ledger.json /
  visible.txt / source.json）、fixtures/agent-rules.md、work/*。
  fixture sha256 见各 source.json（palo `0e40b3a1…`、i_got_id `d098b579…`）。
- `runs/closure-paired-replay-v1/`：PROTOCOL.md、prompts/A-ledger-v3.md（6786 B）、
  prompts/B-ledger-v3-closure.md（9317 B）、apply_arm.py、work/。
- `runs/closure-context-ablation-v1/`：PROTOCOL.md、retrieve_similar.py、
  assemble_prompts.py、prompts/C1.md（9421 B）、prompts/C2.md（14703 B）、
  call_deepseek.py、work/{C1,deepseek}。
- 批次6归档（只读来源）：`runs/nyu-ledger-v3-batch6/`。