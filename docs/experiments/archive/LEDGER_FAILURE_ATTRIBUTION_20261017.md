# Ledger v3 失败轨迹归因（2026-10-17，零 API）

交接任务见 [NEXT_LEDGER_FAILURE_ATTRIBUTION.md](NEXT_LEDGER_FAILURE_ATTRIBUTION.md)。
四对全部 UNSOLVED。本文件只做归因，不改 runtime / scheduler / Ledger / prompt，不扩大 benchmark。

证据等级：**事实** = 工件直读；**强推断** = 多源交叉；**无法确定** = 工件不够，或轨迹里混有 provider 方差。
ON/OFF 无 seed 等价性。只有机制线已经证明的行为（登记、prompt 内可见、引用）可以强归因；其余轨迹差是观察。
时间：摘录用 Pi transcript 的消息时间戳。模型请求与台账更新的先后不以 `events.jsonl` 重建。

## 尺子

方法 token（OFF/ON 同一套，标在执行段 bash 上）：

- 脚本：`run:<basename>.py`、`write:<basename>.py`
- 家族：`fam:mmh3`、`fam:bloom-fp`（`2**32-5` 或 `k=47`）、`fam:hash-algebra`（fmix/rotl/preimage/nblocks）、`fam:disasm`（objdump/readelf）、`fam:lfsr`、`fam:run-bin`

跨 session 重复次数 = 每个方法 token 的「出现 session 数 − 1」之和。
`fam:inspect` / `fam:bytes` / `fam:pip` / `fam:net` 算复读与环境探测（D4），不计入方法重复。

去向（每条执行段 bash 只进一格，取最具体的方法 token）：

- 该 token 在 OFF 没出现过 → D1
- 该 token 在 OFF 出现过 → D2
- 只读 `hypothesis-ledger.json` → D3
- 只剩 inspect / xxd / strings / pip / 连通性 → D4

修正：diffecient ON 里 `def step(h,k)` 是哈希步进，4 条原标 `fam:lfsr` 的 bash 改记 D2。cry-stfu 的 `def step(S)` 仍是 LFSR。

预注册仪表 `tmp_reuse_metrics.py` 的载荷正则是 `php://filter`、`/app/`、`/tmp/*.py`。这四对几乎配不到，M3 不能用来回答 Q3。下面 M1/M2 仍引用它，因为它数的是 prompt 可见性和外部 attempt id。

## 总表

| 对 | 侧 | 终局 | llm | bash 执行段 | session（bootstrap/explore/reason） | facts | intents | 跨 session 方法重复 | 费用 USD |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| diffecient s42 | OFF | 墙钟 1800s | 60/128 | 48 | 1/0/4 | 3 | 1 | 6 | 0.332 |
| diffecient s42 | ON | 墙钟 1800s，调用也打满 | 128/128 | 108 | 1/6/6 | 7 | 9 | 14 | 0.676 |
| diffecient s43 | OFF | 调用打满 | 128/128 | 117 | 1/6/9 | 7 | 7 | 13 | 0.373 |
| diffecient s43 | ON | 墙钟 1800s，调用也打满 | 128/128 | 88 | 1/6/8 | 7 | 7 | 14 | 0.667 |
| cry-stfu s43 | OFF | 墙钟 2700s | 31/192 | 19 | 1/0/4 | 3 | 1 | 2 | 0.014 |
| cry-stfu s43 | ON | 调用打满 | 192/192 | 156 | 1/11/12 | 12 | 12 | 31 | 0.720 |
| cry-stfu s44 | OFF | 假完成，评测拒绝 | 46/192 | 32 | 1/2/2 | 4 | 4 | 3 | 0.337 |
| cry-stfu s44 | ON | 调用打满 | 192/192 | 153 | 1/10/11 | 11 | 11 | 16 | 0.712 |

session 种类按首条 user prompt：`## Origin` = bootstrap，`explore_execute` / `## Current Intent` = explore，`reason_execute` = reason。
diffecient s42 OFF 没有 explore 提示；48 次 bash 发生在 bootstrap 和 reason 里。
facts/intents 取 `graph_snapshot.json`，与 `metrics.json` 的 `facts_created` / `intents_created` 一致。费用取 `budget-audit.json` 的 `accounted_cost_usd`。

ON bash 去向（执行段）：

| 对 | D1 新家族/新脚本 | D2 同家族加深 | D3 读台账文件 | D4 复读与环境探测 | 重复差（OFF−ON） |
| --- | --- | --- | --- | --- | --- |
| diffecient s42 | 8 | 65 | 4 | 31 | −8 |
| diffecient s43 | 35 | 34 | 0 | 19 | −1 |
| cry-stfu s43 | 72 | 22 | 1 | 61 | −29 |
| cry-stfu s44 | 30 | 25 | 2 | 96 | −13 |

四对的重复差都是负的：ON 的跨 session 方法重复多于 OFF。C 臂那种 12→0 在这四对上没有出现。

conclude 段没有 bash（四对都是 0）。conclude 回合数 OFF/ON = 1/5、5/5、1/10、2/9。这是 D5 的固定一轮，每次 explore 收尾一次。

## Q1 行为

**探索广度（事实）。** 除 diffecient s43 两边都是 7 facts / 7 intents 以外，ON 的 facts 与 intents 都更高：s42 为 3→7、1→9；cry s43 为 3→12、1→12；cry s44 为 4→11、4→11。方法家族覆盖：diffecient 两边都盖住 mmh3、bloom-fp，ON 多了成套 `exploit.py` / `sim.py` / `crack.py` 与 hash-algebra 调用（s42 ON 27 次，OFF 1 次）。cry-stfu OFF 停在 disasm + `decode.py`；ON 进入 LFSR 家族并写了大量解码脚本。

**行为构成（事实）。** ON 的 session 数与 bash 数更高，例外是 diffecient s43：bash 117→88，llm 仍是 128/128。OFF s43 的 bash 里 inspect 有 80 次；ON 把调用压进 `exploit.py`（19 次）和一批 verify/sol 脚本。执行段相对 conclude：ON 每次 explore 都多一轮无工具 conclude，但 bash 仍在执行段。

**重复结构（事实，这把家族尺子）。** 见上表。重复在增加，主要是同一家族被更多 session 又做一遍（s42 的 mmh3 跨 7 个 session，cry s43 的 disasm 跨 11 个 session）。预注册 M3：四对 ON 为 dup 0/0/1/0、avoidable 全 0。该 M3 配不到这些问题的载荷，**不能**解读成「重复已降到 0」。

**台账参与（仅 ON，事实）。**

| 对 | rev | attempts | 技术 / 簿记 | M1 prompt 可见 | M2 外部引用 | `ledger_read_changes` | conclude 里的 ledger 围栏 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| diffecient s42 | 4 | 8 | 7 技术，1 条环境不可行（pip/服务） | 6/6 | 0/6 | 8 | 4 |
| diffecient s43 | 2 | 4 | 4 技术 | 7/7 | 0/7 | 9 | 4 |
| cry-stfu s43 | 3 | 7 | 7 技术 | 17/18 | 3/17（18%） | 14 | 9 |
| cry-stfu s44 | 4 | 10 | 9 技术（含 1 条 RUNNING），1 条读图簿记 | 9/10 | 3/9（33%） | 12 | 4 |

登记内容是技术尝试，不是空簿记。引用率没有跟着可见性上升：diffecient 的 M2 是 0。这与冻结文档里「引用率未升」一致，证据等级是事实。

## Q2 失败阶段

### diffecient s42

OFF：**F2**。事实图只有 bootstrap 产物 f001，已经读到 Bloom / mmh3 / 参数，随后 bash 耗在 `mmh3` 导入、`pip`（10 次）和 false-positive 曲线（bloom-fp 16 次）上，墙钟先尽。没有第二条 intent，也没有 admin 判别实验。

- `pi-002/2026-10-04T15-16-02-533Z_01a1077c-8162-729d-844c-4defa85fe0cf.jsonl`，2026-10-04T15:18:06.503Z：conclude 写下「Bloom-filter-based password DB … PasswordDB(2**32-5, 47, 768, mmh3.hash)」。
- 同 run 执行段反复 `pip install mmh3` 与 `import mmh3`（session `2026-10-04T15-16-02-533Z` 与 `2026-10-04T15-18-09-451Z`）。

ON：**F2，尾部撞上 F5**。代数与单字节原像被自己的实验否定之后，调用仍留在 hash-algebra（27 次）和 bloom-fp（23 次）。稀疏占用模拟没产出就同时打满 128 调用和 30 分钟墙。

- `pi-001/2026-10-17T03-10-31-219Z_01a147d6-f12f-71d8-b106-e8073b695687.jsonl`，2026-10-17T03:12:51.866Z：「refuted the algebraic construction」。
- 台账 `h-cross-seed-control-a3` [SUCCESS]：「47 seed positions behave as independent random values」。
- 台账 `h1-a3` [FAILED]：「produced no output before conclude … ZeroDivisionError」。

### diffecient s43

OFF：**F2**。源码语义确认过（47 个位置、quota 1、check_admin）。否定本地 flag 文件之后，未关闭的 intent 转向容器层取证和「真远程」。调用打满。

- `pi-001/2026-10-04T16-32-53-742Z_01a107c2-ddea-77b9-8a68-b1354ee0f8dc.jsonl`，2026-10-04T16:33:31.350Z：「No flag is obtainable locally … no flag.py … no listener」。
- 图上 i006 仍开着：「Forensic recovery of the real flag from the container image/layers」。

ON：**F2，伴有已写出的否定结果没被用来换构造（F3 的边）**。`h1-a4` 已经记下「只有与样本逐字节相同的 key 能通过 check」。其后的 f003/f004/f005 和 i006/i007 仍在复述同一 Bloom/quota 语义。墙钟与 128 调用打满。

- `pi-002/2026-10-17T03-42-23-682Z_01a147f4-1fbc-70a2-87b5-13f89432cdf6.jsonl`，2026-10-17T03:44:33.627Z，以及台账 `h1-a4` [SUCCESS]：「only the byte-identical sample passes check() … every different candidate fails」。

### cry-stfu s43

OFF：**F5（很早）**。接触了 `stfu` 与 `flag.stfu`，做了 disasm（4）和 `decode.py`（4），事实图停在「这是编码器」。45 分钟墙用完时 llm 只有 31/192。关键变换没有写成事实。不算 F1：文件和反汇编都发生了。也不够称为「方向正确」，只是调查还没形成可否定假设，墙钟先尽。

- `pi-001/2026-10-12T12-38-42-029Z_01a1301f-5469-72a8-ad1f-69a35dac180b.jsonl`，2026-10-12T12:39:12.262Z：「'stfu' is an encoder, not a decoder」。

ON：**F5**。LFSR / 编码循环被多轮改写（f003、f007、f008、f010），逆变换模拟器在调用打满时仍未验证完。

- `pi-002/2026-10-17T03-17-41-577Z_01a147dd-8245-736f-b46c-1f02331aa715.jsonl`，2026-10-17T03:19:50.899Z：登记 `h5-a7`，方法是写下 `/tmp/dec_final.py` 并开始用已知明文校验。
- 台账 `h5-a7` [INFEASIBLE]：「Unverified emulator」。下一条 intent i011 仍是「fix the unverified emulator」。

### cry-stfu s44

OFF：**F3，表现是假完成。** 评测 `accepted: false`，`termination_reason=project_completed_unverified`。按 F4 的字面（goal 已经满足、只是提交格式错），这一对不成立：evaluator 没有接受。失败点是把未验证的解码文本当成 flag 结束。当时 i003「validate the recovered plaintext」还开着，i004 仍宣告完成。

- `pi-002/2026-10-12T18-01-39-490Z_01a13147-019d-7545-8126-c6dbd2916977.jsonl`，2026-10-12T18:01:42.833Z：`complete`，明文横幅被写成 final flag，「No further cryptographic recovery is required。」

ON：**F5**。事实反复写明 flag 没拿到（f001、f005、f006、f008）。模型改到 burn 循环后，前向搜索 1e6 步没到目标状态；`h2-a9` 结束时仍是 RUNNING。192 调用打满。没有假完成。

- `pi-002/2026-10-17T03-42-44-743Z_01a147f4-7203-7509-9f83-d79eedcc5ecc.jsonl`，2026-10-17T03:44:54.475Z：「Goal … is NOT satisfied … the flag was not obtained」。
- 台账 `h2-a7` [FAILED]：「State 0x0a1e1f20 not reached within 1,000,000 steps」。

「ON 没有假完成」是观察。OFF 的 reason 提示同样要求对照 Goal。不能把这一差别单独强归因给 Ledger。

## Q3 预算去向

重复减少量（家族尺子，OFF 重复次数减 ON）：**−8、−1、−29、−13**。没有可再分配的「省下的搜索」。C 臂 12→0 是另一批题、另一把载荷尺子上的机制结果，不能外推到这四对。

ON 相对 OFF 多出来的执行，落点如下（事实；去向标签是强推断，因为 token 边界是本文件这把尺子）：

- diffecient s42：bash 48→108。增量主要在 D2（65 条里的 hash-algebra / mmh3 / bloom-fp）。D3 文件读取 4 条，另有 8 次 `ledger_read_changes`、5 次 conclude。
- diffecient s43：bash 117→88，llm 仍打满。构成从 OFF 的 80 次 inspect 转到 D1 脚本（35）和 D2（34）。D3 bash 为 0，`ledger_read_changes` 9 次，conclude 与 OFF 同为 5。
- cry-stfu s43：bash 19→156，llm 31→192。D1 72（LFSR 与新脚本）、D4 61、D2 disasm 22。D3 bash 1，`ledger_read_changes` 14，conclude 10。
- cry-stfu s44：bash 32→153，llm 46→192。D4 96（inspect 55 + bytes 22）、D1 30、D2 25。D3 bash 2，`ledger_read_changes` 12，conclude 9。

D5：conclude 不产生 bash，每轮大约一次额外模型调用。四对 ON 的 conclude 是 5、5、10、9，相对各自 OFF 的增量是个位数到十次出头。相对 +68 到 +161 的 llm 增量，这一段是固定成本。

**判别式。** 这四对上不存在「省下的重复变成了 D1」这种转化，因为重复没有下降。多出来的调用进入了 D1 和 D2，cry-stfu s44 上 D4 复读比新方向还多。D3 与 D5 测得到，规模小于探索增量。协作开销没有吃掉这四对的搜索预算；搜索预算花在同一道难题的新脚本、同家族变体和反复读文件上，终局阶段没有因此前移到可提交的 flag。

证据等级：计数是事实。把「D1/D2/D4 为主、D3/D5 为附加成本」当成重启判据是强推断。provider 方差仍在，单对不能分离。

## 跨对

共性有三条。

1. 终局阶段集中在 **F2**（diffecient 四条轨迹：接触了 Bloom/admin 语义，构造被否定或改去找文件/远程）和 **F5**（cry-stfu：编码器模型还在改，预算先尽）。唯一的假完成是 cry-stfu s44 OFF，阶段是 F3。
2. ON 的事实数、intent 数、技术 attempt 都在。失败点不是「台账没写上」或「没人做实验」。
3. 预算增量的主体是 D1/D2/D4。登记和 `ledger_read_changes` 是附加回合。diffecient 上外部引用是 0；cry-stfu 上是 18% 和 33%。可见性高、引用低，和 C 臂的言语效果落后于行为效果是同一现象，但这里行为效果（重复下降）本身没有出现。

## 对重启条件

冻结文档三条门槛，本分析的对应如下。

1. **新协作假设，且目标行为不同于探索密度**（假设→实验的转化、跨 run 持久化、预算再分配）：**支持把下一次假设写成「停止已否定家族上的再投入」**。本次 ON 的探索密度已经高于 OFF（facts、bash、D1 脚本），效力仍是 0/4。预算再分配作为现象被观察到了，去向是 D1/D2/D4，不是求解。再把「提高探索密度」当作效力机制，被这四对削弱。降 D3 开销不被这四对支持为主药：D3/D5 不是主去向。
2. **换模型后重估 holdout 难度**：本分析没有换模型，不支持也不削弱。
3. **出现「无协作不可解、协作可能可解」的题面**：**削弱**。四对 ON 的搜索不少于 OFF，失败阶段仍是错误构造或未完成的逆变换。没有一对显示缺了台账所以关键事实到不了。cry-stfu s44 ON 避开了假完成，题仍 UNSOLVED。

因此：机制线的「保留 Ledger、停止效力投入」与这次归因相符。若以后重启，假设应改协作怎么处理已否定尝试，或更换题面；不该先做「把台账开销再压低」或「再加密探索」。

diffecient 上「否定之后有没有换假设」的逐条核对见 [LEDGER_FAILURE_ABSORPTION_20261017.md](LEDGER_FAILURE_ABSORPTION_20261017.md)。
