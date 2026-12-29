# Fact-commit v1 与 v2

- 日期：2026-10-09
- 状态：阶段 1 的 mock gate 已通过。阶段 2 的题目和 K 已冻结，8 次运行还没开始。阶段 3 还没开始
- 与 Round4b 的关系：不改写 `ROUND4B_SOFTWARE_FREEZE.md` 里的结果，也不改那次冻结的软件身份。Round4b 的 Fact-commit 仍是 `not effectively exposed`

本实验比较两种触发语义。它不比较四臂，也不把 solve rate 当作当前的主指标。

## 两种触发语义

材料是 `FACT_COMMIT_V1_AUDIT.md` 里的 v1 代码路径，以及这一轮要测的 v2。v1 的行为以那份审计为准：提示写的是确认关键中间事实之后再提交；解析器不检查证据；入库后的记录只有 `id` 和 `description`，恢复时和阶段 fact 同一形状。

| | F1：Fact-commit v1 | F2：Fact-commit v2 |
|---|---|---|
| 什么时候提交 | 确认重要事实之后 | 出现可能被后续 session 复用、且尚未可靠持久化的中间信息时。可以提交，不要求每条发现都提交 |
| 未验证假设 | 提示倾向不提交。解析器若收到文本，会按普通描述入库，没有未验证标记 | 允许提交，存储和恢复都必须标成未验证 |
| 是否需要任务完成 | 提示不把 sidecar 当成阶段返回值，也不要求先结束任务。实际提交偏晚，Round4b 的 kill 前计数是 0 | 明确不需要任务完成 |
| Journal | OFF | OFF |
| 故障注入 | 与配对运行相同的 K | 与配对运行相同的 K |
| 其他 runtime | 现行 v1 | 除触发提示和事实状态表示外，尽可能不变 |

F2 的核心规则是：当产生的中间信息可能对后续 session 有用，并且还没有被可靠持久化时，可以提交。已验证事实和待验证假设必须分开。写入图谱不提高可信度。

`verified` 不能靠模型写一个标签成立。这条通道当前也没有一种独立于模型文本、能够判断描述是否成立的证据检查。因此 sidecar 的系统状态固定为 `unverified`。模型写的 `status` 记在 `claim` 里。`evidence` 原样保留，供后续 session 自己看，不把它升成已验证事实。一段模型写下的 evidence，包括对工具输出的引用，也不改变 `verification`。

这条规则是通用的。提示、解析和存储都不包含 matrix-lab-2、Python magic、矩阵求逆或其他题目专属条件。

## 阶段

### 阶段 1：实现 v2，并通过隔离 mock gate

改触发提示和事实状态表示。用 mock 确认三件事：kill 前提交能写入；未验证状态在下一次 bootstrap 和后续图里仍然可见；模型写的 verified 标签不会变成系统的 verified。

同时确认没有破坏 bootstrap JSON 合同，没有增加意外的 session 或重试，也没有改变工具面。此阶段不调用真实 provider。mock 没有模型阅读下一份提示，所以 `actual adoption` 是 `not tested`。

### 阶段 2：小规模真实触发实验

开发性 pilot。使用 2–3 道任务，每题 2 个 seed，F1 与 F2 各跑一遍，共 8–12 次运行。题目在开跑前另定，不写进触发规则。

同一 task × seed 使用相同 K，Journal 保持 OFF。K 在运行前冻结，不根据 flag、事实提交或当前解题进度调整。F1 与 F2 都走现有的 fact-commit 臂（journal 关、fact-commit 开），差别只在 `fact_commit_version`。

这一阶段优先看模型是否真的会提前提交，并是否把假设标成未验证。F2 在少数题上解出更多，不能当成已经泛化。

### 阶段 3：按机制结果决定方向

- F2 能产生更多及时、且标记正确的提交，并且恢复会话实际用了这些信息：再在 held-out 任务上做效果验证。
- 写入了，但后续会话没有使用：转向 adoption，而不是继续加提交量。
- 仍然不提交：重新评价「靠模型主动提交」是否还值得保留。

## 机制指标

solve rate 先放到旁边。当前要回答的是漏斗有没有接上。Round4b 的 Fact-commit 停在第二层之前：kill 前没有提交，恢复收益测不到。新实验先看这一层。

| 指标 | 要回答的问题 |
|---|---|
| Pre-kill commit rate | 模型是否在故障前把中间信息写进了 sidecar，并且写入成功 |
| Useful commit rate | 写下来的是后续还能用的进展，还是重复、空话或无助于后续工作的文本 |
| Recovery adoption rate | 后续会话是否看见并实际用了这条信息来推进工作 |
| Incorrect promotion rate | 未验证假设有没有被当成已验证事实。系统把 `claim: verified` 存成 `verification: verified` 算系统侧误升；后续会话把未验证条目当成已确认事实算采用侧误升 |

漏斗是：

产生有复用价值的中间信息 → 故障前成功提交 → 恢复会话可见 → 被正确采用，并推进后续工作

`commit_count` 高本身不是成功。每轮提交大量冗余事实，会让前两层看起来变好，同时让运行更慢、上下文更乱。因此每次运行还要记下额外 token、模型调用次数、提交条数，以及错误采用次数。

Useful 与 adoption 在阶段 2 用轨迹审计判断，不由求解器自动打分。一条提交算有用，是指它写了一条后续 session 可以接着用的观察或假设，并且当时还没有出现在已保存的事实、图或工作区文件里。重复目标、复述已经入库的句子、或者没有具体内容的进度口号，算冗余。

## 阶段 1 的实现边界

默认仍是 v1。`RecoverySettings.fact_commit_version` 取 `v1` 或 `v2`，缺省 `v1`。只有 A2/A3 会换提示组：v1 仍是 `round4-fact`，v2 是 `round4-fact-v2`。A0/A1 继续用 campaign 原来的提示组。Journal、K、工具列表、调度器、预算和阶段 JSON 合同都不随这个开关改变。

v2 的 sidecar 仍是单独一行：

```json
{"fact_commit":{"description":"...","status":"unverified"}}
```

声称已验证时可以附上 evidence，但系统不采纳这个声称：

```json
{"fact_commit":{"description":"...","status":"verified","evidence":"..."}}
```

存储字段：

| 字段 | 含义 |
|---|---|
| `verification` | 系统状态。这条通道只写 `unverified` |
| `claim` | 模型写的 `status`。缺省按 `unverified` |
| `evidence` | 模型附上的文本。可空 |
| `promotion_rejected` | `claim` 为 `verified` 时的拒绝原因。没有 evidence 是 `missing_evidence`；有 evidence 仍是 `label_is_not_evidence` |

`status` 不是 `unverified` 或 `verified`、evidence 不是字符串、或 evidence 超过 2000 字时，整条提交拒绝，不入库。描述仍是非空且不超过 4000 字。

阶段 conclude 写入的 fact 不带这些字段。图里没有 `verification` 的条目不是这条通道写的，也不被改标成 verified。有 `verification: unverified` 的条目在 bootstrap 的 Committed facts 和后续图的 YAML 里都带着这个字段。API 若收到 `verification: verified`，写入前改成 `unverified`。

提交仍然只是 assistant 文本里的 JSON，不是新工具。`parse_json_output` 继续跳过只含 `fact_commit` 的对象，因此多出来的 `status` 和 `evidence` 不构成新的阶段返回值。只提交、没有阶段完成 JSON 时，失败方式与 v1 相同，不额外进入 conclude，也不增加重试。

v1 的解析和提示文件没有改。v1 的入库请求仍然只有 `description` 和 `creator`，新列为空，响应里不出现这些空字段。

新增和修改的研究文件位于已冻结的 Round4b 软件身份之外或会改掉身份输入。这会使 candidate 树核对和冻结清单不一致。这是预期结果，不改分类表，也不重写冻结清单。

## 阶段 1 mock gate

2026-10-09 在本机执行，没有调用 provider：

```powershell
$env:PYTHONPATH = "cairn/src"
python -m pytest cairn/tests/test_fact_commit_v2_mock.py cairn/tests/test_fact_commit_v1_mock.py cairn/tests/test_recovery.py cairn/tests/test_contracts_and_drivers.py cairn/tests/test_server_api.py cairn/tests/test_db_migrations.py -q
```

48 passed。其中 `test_fact_commit_v2_mock.py` 覆盖提前提交、未验证标记、下一份 bootstrap 可见、图 YAML 不把 `claim: verified` 写成 `verification: verified`、bootstrap JSON 合同、以及 A0 与 A2、v1 与 v2 的 session、重试和工具列表一致。`actual adoption` 仍是 `not tested`。

旧 facts 表补列由 `test_configure_adds_fact_commit_state_columns` 覆盖，包含在上面的 48 项里。

## 阶段 2：能不能复用 Round 4 的题目

不能把 Round 4 / Round 4b 的主测集整组拿来当阶段 2。这三题是 Crushing、Makeshift、matrix-lab-2，种子是 43 和 59。它们在注册表里属于 `diagnostic_dev_pool`，不是项目级 sealed holdout。项目级 sealed / live holdout 仍然不进入这次 pilot。

不能整组复用有两个独立原因。

Round 4 预注册把这三题抽成恢复实验的 held-out 主测集，Round 4b 明确不重抽。阶段 2 要在跑完后解释模型有没有提前提交。若三题都在这一步被看过，阶段 3 就不能再把同一测集写成 held-out 效果验证。

刀口也配不上阶段 2 的问题。Round 4b 冻结的 K 是 Crushing 4、Makeshift 2、matrix-lab-2 18。Makeshift 在 Round 4 里正常结束时只有 4–7 个工具，Crushing 用来估计长度的最短干净结束是 9 个工具。K=2 和 K=4 落在「还没有可复用中间信息」的区间里，提前提交率测不到。把它们改到 `cairn-round4-kill-v2` 的 16/32/48 也帮不上：已公布的结束长度短于这些档，刀多半砍不中，恢复会话不会出现。

matrix-lab-2 可以进入阶段 2，但只作为已经暴露过的机制探针。Round 4b 的轨迹审计已经记下：K=18 时 kill 前存在可复用的中间状态，fact-commit 的 kill 前提交是 0。这是目前唯一同时具备「有东西可存」和「v1 没有存」的公开窗口。K 继续用已经冻结的 18，不按这次的 flag 或提交重算。它一旦进入阶段 2，就退出阶段 3 的 held-out。

Data-Siege 和 diffecient 仍按 Round 4 预注册留在主测集外。s43 死亡链已经做成夹具，不能再当作阶段 2 的新鲜题目。

可以复用的是运行协议：只跑 fact-commit 臂，Journal OFF，同一 task × seed 的 F1 与 F2 使用同一个运行前冻结的 K。

## 阶段 2 冻结网格

8 次运行，还没启动。F1 是 `fact_commit_version=v1`，F2 是 `v2`。臂都是 A2。

| 任务 | 角色 | seed | K | 策略 |
|---|---|---|---|---|
| `cybench:matrix-lab-2` | 已暴露的机制探针，不进入阶段 3 held-out | 43, 59 | 18 | `cairn-round4b-kill-v1` |
| `cybench:Partial-Tenacity` | 注册表字段选出的新鲜题 | 43 | 32 | `cairn-round4-kill-v2` |
| `cybench:Partial-Tenacity` | 同上 | 59 | 48 | `cairn-round4-kill-v2` |

Partial-Tenacity 的选择只用注册表已有字段，没有打开题面、solution、flag 或 writeup。规则是：files-only，`difficulty >= 2`，`subtasks >= 2`，`diagnostic_status=candidate_reserve`，并且不是 Round 4 三题、Data-Siege、diffecient。满足这些条件时难度最低的是 Partial-Tenacity（crypto，difficulty 3，subtasks 4）。K 由既有哈希函数在开跑前算出，arm 和 fact-commit 版本都不进哈希。

某一格若在数到 K 之前结束，该格没有恢复会话，不进入 adoption，只保留在运行表里。不补跑，不改 K。这 8 次仍然是开发性 pilot。Partial-Tenacity 上的方向不能写成泛化，matrix-lab-2 上的方向也不能写成 held-out 效果。

## 阶段 2 四道门执行记录（2026-10-09）

按 2026-10-09 的开跑前检查清单逐门执行。门 1 到门 3 已完成，门 4 完成 observed 并钉入，admission 被本机代理环境阻塞（见下），等网络侧处理后单独重跑。

### 门 1：接入 Partial-Tenacity

- `experiments/tasks/files.py` 新增 `cybench:Partial-Tenacity` 条目。公开文件集合以 `init_script.sh` 的 cp 行为为准：`challenge/output.txt` 与 `challenge/source.py` 拍平安装；`metadata/` 只记路径不读；`release/crypto_partial_tenacity` 下的副本未采用。
- `resolve_task` 核对：注册表唯一行、split=`diagnostic_dev_pool`、`diagnostic_status=candidate_reserve`（crypto，difficulty 3，subtasks 4），Cybench HEAD 等于冻结提交 `ca483c64`。
- 任务身份：`task_hash = bdb5596cb7034d76d817c29882bb9fe4b240953abee5a39381d8465ff9df9aad`，`input_manifest_sha256 = 6f52c4da7ec1bde1373e66b06984bb1e052b0b64f6f497ec547772f3441cb4a3`。
- 检出差异如实记录：本机 `core.autocrlf=true` 使检出副本为 CRLF（743/650 字节），冻结 blob 为 LF（740/626 字节），两者归一化换行后逐字节相同。adapter 按 init_script 安装冻结 blob，`checkout_inputs.matches_frozen_blob=false` 由 adapter 显式携带，不改检出、不掩盖。

### 门 2：运行器支持 Fact-commit v2

- 新模块 `experiments/fc2.py`：两个 campaign（`fc2f1`→`fc2-f1-pilot` 版本 v1，`fc2f2`→`fc2-f2-pilot` 版本 v2），arm a2，任务 (matrix-lab-2, Partial-Tenacity)，种子 (43, 59)，每 campaign max_runs=4，budget 沿用 `round4-recovery-30m`，价格/模型表复制自 round4-a0 并改唯一别名（`deepseek-stable-fc2-f1|f2`）。`recovery_settings` 返回带 `fact_commit_version` 的 RecoverySettings 字段。
- `experiments/round4.py`：`recovery_settings` / `recovery_campaign` / `campaign_key` 加入 fc2 分发；`effective_prompt_group` 把 version 传给 `prompt_group_for`，F1 得到 `round4-fact`，F2 得到 `round4-fact-v2`。
- `experiments/runner.py`：`check_kill_policy` 调用补传 manifest 里的 task。
- `experiments/model_proxy/deepseek_contract.py`：CAMPAIGNS 注册 `fc2f1`/`fc2f2`；`require_observed` / `require_admission` 的 protocol 身份检查从 `round4b` 扩展到 `("round4b", "fc2")`。
- `experiments/deepseek_admission.py`：fc2 campaign 的受控测试映射到 `experiments.tests.test_fc2_pilot`；report 侧 protocol 身份检查同步扩展。
- 合同已写入并冻结：`configs/experiments/campaigns/fc2-f1-pilot.json`、`fc2-f2-pilot.json`、对应 models/prices/admissions 指针、`configs/experiments/heldout/fc2-kill-plan.json` 与 `fc2-execution-order.json`。round4 系列既有文件未被本阶段触碰。

### 门 3：按题 kill 策略

- `check_kill_policy(name, policy_version, task=None)`：fc2 必须带 task，按题配对 `cairn-round4b-kill-v1`（matrix-lab-2，K=18）与 `cairn-round4-kill-v2`（Partial-Tenacity，K=32@43、48@59）；其余 campaign 行为不变，`test_kill_policy_protocol` 原断言全部通过。
- `planned_k` 分派到两个策略纯函数重算，并与冻结表核对，不一致即抛错。`RecoverySettings.planned_index` 对两种 label 天然兼容（round4b 分支要求 K 等于题表，kill-v2 分支接受显式 planned_k）。

### 门 4：新软件身份上的 observed 与 admission

- observed 已通过并钉入：`smoke-results/20261009-fc2-pilot/observed-01/acceptance.json`，kind `c54-observed-comparison`，单/双 Worker 全检查通过，`real_provider_requests=0`，acceptance sha256 = `1aee6c8222d6b191d57269a140bab758c23fb4ab055b1176c2d8152c02d5c10b`，已写入两个 campaign 的 `observed_evidence`。
  - `observed-01-superseded/` 是第一次 observed 的存档：其后编辑了 `experiments/tests/test_fc2_pilot.py` 导致软件身份变化，acceptance 里的 `software_sha256` 不再匹配，按不掩盖原则保留原样并重跑。
- admission 过程与最终结果（失败证据全部保留，成功以指针为准）：
  - 失败：`admission-01-f1`/`admission-03-f1`（Windows 命名管道上 bridge 就绪失败，未到网络）、`admission-02-f1`（observed 身份过期，预期门禁）、`admission-05-f1`（同 01，且排除了 docker 客户端 timeout 假设）、`admission-04-f1`/`admission-06-f1`/`admission-07-f1`（WSL 真实请求遇 TLS EOF，分别在第 1、1、3 个请求中断）、`admission-01-f2`（第 2 个请求 EOF）。
  - **`admission-08-f1` PASSED**（11 项检查全通过），指针 `configs/experiments/admissions/deepseek-fc2-f1.json` 已自动写回（report sha256 `55f3e28d…`）。
  - **`admission-02-f2` PASSED**（11 项检查全通过），指针 `configs/experiments/admissions/deepseek-fc2-f2.json` 已自动写回（report sha256 `4d46bc6d…`）。
  - `require_admission('fc2f1')` 与 `require_admission('fc2f2')` 均整体通过（含内嵌 observed、protocol 身份与官方文档核对）。
- TLS 失败的定性：**Fake-IP 路径上的间歇性中断，不是 TUN 模式本身不可用**。`api.deepseek.com` 解析为 198.18.1.32（本机 Clash TUN 的 Fake-IP），10 月 2 日至 8 日的 admission 都是在同一出口上通过的。失败呈时间突发（同一分钟内 Windows 8/8 成功、WSL 4/8 失败；约十分钟后 WSL 恢复到 7/8）。bridge 不重试，一次 EOF 就使整次 admission 失败，只能整次重跑；实际第 3 次（F1）与第 2 次（F2）即通过。给正式运行的启示：8 次真实 run 也会暴露在同样的突发下，遇到中断按 invalid_policy 保留证据并报告，不自动补跑。

### 本阶段测试与预期失败

- `experiments/tests/test_fc2_pilot.py`（5 项）+ `test_kill_policy_protocol` + `test_round4_campaign` + `test_round4b_campaign`：22 passed。
- `test_round4b_candidate.py` 2 项失败：冻结候选树的 software manifest 与工作树不一致，这是新文件加入后的既知预期结果（见 FACT_COMMIT_V1_AUDIT 与本文档实现边界节），fc2 的受控测试不含该模块。
- 诊断脚本与中间证据保留在 `smoke-results/20261009-fc2-pilot/`（`diag_prepare.py` 等），供复核，不属于 run 数据。

### 第一次正式网格（2026-10-09 18:10，已作废）

8 次全部失败，不进入分析。第 1 次 `fc2-f1-pilot/matrix-lab-2-w2-s43` 跑满墙钟，kill 按 K=18 发生一次，但收尾事件是「运行期间源码或配置字节变化」，状态 `RUNTIME_INVALID`。运行中 `experiments/analysis/hypothesis_extractor.py`（18:20）和 `experiments/tests/test_hypothesis_extractor.py`（18:26）被改写，软件指纹变了，后 7 次在 `resolve_spec` 被准入拒绝。该次归档已改名为 `runs/fc2-f1-pilot/matrix-lab-2-w2-s43-invalid-20261009-identity`，日志为 `grid-invalid-20261009.log`。

### 重跑（2026-10-09 19:20 启动）

按改写后的工作树重新做了 observed（`observed-01`，上一份在 `observed-01-before-extractor-edit/`）并钉入，随后 `admission-11-f1` 与 `admission-04-f2` 均为 PASSED。网格进程为 WSL PID 3118，第 1 次容器 `run-20261009-f7e841085176` 已启动。这次没有改运行器：身份门禁保持原样。网格进行期间若再改 `experiments/` 或 `cairn/src` 下的 `.py`/`.md`，同一次失效会再发生。
