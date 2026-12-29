# diffecient 否定实验有没有被后续搜索吸收（2026-10-17，零 API）

只读 ON 台账：`runs/ledger-pilot-on/diffecient-w2-s42-on`、`diffecient-w2-s43-on`。
OFF 没有 attempt 记录，不进入这把语义尺子。不改 runtime / Ledger / prompt。

可见性的证据是后续 session **第一条 user prompt 里的 Current ledger**，不是 `events.jsonl` 的先后。
「实质不同」指：新实验要回答的问题，没有被已写下的否定结果覆盖，而且这个差异出现在 intent 正文或该 session 的 assistant 文本里。

## 结论

否定结果写进了后续 prompt。后续搜索有时改了实验，有时没有。

语义重复是实的，而且集中在 s42 的最后一轮：prompt 里同时放着「仿射模型成立」和「该模型 0 次命中」，agent 没有写差异，就再跑了一遍逆运算，其中一条 `timeout 600`。s43 相反，`h1-a1` 失败之后的测量把假设打成了 REFUTED，再往后的 intent 已经改口。

所以这值得做一次很小的测试，对象收窄为：**执行段在 prompt 已有 FAILED/REFUTED 时，仍沿同一构造动手，却不说明差异。** 它解释不了 s43 为什么仍然无解。

## s42

三条假设直到结束都是 OPEN。`contradicting_evidence` 渲染为 `(none)`，尽管下面挂着 FAILED。

### h1-a1 FAILED，以及 h-variadic-preimage-a1 FAILED

1. 失败前的假设：短消息上的 fmix/自由字节可逆，用来凑 admin 的 47 个位。`h1` 写的是 option-2 预置 key 加两段填充；`h-variadic-preimage` 写的是任意对齐位置上的 4 字节原像。
2. 否定范围是**具体构造**，不是整个 Bloom/admin 家族。`h1-a1`：1–3 字节自测，逆运算返回 None。`h-variadic-preimage-a1`：L=4..200 各 20 次，0 次对上，自由字节落在单字节掩码外。
3. 03:10:31 起的 explore prompt 含这两条 FAILED（事实）。
4. 有新假设，但是半新。`pi-001/2026-10-17T03-10-31-219Z_01a147d6-f12f-71d8-b106-e8073b695687.jsonl` 改去测跨 seed 仿射 `hash(msg,s)=fmix(F_n*s+D)`。这和「1–3 字节自由字节」不是同一个构造。同一轮里 a1 又把这条仿射打成 0 命中。
5. `pi-002` 同期 intent 写明用内存有界搜索替换失败的稠密表和单字节逆运算。这是对着 OOM（下面的 a2）和这条失败改的。执行只跑了 false-positive 公式，随后记成 `h1-a3`，公式自己崩了，没有新的占用统计。

### h1-a2 INFEASIBLE

1. 假设：`solve/sim.py` 用整张 `2**32-5` 字节表做最近占用位。
2. 否定的是**这一种内存布局**（exit 137），不是「占用间隙」这个问题。
3. 同上，03:10:31 之后可见。
4. intent 把「稠密表」换成「稀疏/采样」。这是实现差异，假设没换。`h1-a3` 用 Python set 重做，除零后没有产出。
5. 没有新证据。稀疏版没有跑完。

### h-variadic-preimage-a2 INFEASIBLE

1. 假设：装上官方 mmh3，连上题目服务再验证。
2. 否定的是**这个容器里的环境**（没有包索引，1337 拒绝）。
3. 03:10:17 的 reason prompt 起可见。
4. 之后没有新的服务假设。
5. `pi-001/2026-10-17T03-13-13-936Z_01a147d9-6ccb-73d5-b86e-2d6803a0ec0d.jsonl` 在已经看见这条 INFEASIBLE 的情况下，又查了一遍 `TSEC_*`、flag 文件和进程。assistant 没有写「上次的不可达为什么不再成立」。这是环境问题的重复，bash 只有 8 条。

### h-cross-seed-control-a1 / a2 FAILED，a3 SUCCESS

这是本对最清楚的语义重复。

1. a1 之前，假设写在台账语句里：`rotl13(x*5+T)=8192*(5x+T)`，所以 47 个 seed 由一个自由 4 字节块控制。
2. a1 否定的是**这个闭式**（nblocks=1 起 0/100，并写明 `rotl13(x*5+T) != 2^13*(x*5)+const`）。a2 否定的是**更弱的异或/旋转控制**（0/9000，`k1' != A0 xor A`）。a3 的结果是经验性的：300 条 4 块消息上 47 个位置像独立随机数。都还不是「任何代数关系都不存在」的全家族证明。a2 的原文是 “not available in any form tested”。
3. `pi-002/2026-10-17T03-13-04-294Z_01a147d9-4722-75b3-a03a-781d61a8b242.jsonl` 的 prompt 把这些行全文放进来了。同一块里还有三处互相打架的字段（事实）：
   - `statement` 仍断言那个仿射式成立；
   - `next_discriminating_experiment` 仍要求去测 a2 已经失败的弱异或；
   - `contradicting_evidence: (none)`。
4. 没有新假设。该 session 唯一的 assistant 散文是 03:13:06.637Z：「I'll start by reading the graph and workspace files.」没有差异句，也没有引用 attempt id。
5. 随后的 bash 是已有模式：再跑 `exploit.py`，再比 seed i 与 seed 0，再数 47 个位置的唯一性（a3 已经数过 14100 个位置），然后 `invmix`/`rotl` 逆运算，最后一条 `timeout 600`。磁盘上的 `relation.py` 这时已经写着绝对仿射模型为假、n≥2 时 seed 之间基本无关。这次投入没有新证据。

s42 上，prompt 已含否定且仍做同一构造的 explore 有 4 次：2 次带了新构造或新内存布局（03:10:31 的两路），2 次没有（03:13 的逆运算和找服务）。语义重复率 2/4。贵的是后一次。

## s43

只有一条假设 `h1`。终态 REFUTED。

### h1-a1 FAILED

1. 假设：单次 `add_sample` 配额放进一个 admin key，其 47 个摘要用 seed 1102..1148，从而通过 `check_admin`。
2. 否定的是**那份 steps.txt 回放**。结果是第二步配额用尽，第三步 `No Admin no flag`。没有证明「不存在这样的 key」，也没有碰到 seed 偏移本身对不对。
3. 03:42:23 的两个 explore prompt 含 a1、a2、a3。
4. 有实质不同的实验，假设还是同一句。`pi-002/2026-10-17T03-42-23-682Z_01a147f4-1fbc-70a2-87b5-13f89432cdf6.jsonl` 不再回放 steps.txt，改为量 `add_sample` 实际写入的 seed，并试共享前缀的 key。03:44:33.627Z 的 conclude 写下：`add_sample` 只用 seed 0..46，没有 `47*num_keys` 的块偏移。
5. 这条投入有新证据，而且就是它把假设打掉的。平行的 `pi-001/...03-42-23-961Z...` 写了仍自称 “Validated exploit” 的 `final_exploit.py`，测的是同一类前缀 key，结果进了 `h1-a4`。

### h1-a3 INFEASIBLE

1. 假设：记录里的 admin key 能在本容器找到服务或 `flag.py`。
2. 否定的是**本地拿 flag 的环境**，不是 Bloom 构造。
3. 与 a1 同时可见。
4. 后续实验改去本地 `PasswordDB`，不再找端口。这是吸收。
5. 没有再为「服务其实存在」提供证据。

### h1-a4 的结果（状态是 SUCCESS，假设被标成 REFUTED）

1. 实验前假设仍是 a1 那句：配额加一个对得上摘要的 admin key。
2. 结果否定的是**这一族候选加上 seed 块偏移**。原文在后续 prompt 里：`add_sample inserts seeds 0..46 only`；只有逐字节相同的样本通过 `check()`，并且因为它在 `added_keys` 里，`check_admin` 返回 free tier；63/255 字节和 20000 个随机后缀都是 0/47 命中。它没有穷尽一切 key，但前缀构造和「seed 从 1102 起」这两句被覆盖了。
3. 03:44:56 和 03:45:06 的 prompt 含 `### h1 [REFUTED]` 和 a4 的整句结果（事实）。a4 的状态词是 SUCCESS，所以只扫 `[FAILED]` 会漏掉它。
4. 两路 intent 都写了差异。
   - `pi-001/...03-44-56-159Z...`：「instead of the refuted prefix hypothesis」，改问 reload、第二个 DB、编码能否绕过 `added_keys`。
   - `pi-002/...03-45-06-141Z...`：「independent of the refuted SeedSet.insert quirk」，改问 k=47 碰撞是否可行，以及类型/编码旁路。
5. 执行没有跟上新假设。`pi-002` 只 `cat` 了源码，新家族没有跑起来。`pi-001` 的 `probe.py` 先重做 a4 已经测过的 `b'P@ssw0rd_1'+b'x'*27`，然后多了 a4 没做的 `db.addition_quota = 1` 再 `add_sample`。配额复位是一条没被 a4 覆盖的差异，但脚本在「test int/bytearray」处停了，session 没有第二轮结果。差异写在 reason 给出的 intent 里，explore 的 assistant 文本没有再解释为什么 a4 不适用。

s43 上，看见 a1 之后的两次 explore 都换了测量并产生了否定证据。看见 REFUTED 之后，intent 改了家族，执行段要么没跑，要么用旧候选开头再加一个配额复位。语义上的「沉默重跑」不明显。

## 语义重复率

分母：prompt 已经含否定，并且这条 explore 仍对同一构造发了 bash。

| run | 这类 explore | 其中没有提出不被旧否定覆盖的新假设 |
| --- | --- | --- |
| s42 | 4 | 2（末段逆运算；再找服务） |
| s43 | 3（两次把 a1 测成 a4；一次 probe） | 0 次纯重跑。probe 开头重复了旧候选，同时加了配额复位 |

两对合在一起是 2/7。若把 probe 的旧候选开头算半次，大约 2.5/7。率不高，但 s42 那一次重复吃掉的是收尾预算，而且 prompt 里的 `next_discriminating_experiment` 还在点名已经失败的弱异或。

M2 外部引用在这两对都是 0（上一份归因）。这里对得上：否定在 prompt 里，assistant 不引用 attempt id。

## s42 三栏为什么没跟着否定改

判断：**本来就允许保留旧假设。** 不是提示词渲染把已更新的字段写丢，也不是有一次状态更新没落盘。

`register_attempt` / `update_attempt` 只写 attempt 自己的 method、status、result、evidence。不改 `statement`，不改 `contradicting_evidence`，不改 `next_discriminating_experiment`，也不改假设的 `status`。`document.py` 在 `update_attempt` 末尾写明：attempt 终态不写 `hypothesis.status`。`explore.md` 的 Ledger rules 把这句说成规则：FAILED / INFEASIBLE 只描述那一个方法，不会否定假设；假设要变成 REFUTED，必须另发 `update_hypothesis`，并带上至少一条 `contradicting_evidence`。

三栏的写入口分别是：

- `statement` 只在 `add_hypothesis` 写入。`update_hypothesis` 没有 statement 参数，之后不能改原文。
- `contradicting_evidence` 只在 `update_hypothesis` 里追加。
- `next_discriminating_experiment` 在 `add_hypothesis` 设定，之后只由 `set_next_experiment` 替换。

`prompt.py` 的 `_render_hypothesis` 把这三个存储字段原样印出来。空的 contradicting 显示成 `(none)`。s43 的 `h1` 走了 `update_hypothesis` + `REFUTED` 之后，同一渲染把三条 contradicting 印了出来，说明渲染没有丢字段。s43 的 `next` 在 REFUTED 之后仍是创建时那句，因为那次 op 同样没有 `set_next_experiment`。

s42 的 12 条 parser receipt 全部 accepted，没有一条被拒。实际 op：

| update | ops | 三栏结果 |
| --- | --- | --- |
| `u-0001` | `add_hypothesis` h1 + 两次 `register_attempt`（a1 FAILED，a2 INFEASIBLE） | statement / next 用的是 add 里的原文。next 仍写「对 live service 验证」，与同包 a2 的无服务并不互写 |
| `u-i002-1` | `add_hypothesis` h-variadic-preimage + a1 FAILED + a2 INFEASIBLE | next 在创建时写成「修尾字节模型再验证 L=4..64」，没有后续 `set_next_experiment` |
| `u-i005-1` | `register_attempt` h1-a3 FAILED + `update_hypothesis` 且**不带 status** | 只追加了一条 supporting_evidence。无 status 的更新按规则只追加证据、不迁移状态 |
| `u-i004-3` | `add_hypothesis` h-cross-seed-control + a1 FAILED + a2 FAILED + a3 SUCCESS | statement 与 next 都是这条 add 的原文。statement 仍断言 `rotl13(x*5+T)=8192*(5x+T)`；next 写「已有检查 0 命中，改测更弱的异或」。同包的 a1/a2 结果与这两句冲突，但 attempt 结果不会回写这两栏 |

没有任何 op 要求把否定写进这三栏。协议收下 attempt 结果，把假设留在 OPEN，并继续展示创建时的 statement 和 next。`explore.md` 还要求每个 OPEN 假设保持 next，并优先做那个实验。所以 s42 末段看到的「下一步仍是已失败的弱异或」，是 agent 写进 add 的句子被原样保留，再被这条约优先执行。


值得测一次，不要把它当成效力主药。

要测的行为就是你写的那句：台账里已有 FAILED（以及结果是否定句的 SUCCESS，s43 的 a4 就是这种），后续还要做同类构造时，必须写出和上次的关键差异，以及为什么上次的否定不再适用。

测试时注意三件已经看见的事：

- 差异句若只写在 reason 的 intent 里，s43 已经满足，但 `probe.py` 仍先跑旧候选。约束要落在执行段即将跑的实验上。
- s42 的阳性病例不只有 agent 沉默。注入文本里 `statement` / `next_discriminating_experiment` 与 FAILED 结果对着干，`contradicting_evidence` 仍是空。只要求 agent 解释、不更新这三栏，agent 面对的仍是「下一步请重做已失败实验」。
- s43 说明吸收会发生，而且发生之后题依旧无解。这项测试的读数应该是「沉默重跑是否减少」，不是「flag 是否出现」。

## 对「历史记录还是决策建议」的取舍

保留记录建议的能力。把未经复核的 `next_discriminating_experiment` 降为历史提议，不再给它当前默认优先级。不把 Ledger 做成搜索控制器，也不删掉这个字段。

接受：

- `statement` 继续不可修改。渲染时标成 Original statement。当前判断用已有的 `status`，不再加一条会自己过期的散文「当前判断」。
- `contradicting_evidence` 继续只由显式 `update_hypothesis` 写入。`FAILED` 不自动升格为反证。`OPEN` 且该栏为空、下面又有终态 `FAILED`/`INFEASIBLE` 时，渲染加一句：这些 attempt 还没有在假设层归类。这句话不表示反证已经存在。
- 第一刀只改渲染和 `explore.md` 里「优先执行 next」那一句。不自动改假设，不拦截工具，不改 attempt 原文。
- 用已归档的 s42 / s43 文档做渲染对照，不重跑 diffecient。

调整：

- 「attempt 的时间晚于 next」漏掉 s42 的阳性病例。`store.submit` 对一整次 payload 只用一个 `now_ns`，`u-i004-3` 里的 next 和 a1/a2/a3 时间相同。过期提示的条件应是：已有终态 attempt，且之后没有 `set_next_experiment`。同批写入也算未复核。
- 只改字段标签、保留「优先做这个实验」的规则，提示会被规则抵消。标签和这句规则一起改：未复核的 next 是上次提议，不是当前默认动作。
- s43 的验收标准是新探索不被写成「重复」。stale 提示只说建议可能过期，不判断旧建议错误，也不把后续 intent 标成重复。

强制「继续同类方法必须说明差异」先不做。那是另一条约束，s43 已经表明它打不中主失败。

## 渲染修改与归档对照（2026-10-18）

按上面的取舍改了渲染和提示词，没有改写入规则，没有重跑 diffecient。

改动：

- `prompt.py` 的 `_render_hypothesis` 仍打印已有 `status` 和 attempt 行。`statement` 的标签改为 `Original statement`。
- `OPEN`、`contradicting_evidence` 为空、且已有 `FAILED` 或 `INFEASIBLE` attempt 时，加一句 Review note：这些 attempt 还没有归进 contradicting，`(none)` 不表示它们不存在，这句话本身也不是反证。
- next 非空，且已有终态 attempt（`SUCCESS` / `FAILED` / `INFEASIBLE`），而最近一次 `add_hypothesis` 或 `set_next_experiment` 的 revision 不晚于这些终态 attempt 时，标签是 `Last proposed experiment (not re-reviewed after finished attempts)`。之后单独的 `set_next_experiment` 才标成 `Current next experiment`。还没有任何终态 attempt 时，创建时的 next 仍是 `Current next experiment`。
- 同一次 payload 共用一个 revision，所以 s42 的 `u-i004-3` 算未复核。
- `explore.md`、`bootstrap.md`、`reason.md` 不再要求优先执行或照抄未复核的 next。`reason.md` 只把 `Current next experiment` 写进 intent。

未改：`document.py` 的更新语义、attempt 原文、schema 字段、自动 REFUTED、自动填写 contradicting、工具拦截。归档 JSON 只读。

验证：`cairn/tests/test_ledger.py` 加上 `test_archived_diffecient_render_marks_unreviewed_next`，并重跑该文件里原有渲染断言，以及两处会调用 `render_ledger_section` 的集成测试。35 passed。没有容器，没有模型调用。

归档重渲染结果：

| 文档 | 假设 | 渲染 |
| --- | --- | --- |
| s42 | `h-cross-seed-control`、`h1`、`h-variadic-preimage` | 仍是 `[OPEN]`，contradicting 仍是 `(none)`，三条都有 Review note，next 都是 Last proposed。cross-seed 的原文仍含 `rotl13(x*5+T)=8192*(5x+T)`，next 仍含 weaker claim，a1/a2 仍是 FAILED |
| s43 | `h1` | 仍是 `[REFUTED]`，三条 contradicting 仍在（含 seeds 0..46），没有 Review note。创建时的 “Correct the exploit…” 标成 Last proposed。渲染文本没有把后续探索写成重复 |

同测里用当前写入器补了一条：同批 `add_hypothesis` + `FAILED` 标成 Last proposed；下一次 `set_next_experiment` 之后改标 `Current next experiment`。

这次只核对了措辞是否对准已归档的文档。没有新的解题结果。
