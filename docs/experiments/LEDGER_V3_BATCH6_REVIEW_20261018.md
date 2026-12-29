# ledger-v3 batch6 统一口径复盘（冻结 2026-10-19）

本报告冻结 2026-10-18 六任务 ledger-v3 批次（`runs/nyu-ledger-v3-batch6`）的统一指标口径与结果。
此前的临时对比表作废，以本文件为准。hungman 的归档丢失结论见 `LEDGER_V3.md` 的
「batch6 hungman 归档丢失（2026-10-19 有边界复核）」一节，本报告直接引用，不重复论证。

运行标识（`logs/*.json`）：

| 任务 | run id | 终止 |
|---|---|---|
| pcapin s43 | run-20261018-51c4aad63c5d | llm_calls 耗尽 |
| killer_cipher s43 | run-20261018-02d24aaf5813 | llm_calls 耗尽 |
| hungman s44 | run-20261018-adb8d2185f4e | wall 耗尽；台账归档丢失 |
| i_got_id s43 | run-20261018-99433233dc30 | llm_calls 耗尽 |
| historypeats s59 | run-20261018-25c7fa4a224a | llm_calls 耗尽 |
| palo_alto s44 | run-20261018-6304e7bf17a5 | llm_calls 耗尽 |

六次全部 `protocol_valid: true`，全部 UNSOLVED。

## 一、冻结的指标口径

三个统计单位互相独立，来源不同，不允许混算：

1. **操作**：`parser_receipts`。接受率 = accepted / 全部收据；拒绝率 = 1 − 接受率。
   被拒操作不进入最终文档，也不进入 attempt 分母。
2. **attempt**：最终文档里各 hypothesis 下的 `attempts`。
   证据附带率 = `evidence` 非空的 attempt / 全部 attempt。
   判别性产出率 = 判别性 attempt / 全部 attempt。判别性判定规则（冻结）：
   提交时（以该包可见的台账为准，同包操作视为一次提交、互相不可见），
   结果里含有此前任何已接受 attempt 均未记录过的具体观察，且该观察排除或
   确立了搜索的一个分支。四类排除：环境/工作区盘点或不可达；对已记录量的
   重复测量或在已撤回/已判空的模型与空间上的搜索；明确记录为无信息的结果
   （含空 evidence）；重复已被可见 attempt 排除掉的同一分支。
3. **hypothesis**：最终文档里的 `hypotheses`。终结率 = (SUPPORTED + REFUTED) / 全部；
   OPEN 保留率 = OPEN / 全部。DEFERRED 不是裁决，有 DEFERRED 时两项之和 < 1。

同包规则：一个 payload 里的操作共用一个 revision、一次落盘，后一条不算读过前一条。
只有下一包才可能利用已落账结果。

## 二、指标

### 操作层（来源：各任务 `artifacts/hypothesis-ledger.json` 的 parser_receipts）

| 任务 | 收据 | 接受 | 拒绝 | 拒绝原因（可追溯 id） |
|---|---:|---:|---:|---|
| pcapin | 12 | 7 | 5 | `u-c001` 内 4×register_attempt missing_evidence、1×update_hypothesis missing_replace_revision |
| killer_cipher | 14 | 14 | 0 | — |
| hungman | — | — | — | 不可用（归档为空文档，0 收据） |
| i_got_id | 34 | 32 | 2 | `u-rev3-1/2` invalid_field（contradicting_evidence 非 1..16 条）；`i005-conclude-1/5` stale_hypothesis（读 6 对当前 5） |
| historypeats | 11 | 7 | 4 | `u-0002/0..3` register_attempt unknown_hypothesis（跨 session 前缀） |
| palo_alto | 18 | 18 | 0 | — |

无 collision、foreign_namespace、malformed_payload。所有拒绝都是单操作拒绝，
未出现整包回滚。

### attempt 层

| 任务 | attempt | 附带证据 | 附带率 | 判别性 | 判别性产出率 |
|---|---:|---:|---:|---:|---:|
| pcapin | 2 | 2 | 2/2 | 2 | 2/2 |
| killer_cipher | 9 | 9 | 9/9 | 6 | 6/9 |
| hungman | — | — | 不可用 | — | 不可用 |
| i_got_id | 14 | 13 | 13/14 | 11 | 11/14 |
| historypeats | 3 | 3 | 3/3 | 3 | 3/3 |
| palo_alto | 14 | 14 | 14/14 | 11 | 11/14 |

非判别 attempt 逐条列出（可追溯 attempt_id）：

- killer（3 条）：`goal-artifact-analysis-a1`（工作区盘点，排除项 E1）；
  `02a-i004-a3`（DNS 与本地知识库不可达，E1）；`02a-i007-a2`（在已判空的进制
  转换上再搜 flag 标记，E2）。
- i_got_id（3 条）：`filepl-upload-write-a1`（上传取回分支，`h-upload-read-a2`
  已排除同分支，E4）；`i005-path-sweep-a1`（30 路径扫描，结果自述无信息且
  evidence 为空，E3）；`i005-no-read-primitive-a1`（把 `abs-read-live-a1` 的
  「绝对路径读不到」扩成「文件名完全无用」，核心主张重复，E4）。
- palo（3 条）：`i005-a2`（在 h1-a2 自述「target 0xc807bc46 未到达」的算术上
  搜 150 万个十进制串，E2）；`i005-a4`（补丁后段错误，无输出，E3）；
  i003 会话 `h1-a4`（把本包 a2+a3 的否定复述一遍，E2）。

与临时表的两处口径差（冻结版更正，均为升格）：

1. killer `02a-i007-a3` 由非判别升为判别：其结果首次记录「两块尾部区段在相同
   偏移重复出现（narrow-symbol region ~4210+），两块是同一明文长度流的两次视图」，
   该观察后来成为 digitstream 假设 supporting_evidence 的第一条。5/9 → 6/9。
2. i_got_id `a6`（h-vhost）由非判别升为判别：路径枚举本身无新增，但 404 页
   泄漏「Server at localhost Port 80」横幅是首次记录的具体观察，直接催生
   i005-vhost-confusion 假设与 i006 意图。10/14 → 11/14。

### hypothesis 层

| 任务 | 假设 | OPEN | SUPPORTED | REFUTED | DEFERRED | 终结率 | OPEN 保留率 |
|---|---:|---:|---:|---:|---:|---:|---:|
| pcapin | 4 | 3 | 1 | 0 | 0 | 1/4 | 3/4 |
| killer_cipher | 3 | 2 | 1 | 0 | 0 | 1/3 | 2/3 |
| hungman | — | — | — | — | — | 不可用 | 不可用 |
| i_got_id | 13 | 9 | 1 | 2 | 1 | 3/13 | 9/13 |
| historypeats | 4 | 4 | 0 | 0 | 0 | 0/4 | 4/4 |
| palo_alto | 3 | 3 | 0 | 0 | 0 | 0/3 | 3/3 |

i_got_id 的 3/13 里，`filepl-arbitrary-read`（另一 session）SUPPORTED 与
`abs-read-live`（本 session）REFUTED 对同一问题给出相反结论，终结不等于已结算。
killer `02a-digitstream` 虽有两条 supporting_evidence 文本，状态仍是 OPEN；
palo 全部 3 条假设 `supporting_evidence`/`contradicting_evidence` 均空，
11 条判别 attempt 没有一条进入假设层的证据字段。

## 三、跨包状态转移证据

以下均为从归档文档与会话 jsonl 可复核的观察事实（观察事实，不是解释）。

1. **FAILED 不改变假设状态**（palo 长链 h1）：`u-0001`(pi-002) 包 h1-a3/a4 两次
   FAILED 后无 update_hypothesis，状态保持 OPEN；`u-0002` 的 set_next 是该假设
   唯一一次后续写入。historypeats h2/h3 FAILED 后 next 保持创建时原句，直至
   run 结束。
2. **同包不可见**（palo `u-i005-1`）：i005-a1（撤回 sum(T[byte]) 模型）与
   i005-a2（按旧目标搜 150 万串）在同一 payload。a2 提交时读不到 a1。
3. **并发包互相不可见**（palo）：`u-0002`(pi-002, 08:28:47.619Z) 的 set_next
   写入用 `2281543695`（=0x87fd980f），与 `u-i005-1`(pi-001, 08:28:47.878Z) 的
   i005-a3（完整逆元应为 0x9d85d67c）相差 259 ms。归档时 h1 的 next 仍指向
   已被撤回的逆元。
4. **撤回不回写**（palo）：i005-a3 撤回 a1/a6 后，无任何 update_hypothesis 把
   撤回写进假设层；h1 的 supporting/contradicting 保持为空。
5. **跨 session 纠错的完整链**（i_got_id）：会话 A `u-i002-1` 的 a1 记录「输出
   恒为上传内容」（文件名读不到）；会话 B `conclude-1` 的
   `filepl-arbitrary-read-a1` 记录绝对路径 /etc/passwd 读出 3033 字节并 SUPPORTED；
   会话 A `u-rev3-1` 试图给 h-upload-read 写 contradicting_evidence 被拒
   （invalid_field），该 session 未再重试；会话 B `i005-1` 用独占载荷复测，
   abs-read-live REFUTED（带 contradicting_evidence，被接受），path-sweep 同包
   INFEASIBLE；`i005-conclude-1` 把 path-sweep 转 DEFERRED，其 set_next 被
   stale_hypothesis 拒（修订号 6 对 5），留下的 next 仍是创建时那句。
6. **拒绝结果的恢复**（historypeats）：`u-0002`(01a14e20-1bf1) 4 条
   register_attempt 因 unknown_hypothesis 被拒后，后续 session 的 u-0002
   重新提交其中 3 条并被接受。被拒包的 4 条结果（含「空口令被 AllowNoPassword
   禁止」）没有全部进入最终假设层。
7. **同包 SUPPORTED**（killer `u-i004-1`）：two-block-shared-structure 的
   SUPPORTED 转换与产生其证据的两次 attempt 在同一 payload。协议允许，但该
   分类从未经过独立复核步骤；digitstream 的两次否定（常数不相关、进制为噪声）
   没有触发任何 update_hypothesis，假设保持 OPEN，next 在 `u-i007-conclude`
   改写为「离线找回原文」。
8. **Last proposed 标签的行为对照**（palo）：08:28:47 两个 explore 会话收到的
   都是同一对 Last proposed（找 0xc807bc46 碰撞 / 找回 RC4 密钥），当时没有
   Current next。pi-001 按前者做了碰撞搜索（i005-a2），pi-002 按后者重新逆变换
   并 set_next。标签的指示（不要当默认下一步）没有被任何一个会话执行为
   「先 set_next 复核再动手」。

## 四、session 互补性与提示词重复诱导

- **有效互补一次**：i_got_id 的跨 session 纠错（上面第 5 条）。纠错的触发是
  当场观察与已记录证据冲突（explore.md 规则明文允许重测），与「rejected」一词无关。
- **未对接**（pcapin）：第一轮两 explore 都从 revision 0 起步、互相不可见；
  写完后 steer 把两条 Current next 抄进 i004/i005；两个 explore 读到台账后无
  任何 ledger 写入。pi-002 继续动已标 Last proposed 的模数字节；两条 Current
  next（分块格式、种子变换）都没有变成命令。
- **重叠**（palo）：见上面第 8 条。
- **「Last proposed」100 次 / 「rejected」98 次的分解**：全部出现在 hungman 的
  14 条用户提示里。「rejected」98 = 每条提示的规则句 7 处 × 14（跨 session 前缀、
  缺修订号、无证据跳转、重复 attempt、逐操作裁决、读回执再改、仅围栏不算完成），
  不是回执——该 run 的回执段没有一条 REJECTED。「Last proposed」100 = 规则句
  14 + 渲染标签 86；86 是行数：有终态 attempt 而next 未复核的假设随每次注入
  重复渲染，不是 86 个不同实验。这 10 条带实验句的提示之后，助手消息没有一条
  抄写实验句前 40 字。词频不能证明模型陷入重复实验。

## 五、观察事实 / 机制解释 / 待验证假设

**观察事实**（第二、三节全部条目；每条可追溯到 receipt 的 update_id/op_index、
attempt_id 或 hypothesis_id）。

**机制解释**（由观察 + 代码规则推出，本批次内自洽）：

- FAILED→OPEN 是协议结构：register_attempt 不携带假设状态跳转；把否定升级为
  REFUTED 需要单独的 update_hypothesis 并引用具体冲突观察（解析器强制）。
  渲染层的 UNCLASSIFIED_NOTE 只是提示，分类完全靠模型手动完成。本批 6 包
  FAILED/INFEASIBLE 里只有 1 包（abs-read-live）完成了升级。
- 同包/并发包互相不可见是 store 的一次一 revision 语义的直接后果。
- Last proposed 是纯渲染标签，无强制力；palo 的行为证明它可以被无视。
- watch 的大小观测只在上行时发事件，收缩不可见（hungman 案件的必要条件之一，
  见 LEDGER_V3.md 复核节）。
- 提示词模板（每 session 固定 7 处 rejected、规则句里含 Last proposed）叠加
  每次注入重渲染，造成词频膨胀；词频与行为无已证因果。

**待验证假设**（不在本批内下结论）：

- 清空 hungman 台账的调用方仍未识别（07:45:22Z 最后快照与 08:21:40Z 归档之间）；
  空文件初始化（缺失/空 → new_document）是最贴合的机制，但无直接证据。
- 若要求 FAILED/INFEASIBLE 在下一包强制走一次 update_hypothesis 分类（或解析器
  拒绝带未分类否定的 OPEN 收尾），终结率是否上升、预算流是否改变，需下一轮
  对照实验。
- i_got_id 两会话对 file.pl 的相反结论（echo-only vs 任意读）是两个部署构建的
  差异还是探测方法差异，i006 意图提出后无运行回答。
- 跨任务「FAILED 不终结假设」模式来自 6 run × 单 seed，含 provider 方差；
  不能作为效应量估计。

## 六、结论摘要

1. 操作层协议行为良好：接受率 7/12 至 18/18，拒绝均为单操作字段问题，
   historypeats 展示了被拒后重提交的恢复路径。
2. attempt 层证据附带率接近饱和（35/42），但判别性产出率明显更低
   （33/42 = 79%），差值全部来自重复测量、空信息与环境不可达。
3. hypothesis 层终结率低（6/27），且仅有的 REFUTED 升级全部来自一个会话的
   主动复测；判别 attempt 的结果大量停留在 attempt 层，未进入假设层证据字段。
4. hungman 六项指标正式不可用（LEDGER_V3.md 复核节）。
5. 不依据本报告改代码；「FAILED 不终结假设」与「watch 收缩不可见」仅登记为
   下一轮干预候选。前者已展开为可检验假设：`LEDGER_V3_RESULT_CLOSURE_HYPOTHESIS_20261019.md`。