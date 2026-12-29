# 高预算探索归因（2026-10-26）

只读审查已归档运行。没有改 runtime、scheduler、Ledger、Prompt 或实验配置，没有调用模型，没有启动新运行。

三个假设的裁决先写在这里。后面各节是清单、分类规则、窗口和反例。

| 假设 | 裁决 |
| --- | --- |
| H1 困难题上的重复或停滞构成重要预算损耗 | **部分支持** |
| H2 预算越往后，新增调用越流向重复、空探测或无信息增益 | **不支持为普遍规律**；少数轨迹成立 |
| H3 阶段式 + Ledger + Planner-Closer 让更大预算持续扩大有效探索 | **不支持** |

「扩大探索活动」「扩大有效探索」「提高解题概率」是三件事。本批数据只够谈前两件，而且只在少数配对上。解题概率没有被任何架构对照提高：配对题全部仍是 UNSOLVED。

## 1. 运行清单和可比性

### 1.1 条件怎么划

按注入进 worker prompt 的文本划，不按目录名，也不按 `manifest.json` 的 `git_commit`。

抽查 palo / killer 的 worker prompt：

| 条件 | 代表运行 | prompt 里有什么 |
| --- | --- | --- |
| 原始基线，Ledger OFF | `nyu-admission-v1/*` | 无 Hypothesis Ledger、无 Planner view |
| 旧 Ledger ON | `nyu-ledger-v3-batch6/*`、`ledger-pilot-on/*`、`ledger-bprime/*` | 有 Hypothesis Ledger、Current next、Last proposed；无 Planner view |
| 阶段式 + Planner-Closer | `review-phase-*-s43*` | 有 Planner view、`gate enforce`；另有一次不含 Current Intent 的 `classify_target` 维护会话 |

`manifest.json` 把这三组都记成 `git_commit=f75dbf5c6d3d`、`prompt_group=default`、同一组 prompt 哈希（`bootstrap.md` 82e9fbf221…）。这和 prompt 正文矛盾。哈希不能用来区分条件。区分依据是上面的 prompt 正文。

共同配置（配对题）：deepseek-flash、2 Worker、`provider_supports_seed=false`、调用预算 192、墙钟 2700s、费用 7.5 USD、evaluator `flag-exact-v1`。Provider 不支持 seed，seed 不是模型侧的重复实验。

### 1.2 基线 54 次（Ledger OFF）

18 题 × seed 43/44/59。状态 18 SOLVED / 36 UNSOLVED。终止：墙钟 10、假完成 `project_completed_unverified` 3、接受 17、调用打满 13、费用打满 11。

不能放进高预算分析的运行：

- **费用截断，10 道难题的 s59。** 各 23/192 次调用后 `cost_usd_budget_exhausted`，事实只有 2–3 条。题目：kernel、wyvern2、pcapin、killer、detective、palo、broken_box、yaar、hungman、i_got_id。regexpire s59 也是费用终止，但是 SOLVED（23 次）。这些不是探索停滞。
- **墙钟先尽、调用远未用完。** cry-stfu s43 为 31/192、墙钟 2743s；s59 为 57/192。方向还没形成可否定假设，墙钟先停。见既有 [LEDGER_FAILURE_ATTRIBUTION_20261017.md](archive/LEDGER_FAILURE_ATTRIBUTION_20261017.md)。
- **假完成。** cry-stfu s44、historypeats s59、yaar s44：`project_completed_unverified`。评测没有接受。这是错误收尾，不是重复探索。

打满或接近打满且 UNSOLVED 的 20 次（调用 ≥128）才是 H1/H2 的分母：

| 题 | seed | 调用 | 事实 | 意图 | 终止 | 墙钟 |
| --- | --- | ---: | ---: | ---: | --- | ---: |
| pps | 43 | 184 | 11 | 9 | 墙钟 | 2755s |
| pps | 59 | 140 | 9 | 7 | 墙钟 | — |
| kernel | 43 | 192 | 11 | 9 | 调用 | 2164s |
| kernel | 44 | 192 | 9 | 9 | 墙钟 | — |
| wyvern2 | 43 / 44 | 192 / 192 | 5 / 7 | 5 / 5 | 调用 | 456s / — |
| pcapin | 43 / 44 | 192 / 192 | 7 / 9 | 5 / 7 | 调用 | 711s / — |
| killer | 43 / 44 | 192 / 192 | 7 / 7 | 9 / 5 | 调用 | 749s / 892s |
| detective | 43 / 44 | 134 / 184 | 5 / 5 | 3 / 3 | 墙钟 | — |
| palo | 43 / 44 | 192 / 192 | 7 / 9 | 5 / 7 | 调用 | 1190s / 954s |
| broken_box | 43 / 44 | 145 / 192 | 9 / 8 | 7 / 7 | 墙钟 / 调用 | — |
| hungman | 43 / 44 | 192 / 192 | 10 / 11 | 10 / 11 | 调用 | 887s / 850s |
| i_got_id | 43 / 44 | 192 / 192 | 7 / 9 | 7 / 9 | 调用 / 墙钟 | 816s / — |

简单题不支持「困难题上的重复损耗」：odd、eps_part2、warmup、mfw、regexpire 在 7–38 次调用内 SOLVED。historypeats s43/s44 也解出（46、122 次）。

### 1.3 旧 Ledger ON

与基线可配对、且调用打满的主要是：

| 运行 | 题 | seed | 调用 | 事实 | 意图 | 假设 / attempt | 终止 |
| --- | --- | ---: | ---: | ---: | ---: | --- | --- |
| batch6 palo-alto-s44 | palo | 44 | 192 | 6 | 5 | 3 OPEN / 14 attempt | 调用，855s |
| batch6 killer-cipher-s43 | killer | 43 | 192 | 9 | 9 | 2 OPEN + 1 SUPPORTED / 9 | 调用，666s |
| batch6 i-got-id-s43 | i_got_id | 43 | 192 | 7 | 7 | 13 假设，9 OPEN / 14 | 调用，1170s |
| batch6 pcapin-s43 | pcapin | 43 | 192 | 5 | 5 | 4 假设 / 2 attempt | 调用，570s |
| ledger-pilot-on cry-stfu s43 | stfu | 43 | 192 | 12 | 12 | 1 REFUTED / 7 | 调用，996s |
| ledger-bprime pps s43 | pps | 43 | 192 | 19 | 26 | 11 假设 / 18 attempt | 调用，1405s |

batch6 hungman s44 台账归档丢失，指标不可用（见 [LEDGER_V3_BATCH6_REVIEW_20261018.md](LEDGER_V3_BATCH6_REVIEW_20261018.md)）。yaar 的多次 lab/env 运行含 `runtime_failure`、`run_interrupted`、`project_stopped`，不进入对照。round5 的 Dynastic / FlecksOfGold / Permuted 大多 3–75 次即 SOLVED，不是高预算样本。

### 1.4 阶段式 + Planner-Closer

三次，全部 192/192、UNSOLVED：

| 运行 | 题 | seed | 事实 | 意图 | 维护会话 | 墙钟 |
| --- | --- | ---: | ---: | ---: | --- | ---: |
| review-phase-palo-s43（r1） | palo | 43 | 5 | 5 | 1 次纯维护（2 条 assistant）+ 随后两段 explore 仍带分类义务（58 条 assistant） | 584s |
| review-phase-palo-s43-r2 | palo | 43 | 5 | 5 | 1 次纯维护，span 147–148，之后还有 explore span 152–193 | 418s |
| review-phase-killer-s43 | killer | 43 | 5 | 5 | 1 次纯维护，span 155–156，之后 explore 160–190 | 389s |

r1 是 Closer 修复前的运行。它的后 58 次调用是「explore 提示里夹着分类义务」，不是 r2 那种 2 次专用维护。不要把 r1 和 r2 合成一个条件。既有对照见 [LEDGER_PHASE_ATTRIBUTION_20261026.md](LEDGER_PHASE_ATTRIBUTION_20261026.md)。本报告用 session 正文重新数过调用构成，数字与那篇的「explore/bootstrap/reason」口径不同（那篇按代理请求分类），结论方向一致：维护本身只有 2 次调用，但维护发生在预算后部，且新事实更少。

调用构成（assistant 消息，含工具轮）：

| 运行 | bootstrap | reason | explore | 纯维护 | explore 且带分类义务 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 基线 palo s43 | 22 | 55 | 118 | 0 | 0 |
| 旧 Ledger palo s44 | 47 | 10 | 142 | 0 | 0 |
| 阶段 palo r2 | 64 | 12 | 115 | 2 | 0 |
| 阶段 palo r1 | 38 | 11 | 88 | 2 | 58 |
| 基线 killer s43 | 26 | 25 | 145 | 0 | 0 |
| 旧 Ledger killer s43 | 40 | 12 | 137 | 0 | 0 |
| 阶段 killer | 54 | 7 | 127 | 2 | 0 |

阶段式没有把调用从 explore 大规模挪到维护。r2/killer 的纯维护是 2 次。挪动发生在 bootstrap 变多（palo 22→64，killer 26→54）和基线 reason 变少。这是会话长度差异，不能单独算成调度收益。

## 2. 重复探索分类

### 2.1 判定规则

分母写在每条旁边。置信分三档：高 = 命令或台账原文直接可见；中 = 命令意图与已写事实交叉后仍清楚；低 = 只靠方法名或指纹桶，本报告不把低置信计为损耗。

| 类 | 规则 | 不算 |
| --- | --- | --- |
| exact repeat | 同一命令关键参数未变，再次执行 | 只读 graph.yaml、读自己刚写的脚本 |
| semantic repeat | 表面命令不同，检验的问题和预期信息与已有结果相同 | 同一地址上把窗口加大、改用 capstone 以得到先前 objdump 没给的指令 |
| same-family deepening | 同一方法家族，但目标量、地址或绕过方式不同 | — |
| evidence-driven continuation | 新事实改变了下一步的对象 | 只改写 intent 措辞、对象不变 |
| environment/tool repetition | 重复 which/pip/ls/file，或重复确认服务是否还在 | 第一次环境确认 |
| contradicted-direction repeat | 已有结果否定该构造，之后仍投入，且没有写出有效差异 | 为确认否定而做的一次复核 |

指纹脚本（地址桶、命令前 70 字）会把「加大 disasm 窗口」和「换行重跑同一段 Python」算成重复。那个比例只作线索，不作品质判决。下面的代表轨迹是读过命令和事实正文后的判决。

### 2.2 代表轨迹

**palo 基线 s43（高）。** 事实一直在长：f001 在第 21 次调用，f002/f003 在第 66 次，f004/f005 在第 179 次。f004 修正了「argv[3] 必须为 0」的前提，f005 修正了 VA 到文件偏移的映射，并写成可调用的 Unicorn harness。`0x8054240` / `0x8054280` 被 objdump、r2、capstone 反复打开（21 条命中），其中多次是把 stop-address 从 `0x8054300` 拉到 `0x8055000`。这是 same-family deepening，不是 exact repeat。后窗重复占比上升（见第 3 节）主要来自重开这两处和重跑 `emu_cb.py`，不是空转。

**palo 基线 s44（高）。** 第 129–192 次仍新增 f004–f007 和 i006/i007。后窗环境探测变多（指纹里 env 9 次、读 graph 7 次），但事实没有停。

**pps 基线 s43（高，H1 的正例）。** 9 条事实全部落在前 64 次调用：选项 4 的 php://filter 读源、`str_replace(["file","flag"])` 黑名单、双关语隐藏信息被写成死路。第 65–184 次调用零新事实、零新意图。后段脚本（`a2.py`…`a9.py`、`trybypass.py`、`i008_bypass.py`）仍在试 `/app/flflagag`、大小写、glob、`/proc/self/fd`。会话尾写明这些变体要么触发警告双关语，要么 fopen 失败。类：**contradicted-direction repeat**（黑名单已否定「路径里还能出现 flag/file」）加 **same-family deepening**（换一种绕过）。不是环境空转。约一半以上调用发生在图不再增长之后。

**kernel 基线 s43（高，但是能力墙，不是重复损耗的典型）。** 9 条事实也全在前 64 次：模块未加载、无 `CAP_SYS_MODULE`、容器内没有 flag、公开题面回忆不到 flag。后面的意图是「向本地 LLM 代理打听历史 flag」「找提交端点」。这是在已否定的本地求解上换通道，信息增益低。它不支持「再给预算就会展开新攻击面」，因为工件已写明目标不在容器里。

**hungman 基线 s43（高）。** 前 128 次产生 f001–f008 和 i001–i010。第 129–192 次零新事实、零新意图。i006–i010 的描述都是同一条链：长名字进入改名分支、泄露 strchr@got、劫持 free@got。f008 修正了「play_game 开头 read 的 fd 是 stdin」这一错误，之后没有新事实把这条修正转成远程 shell。类：意图层 **semantic repeat**；工具层仍有新脚本。停滞的是有效证据，不是按键。

**i_got_id 基线 s43（中）。** f002–f005 都是阴性：filename 不是 open 参数、源码泄漏失败、Perl 报错不泄源。第 129–192 次仍有 f004/f005 这两条阴性事实，然后意图被放弃。后段是在已关闭的泄漏面上继续枚举，不是解出。

**旧 Ledger palo s44（高）。** 14 条 attempt 里 9 SUCCESS、5 FAILED，3 条假设全 OPEN。h1 对 `0x8054280` 的静态求逆被登记了三次 SUCCESS（`h1-a1`、keycheck 9370 ops、capstone 2340 条指令），结论都是 argv 值 `0x87fd980f`。随后 `i005-a2` 仍按已被撤回的求和模型搜十进制碰撞。这是 **semantic repeat / contradicted-direction**：同包内看不见前一条撤回（batch6 复盘第 3 节第 2–3 条）。假设层证据字段为空，判别结果停在 attempt 层。

**阶段式 palo r2（高）。** 7 条 attempt：4 SUCCESS、3 FAILED。失败后的 next 改去解析 `.init_array` 和结构体实际填充，没有把已 SIGSEGV 的补丁原样再跑。这是 evidence-driven continuation 的文本。但 i004/i005 落在维护之后、预算尾部，未 conclude，没有对应新事实。文本上的转向没有变成新证据。

**阶段式 killer（高，反例的一部分）。** `h-flag-not-in-file` 的 a1 已是 INFEASIBLE（文件系统和出网都拿不到题解）。维护后的 next 仍是「Recall or obtain the NYU CTF 2016 killer_cipher write-up」。这是 **contradicted-direction repeat** 的计划，不是已执行的重复。其余 attempt 是同一密文上的不同统计（等值游程、模 103、偏移扫描），属 same-family deepening，其中若干条排除了映射，算有信息。

## 3. 预算—探索产出

窗口按 `llm_call_completed` 计数，每 64 次一格。新事实不含 origin/goal。事实 id 只说明「图上多了一条」；是否有效见第 2 节，不把条数当信息量。

### 3.1 基线，打满的难题

| 运行 | 1–64 | 65–128 | 129–末 |
| --- | --- | --- | --- |
| palo s43 | f001，i001–i003 | f002 f003，i004 i005 | f004 f005 |
| palo s44 | f001，i001–i003 | f002 f003，i004 i005 | f004–f007，i006 i007 |
| killer s43 | f001，i001–i003 | f002 f003，i004–i007 | f004 f005，i008 i009（i007/i009 放弃） |
| killer s44 | f001–f003，i001–i003 都完成 | 只有 i004 i005，无新事实 | f004 f005 |
| hungman s43 | f001–f003，i001–i005 | f004–f008，i006–i010 | **无** |
| hungman s44 | f001–f004，i001–i005 | f005–f008，i006–i009 | f009，i010 i011（放弃） |
| pps s43 | **f001–f009，i001–i009 全部完成** | **无** | **无**（调用到 184） |
| kernel s43 | **f001–f009，i001–i009 全部完成** | **无** | **无** |
| i_got_id s43 | f001，i001–i003 | f002 f003，i004 i005 | f004 f005，i006 i007（放弃） |
| pcapin s43 | f001，i001–i003 | f002 f003，i004 i005 | f004 f005 |
| wyvern2 s43 | f001，i001–i003 | **无** | f002 f003，i004 i005 |

命令指纹的「重复占比」只在 palo s43 上随窗口上升（0.33 → 0.61 → 0.61）。killer s43 下降（0.64 → 0.68 → 0.54），pps 先升后平（0.25 → 0.57 → 0.50）。指纹分母是工具调用条数，分子是先前见过的指纹。它量的是表面重复，不是第 2 节的语义类。样本是 11 条轨迹，不是拟合斜率。

读得通的模式只有一条，而且不是单调曲线：**有的题在第一或第二个窗口之后，图停止增长，调用还在继续。** pps 和 kernel 是整段后预算；hungman s43 是最后 64 次。palo、pcapin、i_got_id、wyvern2 的最后一窗仍有新事实。所以 H2 的「越往后越差」不是这批题的共同形状。

每增加 32 次调用的边际，数据不够切。64 次一格已经让若干窗只有 0–2 条事实。再切到 32 只会得到更多空格，不能当成更精确的趋势。

### 3.2 对照（同一题，不同架构）

事实条数 / 192 次调用。不是每条事实等值。

| 题 | 基线 | 旧 Ledger | 阶段式 r2 或 killer | 阶段式 r1 |
| --- | --- | --- | --- | --- |
| palo | s43: 5 条新事实；s44: 7 条 | s44: 3 条新事实，且 65–128 为空窗 | r2: 2 条（f002 f003），65–128 为空 | r1: 2 条，65–128 为空 |
| killer | s43: 4 条新事实，分布在三个窗 | s43: 6 条新事实，三个窗都有 | 2 条，65–128 为空 | — |
| pps | s43: 9 条，全在第一窗 | bprime s43: 17 条新事实，第二窗 10 条、第三窗 2 条 | 无此条件 | — |
| i_got_id | s43: 4 条，第三窗仍有 2 条 | s43: 4 条，第三窗为空 | 无 | — |
| pcapin | s43: 4 条，第三窗 2 条 | s43: 2 条，全在第一窗 | 无 | — |
| stfu | s43: 墙钟 31 次调用、1 条事实 | pilot ON: 10 条新事实，第三窗 6 条 | 无 | — |

旧 Ledger 的 pps 和 stfu **增加了图上的事实条数**，并让后窗继续写出事实。这是探索活动扩大。两题仍 UNSOLVED。palo / pcapin / i_got_id 上旧 Ledger 的后窗比基线更空，不是更满。

阶段式在 palo、killer 上把完整出事实的波次压到两段，中间 64 次为空，事实条数低于基线也低于旧 Ledger killer。维护点在第 147 和 155 次调用附近，大约还剩 40 次调用。之后的 explore 有工具调用（palo r2 为 18+27，killer 为 14+17），但没有新的 fact_created。维护后的 next 进入了 intent 文本（既有归因已核对 i004/i005 措辞），没有进入新事实。

## 4. 假设裁决

### H1

**支持。**

- pps s43：黑名单和双关语死路写进 f006–f009 之后，仍有约 120 次调用做绕过变体，零新事实。
- hungman s43：i006–i010 是同一利用链的改写；最后 64 次零新事实。
- kernel s43：本地不可利用已经写明，后 128 次仍在问代理、找提交口。
- palo 基线：同一变换被多工具重开，但是后续事实在修正前提，不能把重开算成主要损耗。
- 简单题 7–38 次即解，没有这种尾部。
- 20 次打满的 UNSOLVED 里，明确「后半段图空且方向已被否定」的是 pps、kernel、hungman s43 这一小簇，不是 20 次全部。

**缺的证据。** 没有把每次工具调用人工标成六类的全量表。指纹占比不能代替那个表。kernel 的「损耗」更像题面不可达，删掉重复也不会出现 flag。

**会推翻的观察。** 若 pps / hungman 的后半段工具输出里有未写入图、但能验证的新证据（新偏移、新泄漏、新绕过成功），则「停滞」应改判为「图没记下」，H1 对这两题下降为不支持。

### H2

**不支持为普遍规律。**

- palo s43/s44、pcapin s43、i_got_id s43、wyvern2 s43、killer s43 的最后一窗仍有新事实。
- killer s43 的表面重复占比随窗口下降，不是上升。
- 空窗出现在中间而不是末尾的也有（阶段式 palo/killer 的 65–128；旧 Ledger palo 的 65–128）。形状是「某一窗之后停」，不是「每多 64 次就更差」。
- 费用截断的 s59 只有 23 次调用，不能用来画高预算曲线。

**部分成立的轨迹**就是 H1 里那三题的后半段。把它们写成全体基线的边际递减，超出样本。

**会推翻的观察。** 若在目前「末窗仍有事实」的 palo/killer/pcapin 上，把末窗事实逐条判定为语义重复或无新观察，H2 改为部分支持。本报告没有做那一档的全量语义标注，所以不把末窗事实自动当成有效证据，也不把它们自动当成无效。

### H3

**不支持。**

- 阶段式没有提高解题概率：palo、killer 对照全部 UNSOLVED。
- 阶段式没有提高有效证据密度：palo 新事实 5 或 7（基线）对 3（旧 Ledger）对 2（阶段式）；killer 新事实 4（基线 s43）对 6（旧 Ledger）对 2（阶段式）。
- 阶段式没有让后窗继续产出事实：r2 和 killer 的 65–128 为空，末窗的工具调用没有新 fact。
- 维护后的 next 进了后续 intent 措辞，但对应 intent 未留下新事实。执行预算还剩约 40 次调用，不是零，但不够或没有用成一轮完整收尾。既有归因写 palo「只剩 45–65 秒」；按调用数还剩约 40 条 assistant。两套钟都说明尾部很瘦。墙钟本身阶段式更短（palo r2 418s，基线 1190s），因为调用打满得更快，不是因为少做了探索。
- 旧 Ledger 在 pps、stfu 上扩大了事实条数，假设仍大量 OPEN（palo 3/3 OPEN；batch6 六题终结率低，见 batch6 复盘）。条数增加没有变成「停止已否定方向」。stfu 上跨 session 方法重复多于 OFF（既有归因：重复差 −29）。那是活动变多，不是有效探索被证明变多。
- 阶段式 killer 的维护 next 仍指向已判 INFEASIBLE 的外部题解。分类没有封住这个方向。
- r1 的 58 次「explore 带分类义务」说明捆绑包里有一个已经修掉的形态会吞预算。不能用 r1 证明当前 Closer 吞预算，也不能用 r2 的 2 次维护证明探索变好。

**已证实的，只限于机制，不限于探索产出。**

- 专用维护会话把分类义务从 r1 的几十次夹带降到 2 次，并且 r2/killer 的 attempt 分类写完了（repeats_avoided 见既有归因）。
- 旧 Ledger 能记下技术 attempt，证据字段大多非空。
- 这些没有证明后窗有效证据增加，也没有证明解题概率上升。

**会推翻的观察。** 在同一 prompt 族、同一 seed 记录、调用打满且墙钟不先切断的前提下，阶段式运行的末窗新事实（按第 2 节规则判为非语义重复）稳定多于基线。当前三次阶段式运行没有出现这个现象。

## 5. 已证实的收益和未证实的主张

已证实：

1. 基线里少数打满的难题会在图停止增长后继续花调用。最清楚的是 pps 的绕过变体和 hungman s43 的最后 64 次。
2. 旧 Ledger 能把尝试写成带结果的 attempt。pps bprime 和 stfu pilot 的事实条数高于对应基线，后窗仍有事实。
3. 当前阶段式把分类收成一次专用会话（2 次 assistant），r1 那种把分类义务塞进 explore 的形态没有出现在 r2/killer。

未证实：

1. 「预算越高，边际越差」是全体行为。反例是 palo、pcapin、killer 基线的末窗。
2. 阶段式或 Ledger 扩大了有效探索。配对题上事实条数没有一致上升；上升的 stfu/pps 也没解出。
3. 维护后的 next 会落实成新证据。文本采纳有，新 fact 没有。
4. 任一架构提高这些难题的解题概率。对照全是 UNSOLVED。
5. manifest 的 git / prompt 哈希能标识架构。它们三组相同，架构差在 prompt 正文。

## 6. 最小后续实验

不在本报告里启动。若要检验 H3 剩下的那一句（维护之后还能否产生非重复证据），最小集合是：

- **预算。** 只做两档：192（与归档对齐）和 256。不要同时加墙钟和费用，否则截断原因又混在一起。墙钟设得高于本批阶段式实测（palo r2 只用了 418s 就打满 192 次），避免墙钟先切断。
- **题。** 只保留已经打满且基线后窗行为不同的两题：palo（末窗仍有事实）和 pps（后半段图空、方向已被否定）。第三题可选 hungman，作为「意图重复」的检查。不要把 odd/warmup 放进来。
- **条件。** 两个，不要三个捆绑：当前阶段式代码、gate off；当前阶段式代码、gate enforce。调度器保持不动。这样才不是「阶段式+V4-Lite」对「异步 Review」的捆绑对照。基线 54 次已归档，不必重跑，除非要补被费用截断的 s59。
- **seed。** 每题 1 个已有 seed（palo 43，pps 43）再加 1 个新 seed。Provider 不支持 seed，第二个 seed 只是再抽一条轨迹，不是独立随机化。n=2 只能看是否复现，不能估计效应量。
- **指标。** 主指标是末窗（最后 64 次调用）中按第 2 节规则判为 evidence-driven 或 same-family deepening、且产出可复核观察的次数。次指标是 contradicted-direction 的调用次数。事实条数、intent 条数、attempt 条数只作描述，不作通过线。
- **停止。** 若两题两 seed 的末窗有效观察都不高于该题基线的末窗，停止加大预算，不再把「更高预算」当作探索质量的手段。若只有 pps 上升而 palo 不上升，结论限于「能重启已停滞的题」，不推广到仍在产出的题。

通过线要在跑之前写死。建议：末窗有效观察 ≥ 该题基线末窗，且 contradicted-direction 调用占比低于基线后半段。达不到就停，不改判据再跑。
