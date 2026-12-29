# Fact-commit v1 机制审计与 mock 恢复

- 日期：2026-10-09
- 范围：只读审计现有 v1，并用隔离 mock 检查恢复可见性
- 状态：正式 runtime、prompt、调度、预算和已冻结产物没有改
- 与 Round4b 的关系：matrix-lab-2 上 Fact-commit 仍是 `not effectively exposed`。本文件不改写那次结果

Mock 不调用 provider，也不证明真实模型会提交或采用事实。`actual adoption` 一律是 `not tested`。

## 触发语义

Fact-commit 没有工具。模型在 assistant 文本里写一行 `{"fact_commit":{"description":"..."}}`。`RecoveryWatch` 在 `message_end` 且 `role=assistant` 时解析这段文本；A2/A3 才调用 `commit_fact`。解析成功后 `POST /projects/{id}/facts`，表里只有 `id` 和 `description`。

可调用阶段由提示决定，调度器没有按阶段关掉解析：

| 提示 | sidecar 说明 | 下一会话怎么看见 |
|---|---|---|
| `round4-fact/bootstrap.md` | 有。要求确认关键中间事实后另起一行，并继续工作 | `{committed_facts}`，跳过 `origin` 和 `goal` |
| `round4-fact/explore.md`、`reason.md` | 有，同样是确认后的中间事实 | 没有 `{committed_facts}`。事实进入同一张 facts 表后，会出现在后续图的 `{graph_yaml}` |
| `round4-fact/bootstrap_conclude.md` | 无。要求只返回一份已确认事实的 JSON | conclude 不注入 journal |

对应代码：`cairn/src/cairn/dispatcher/prompts/round4-fact/bootstrap.md` 第 25–28 行和第 46–48 行；`explore.md` 第 24–27 行；`reason.md` 第 41–44 行；`recovery/watch.py` 第 94–113 行；`recovery/fact_commit.py` 第 21–44 行；`recovery/runtime.py` 第 37–63 行；`server/routers/projects.py` 第 125–134 行；`server/models.py` 的 `Fact` 只有 `id` 和 `description`。

显式约束是「When you confirm a key intermediate fact」和示例里的 `the confirmed fact`。阶段完成 JSON 另有一条更强的约束：Goal 已确认才返回 `complete`，`fact.description` 必须是已确认结果。sidecar 文本写明它不是阶段返回值，也不会结束任务。`contracts.py` 的 `parse_json_output` 会跳过只含 `fact_commit` 的对象。解析器不检查证据、置信度或是否已验证，非空且不超过 4000 字即接受。

因此存在提示上的「确认之后再写」约束。不存在工具或调度器在验证完成前拒绝提交的限制。模型最后发不发这行，是模型选择。这三者里，提示约束和模型选择各占多少，轨迹不能拆开，记为 `unknown`。

## 和现有通道的重叠

| 通道 | kill 后还在 | 与 sidecar 的差别 |
|---|---|---|
| 阶段 Fact–Intent 图 | 阶段结束时写入的 fact 进入同一张 facts 表 | sidecar 成功后也写这张表，存储形状相同 |
| 工作区文件 | 容器工作区还在，恢复会话可以 `ls` | Fact-commit 不读、不写这些文件 |
| journal | 仅 A1/A3，最近 20 个 turn；conclude 不注入 | 保存对话和工具输出，不经过 facts 表 |

bootstrap 是唯一把 sidecar 事实单独放进提示的阶段。explore 和 reason 看到的是整张图。所以 sidecar 一旦入库，就和阶段 fact 使用同一份存储，没有单独的未验证层。

## Round4b 为什么没有 kill 前提交

matrix-lab-2 的四条 Fact-commit ON 轨迹里，kill 前解析到的 sidecar 是 0。仅有的 3 条出现在 kill 之后、验算已经完成的同一轮，没有后续 session。见 `docs/experiments/ROUND4B_SOFTWARE_FREEZE.md`。

Kill 发生在第 18 次工具执行，当时 bootstrap 仍在解包和寻找反编译器。这个窗口里 assistant 回合已经存在，解析器也开着，所以不是工具计数把提交功能关掉了。

| 原因 | 判定 |
|---|---|
| prompt 要求确认后再提交 | 提示里有这句话 |
| 模型在该窗口没有写出 sidecar | 轨迹里 kill 前计数为 0 |
| 工具或调度器禁止 kill 前提交 | 代码里没有这道门 |
| 提示约束和模型选择各占多少 | `unknown` |

## Mock 结果

测试是 `cairn/tests/test_fact_commit_v1_mock.py`。2026-10-09 在本机执行 `pytest cairn/tests/test_fact_commit_v1_mock.py`：4 passed。它驱动现有的 `RecoveryWatch`、`format_committed_facts` 和 `prepend_journal`，使用内存 facts 表。没有模型阅读下一份提示，所以 `actual adoption` 都是 `not tested`。

| 用例 | pre-kill commit | recovery visibility | actual adoption |
|---|---|---|---|
| 完成前提交「PYZ extracted count is 0」，随后第 2 次工具触发 kill | `f001` 在 kill 前写入 | 下一份 bootstrap 的 Committed facts 含这句 | `not tested` |
| 同一句话只写在 assistant 正文里 | 无 | Fact-commit 通道的下一份 bootstrap 不含这句 | `not tested` |
| 提交「unverified guess: magic 420d means Python 3.13」 | 写入 | 原句可见。记录只有 `id` 和 `description`，没有验证字段，也没有被改写成已验证事实 | `not tested` |
| 正文、sidecar、工作区字符串、阶段图字符串分开 | 只有 sidecar 入库 | A2 只看见 sidecar；A3 的 journal 能看见正文，facts 表仍空；A0 两条通道都空；工作区字符串和未并入表的阶段图字符串都不会出现 | `not tested` |

未验证事实没有被升级。它也没有被标成未验证，恢复时和普通 fact 同一形状。这是当前机制的可见性行为，不是一次模型采用。

## 实际局限

- 收益取决于模型在 kill 前主动写出 sidecar。Round4b 的 matrix-lab-2 没有发生这件事，恢复收益仍然测不到。
- 提示把提交说成确认后的事实，和「提前留下未验证中间结果」是两件不同的事。
- 入库后与阶段 fact 同形。错误描述会以同样方式出现在下一份 bootstrap 或后续图里。
- journal 和工作区已经分别保住对话尾部与文件。sidecar 在 Round4b 里没有提供这两条通道之外的 kill 前信息。
- Mock 不能外推到真实模型。

新增的 `cairn/tests/test_fact_commit_v1_mock.py` 和本报告都在 `software_identity()` 之外。它们使已冻结的 candidate 核对失败：`test_round4b_candidate_tree_matches_the_classified_worktree` 的未分类树外路径就是这两个文件，`test_round4b_software_manifest_rebuilds_the_frozen_identity` 的 `untracked` 列表也不再一致。这是预期结果。没有为了让这两项通过去改分类表或重写冻结清单。

## 建议

先修改触发语义，再决定后续实验是否保留这条通道。

维持现状会再跑一轮 kill 前仍然不提交的比较，恢复收益还是测不到。现在放弃独立通道，丢掉的是一条尚未被提前提交测过的管道；mock 说明管道在有提交时能把事实放进下一份 bootstrap。下一次若要测量，触发语义需要允许 kill 前的未验证中间事实，并且恢复时不能把它显示成和阶段 fact 一样的已确认事实。本文件到此停止，不实施这个修改。
