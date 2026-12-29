# Ledger V4-Lite

> **冻结状态（2026-10-31）：V4-Lite：机制验证完成，性能收益未证实，功能开发冻结。**
> 保留当前实现；不再针对 PPS/Palo 做新的优化，也不新增 V4-Lite 功能。

在 `hypothesis-ledger-v3` 上加一层版本化 next、依赖边和闭环义务。schema 字符串
不变，仍是 `hypothesis-ledger-v3`。实验记录见
`LEDGER_V4_LITE_REPLAYS_20261021.md`。

设计约束（与 V3 的关系）：数据面全部增量，不重写 V3 写协议。假设状态不写入
Fact；FAILED attempt 不自动反证；前提状态变化不自动把下游标为失效。没有
Attempt dependents、没有自动状态传播、默认没有传递闭包。依赖表是唯一真相，
`forward_index` / `reverse_index` 只索引 active 边，可随时重建。

## 三种 gate

`v4lite_gate` 取 `off` / `shadow` / `enforce`，由 `LedgerSettings` 传入，
`prepare_turn_document` 在注入前落到文档的 `v4lite.gate`。

- `off`：注入原样返回文档，不 `ensure`，不建义务。写入也按运行配置的
  `v4lite_gate` 关闭：`apply_update` 不调用 `ensure` 或 `on_accepted`，
  V3 的假设、Attempt 和 Next 照常接受，`add_dependency` /
  `update_dependency` / `classify_target` 被拒绝。文档里已有的
  `v4lite.gate` 不是权威值，缺省字段也不会被写成 `shadow`。已存在的义务
  不自动删除。恢复轮 `render_recovery_prompt` 仍把 Result Closure v1
  附加段接在模板后面（既有测试锁定）。
- `shadow`：义务照常写入文档，供恢复轮读取；`apply_update` 不因未分类义务
  拒绝 V3 本来合法的操作。`finish_closure` 的 `blocking` 恒为假。
- `enforce`：同 shadow，但 `finish_closure` 在仍有 pending 时给
  `blocking=true`。

gate 打开时（shadow/enforce），恢复轮不再附加 Result Closure 附加段：
写入说明由 planner 按本回合状态选择（见下）。禁词硬门禁只作用于静态指令，
不扫台账动态内容。

## 数据面

- **next 版本化**：每条假设有 `next_revision` 和有界 `next_history`
  （上限 8）。`replace_next` 旧文本进历史、`next_revision` 前进。引用形如
  `hypothesisId/next@N`。`next_revision` 等运行时字段不得由写入方提供
  （`manual_runtime_field`）。迁移：`ensure` 把旧 next 字符串补成
  `next_revision=1`。
- **依赖边**：`add_dependency {id, dependent, prerequisite, relation}`。
  `dependent` 是假设 id 或 `hypothesisId/next@N`，`prerequisite` 只能是假设
  id，方向是 dependent requires prerequisite。同一条边重复创建是
  `duplicate_dependency`（用 `update_dependency` 改 `active`，需
  `observed_revision`）。`relation` 目前只接受 `requires`。
- **闭环义务**：`obligations` 表。触发来源：attempt 终态、next 替换、
  假设 status/scope 变化、依赖边激活（late）、`seed_focus`。每个 target 是
  一个 ref（假设行或 next 行），state 是 pending/resolved。开放义务同时只有
  一条；`finish_closure` 收尾时重算 `watch_hypotheses` 的直接依赖者并补成
  pending。pending 未清且重试达到 `retry_limit`（默认 3）时义务转
  `unresolved`，不回滚已接受的写入。

## 分类矩阵

`classify_target {closure_id, ref, classification}` 在 pending 检查之后、
配对检查之前判定 target 类型（`parse_ref`：带 revision 即 next 行）：

| ref 类型 | 允许的 classification | 其他一律 `classification_target_mismatch` |
|---|---|---|
| `id/next@N` | `replace_next` | `unaffected` / `provisional_status` / `scope_unchanged` 都拒绝 |
| 假设行 | `provisional_status` / `scope_unchanged` / `unaffected` | `replace_next` 拒绝 |

配对规则：`replace_next` 需要同包的 `set_next_experiment`（附带
`observed_replace_revision` 和当前 next 文本；重述当前 next 文本合法，保持
方向）；`provisional_status` 需要已存在的 `attempt_id` 加同包
`update_hypothesis`；`scope_unchanged` 需要非空 `scope_key`。配对写入没被
接受时，分类回执被改写为 `classification_requires_op`，target 不动。同一包
里新建的 ref 不能同包分类（`unknown_obligation_target`）。

## Late obligation 与收尾

`add_dependency` 或重新激活边被接受，且前提假设已有 attempt 或证据
（`_has_historical_result`）时，单独把 dependent ref 加进开放义务，
`via=late`，不区分前提是 REFUTED 还是 SUPPORTED。`seed_focus` 把 focus 假设、
它的当前 next 和直接依赖者加为 `via=focus`。同回合新建的义务要到下一次
注入才被 watch 判定。

## 回合写策略（一次只有一套）

模型可见的写入说明由 `render_planner_section` 按互斥的运行时状态选择，
不再叠加：

1. **classify**：有开放义务且有 pending target。本回合必须在一个
   ```ledger 围栏里分类每个 Pending ref；`no ledger update` 不能收尾。
   围栏示例按 ref 类型给出可抄写的操作，`update_id` 占位是 `<new-slug>`。
2. **recheck**：没有 pending，但有假设的 next 在终态 attempt 之后没被
   重提（`_next_unreviewed`）。本回合一条围栏给出假设判定和
   `set_next_experiment`；方向不变时重述当前 next 文本。
3. **free**：无开放义务且无未复核 next。空回复合法。给一条通用
   `add_dependency` 示例；本回合不要求建边。

优先级 pending > unreviewed > free。`_PLANNER_CONTRACT` 只保留视图头和
「不要写 Fact / 不要虚构 Attempt」；旧的「覆盖早先说明」段落已删。A 规则
文件（`prompts/A-ledger-v3.md`）里「更新是可选」保留不动；选中的 Turn 段
不点名否定它。op 词典（CAS、frozen transitions、照抄已存 id）仍在阶段
规则里。

## Citation 回执

`QUALIFIED_UPDATE_ID_RE` 是 `session:slug`，`IDENTIFIER_RE` 是
`^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`。

- 新 id（`add_hypothesis`、`add_dependency` 的 id、attempt id）按
  session 前缀存储。
- 已限定 id 照抄不二次前缀。裸 slug 只在本 session 名下已存在该行时解析为
  `session:slug`；否则拒绝，回执引用模型提交的原文（如 `h1/next@1`），不是
  自动补全后的 `v4replay:h1`。唯一短后缀不自动补全（palo 有两条 `h1`）。
- `add_dependency` 缺 id 在分配前就拒绝：「add_dependency 的 id 必须是新的
  短 slug」。

## 恢复轮

任一回执被拒才触发，最多一次，无第三轮。恢复提示包含回执、上一个
`update_id`（不得复用）和按新状态重新渲染的 planner 段（策略重新选择）。
不附加 Result Closure 附加段。已接受的 op 保留。

## 代码与测试

- `cairn/src/cairn/dispatcher/ledger/v4lite.py`：数据面、分类提交、义务、
  收尾、planner view、metrics。
- `cairn/src/cairn/dispatcher/ledger/document.py`：`_scope_op` 接收文档，
  引用解析走 `_cite_hypothesis` / `_scope_ref`。
- `cairn/src/cairn/dispatcher/ledger/prompt.py`：三段 Turn 策略、
  `_fence_shape`、planner 注入。
- `cairn/src/cairn/dispatcher/recovery/runtime.py`：gate 打开时不附加
  Result Closure 附加段。
- 测试：`cairn/tests/test_ledger_v4lite.py`（含裸 slug 拒收原文、同 session
  裸 slug 引用、prompt 视图断言）、`cairn/tests/test_result_closure_prompt.py`
  的 `test_open_v4_gate_skips_the_stacked_addon`。

本地测试命令（未调付费 API）：

```
$env:PYTHONUTF8=1; $env:PYTHONPATH="D:\cairn-research\research_workspace\cairn\cairn\src"
py -3.12 -m pytest cairn/tests/test_ledger_v4lite.py cairn/tests/test_result_closure_prompt.py
```

## 已知未处理（不做拟合）

- 假设行 `unaffected` 无证据也能完成该 target。
- `provisional_status` 容易误发（缺 attempt_id、缺 update_hypothesis、
  OPEN→OPEN 是 `illegal_transition`）；错误可读，不加特判。
- `cross_score` 的「next 文本必须变化」与重述 next 的合法性不一致；仅测量，
  不作为成功判据。
- 金标边是一份人工故事；模型多出的边（如 i_got_id 的
  `i005-path-sweep → abs-read-live`）不反向修改金标。

## 2026-10-30 校验器修订

`run-20261029-44b0153f1a8c`（PPS s43，`v4lite_gate=enforce`）执行已经结束，
384 次调用耗尽。协议校验只因
`manifest.hypothesis_ledger.settings` 不认识 `result_closure` 而失败，
活动证据停在 `EXECUTION_COMPLETE`，没有重新跑。

修订只加在 `schemas/run-v2/run-manifest.schema.json`：`settings` 允许可选的
`result_closure`，取值 `off` 或 `v1`。缺这个字段的旧 manifest 仍然合法。
没有改该 run 的 manifest、账本、事件或其他历史字节。重新校验通过后，
只覆写该 run 自己的 `validation.json`，再按既有 finalize / archive 路径
归档到 `runs/pps-s43-gate-pair/enforce`。

同日核对：`apply_update` 在应用已接受操作前无条件调用 `v4lite.ensure`，
`on_accepted` 也不看 gate。因此 dispatch 为 `off` 时，Worker 的
`register_attempt` 仍会打开义务。`run-20261029-89af671dc896` 留下的
1 条 open 义务、26 个 pending 目标来自这次运行自身的 attempt 写入，
不是旧状态残留。文档里的 `v4lite.gate` 因 `ensure` 默认写成 `shadow`。
这与上面「`off` 不建义务」的设计不一致；本次只记录，不改调度语义。

## 2026-10-31 阶段收尾与定向回归

本阶段只做测试兼容性修复与定向回归，未改调度架构、Reason Prompt 或协议校验。

### PPS/Palo gate off/enforce

- PPS s43 与 Palo s43 的 off/enforce 对照都已执行；四臂终局均为 UNSOLVED，
  终止原因都是 `llm_calls_budget_exhausted`。维护输出进入后续 Intent 文本的
  链路已在 `LEDGER_PHASE_ATTRIBUTION_20261026.md` 中核对（palo i004/i005
  直接采用维护后的 next），但没有任何一臂证明整体探索收益或解题率改善。
- 两题 off/enforce 的账本与 Token 口径：

  | task | gate | llm_calls | input tokens | output tokens | facts | ledger bytes | ops 接受/拒绝 |
  |---|---|---|---|---|---|---|---|
  | pps | off | 384 | 7,833,105 | 94,540 | 43 | 115,684 | 70 / 2 |
  | pps | enforce | 384 | 8,213,410 | 118,836 | 22 | 130,282 | 80 / 13 |
  | palo | off | 384 | 12,870,650 | 97,606 | 9 | 37,811 | 20 / 2 |
  | palo | enforce | 384 | 14,409,587 | 93,426 | 5 | 53,410 | 27 / 1 |

  两题同向：enforce 的账本更大、Fact 更少。PPS 的 output tokens 高约 26%、
  Fact 从 43 降到 22；Palo 的 input tokens 高约 12%、Fact 从 9 降到 5。
  Token 增加按同一价格表直接抬高费用；Fact 条数不等于有效证据质量。
- enforce 的收尾义务确实被触发：PPS 14 次裁定（5 complete / 9 incomplete），
  Palo 6 次（2 complete / 4 incomplete）；但没有转化为新的有效事实或解出题目。
- 数据位置：PPS enforce 的 `run-20261029-44b0153f1a8c` 仍在 WSL
  `~/cairn-runtime/active-runs/`，状态为 `EXECUTION_COMPLETE`、archive pending；
  `runs/pps-s43-gate-pair/enforce` 尚不存在，其 `validation.json` 仍记录
  `result_closure` schema 修订前的错误。上表数值直接取自该运行目录；本轮未
  复核或移动历史工件。

### Conclude 失败归因（只归因，未改合同）

Conclude 失败主要集中在两处，而不是模型「不会收尾」：

- 模型侧单次输出上限仍是 2048 completion tokens。终局 JSON 与 Ledger 围栏
  在同一回合输出，长台账或长说明把预算吃满后，终局 JSON 被截断，
  phase parser 只能看到不完整对象或只剩围栏。
- 输出顺序上，Ledger 围栏先于终局 JSON 出现；截断时先丢的是最后的终局
  JSON，于是出现「围栏被接受、completion 缺失」的组合。

本阶段没有修改 Prompt、parser 或合同校验，也没有把失败样本改写成通过。
下一阶段若要动，应优先减少低价值结构化写入和 Conclude 的输出负担，而不是
继续增加 V4-Lite 功能。

### 已修复并验证的边界

- **容器读取截断**：`ContainerManager.read_bytes` 要求 `#END` 结束哨兵并
  `base64.b64decode(validate=True)`；缺哨兵或混入 stderr 时抛
  `ContainerReadError`。`ContainerLedger` 读取时异常直接向上抛，
  `ledger_update` 收敛为 `store_failure` / `ContainerReadError`，不调用
  `move_file` 或重写台账，因此不会误触发 quarantine。
  验证：`cairn/scripts/_tmp_readbytes.py` 输出 `read_bytes boundary ok`；
  另用内存 manager 复现截断，确认无 quarantine 写入。
- **源码身份与 dirty 快照**：`source_identity()` 对实际工作树字节做指纹，
  `source-identity.json` 始终写入；dirty run 在 dispatcher 启动前写
  `source-snapshot.tar.gz`。mock 集成运行实测 `dirty=true`、353 个文件、
  快照 451,875 字节，manifest 的 `source_dirty=true`。
- **Closure 统计**：最终 manifest 的 `closures` 从归档台账按唯一
  `closure_id` 统计（complete/unresolved/open），`closure_judgments` 单独
  按裁定事件计数；同一 closure 被多个 session 反复裁定时，两者不再混算。
  `test_round5_campaign.py::test_closure_counts_separate_obligations_from_judgment_attempts`
  通过。

### 本轮测试修复

- `cairn/tests/test_ledger_v3.py` 的 `Broken.submit` 补齐
  `session_id` / `v4lite_gate` 参数，保留原 `OSError` 传播断言。
- `experiments/recording/observer.py` 与 mock driver 改为用
  `JSONDecoder.raw_decode` 解析 Prompt 的前导 JSON，允许 Reason Prompt 后
  附加 Intent Review 文本；Reason Prompt 本身未改。

### 回归结果与遗留

- `test_ledger_capture_leniency.py` 14 passed；`test_ledger_v3.py` 11 passed；
  `test_ledger_v4lite.py` 31 passed。
- `test_runner_integration.py` 13 passed（WSL，约 580 秒），不再产生
  `capture_error`；`test_round5_campaign.py` 15 passed；
  `test_recording.py` 5 passed + 6 subtests。
- `test_round4b_candidate.py` 2 failed：冻结的 candidate/software manifest
  与当前 dirty 工作树不一致（含本轮之外的 `budget/pricing.py` 等改动），
  与本轮测试兼容性修改无关，未扩大修复范围。
- 遗留：Conclude 的 2048 输出上限与围栏/终局 JSON 顺序仍未处理；下一阶段
  优先评估降低低价值结构化写入和 Conclude 输出负担，不继续增加 V4-Lite
  功能。

### 阶段冻结

- **V4-Lite：机制验证完成，性能收益未证实，功能开发冻结。**
- 保留当前实现与既有测试，不再针对 PPS/Palo 做新的优化，不新增 gate、
  义务类型或写入策略。后续只记录运行观察和必要的缺陷修复；重新打开功能
  开发需要新的阶段决议，不在本阶段内追加。

## 2026-11-01 冻结后审计：Conclude 输出预算（只读）

只使用已归档的 PPS/Palo gate 对照轨迹，未改代码。目标是在不增加模型调用、
不提高 2048 completion-token 上限的前提下，判断哪些 Conclude 输出没有新增
信息。

### 4.0 vs 1.83 是批次大小，不是输出总量

| arm | Conclude 调用 | 共享算子 | 共享/调用 | 围栏字符中位 | 2048 截断 | 输出 tokens |
|---|---|---|---|---|---|---|
| pps off | 40 | 73 | 1.83 | 1,464 | 0 / 40 | 35,635 |
| pps enforce | 21 | 84 | 4.00 | 3,351 | 5 / 21 | 32,686 |
| palo off | 7 | 26 | 3.71 | 3,357 | 3 / 7 | 11,833 |
| palo enforce | 6 | 23 | 3.83 | 3,743 | 5 / 6 | 11,947 |

PPS enforce 的共享算子比 off 多约 15%，但 Conclude 输出 token 反而少约 8%：
enforce 把更多写入压进更少的 Conclude，单次围栏中位长度约为 off 的 2.3 倍，
截断次数从 0 升到 5。**因此优化目标不是把 4.0 压到 1.83，而是把长尾单次
输出压回 2048 以内。**

### 截断是最大的硬浪费

| arm | 坏围栏块 | 坏围栏内算子 | 坏围栏字符 | 坏围栏 tokens | 占输出 |
|---|---|---|---|---|---|
| pps off | 1 | 2 | 1,604 | 484 | 1.4% |
| pps enforce | 2 | 21 | 11,670 | 3,457 | 10.6% |
| palo off | 1 | 6 | 5,876 | 2,045 | 17.3% |
| palo enforce | 1 | 3 | 3,246 | 1,152 | 9.6% |

坏围栏包括未闭合围栏和截断到无法 JSON 解析的围栏；这些字节没有进入台账，
也没有终局 JSON。PPS enforce 最长的一次 Conclude 有 15 个算子、6,759 字符
围栏，`finish=length`，尾部 3 个 `register_attempt` 和终局 JSON 都被截掉。

### 算子层面的信息价值

PPS enforce 的 86 个可解析算子：

| 类型 | 数量 | 其中低价值/未落账 | 说明 |
|---|---|---|---|
| `register_attempt` | 51 | 4 未落账；0 个同 id 重复 | 47 条新 attempt；32 条所在载荷没有 Next/假设更新 |
| `set_next_experiment` | 7 | 1 未落账；0 条复述已完成实验 | 6 条是新方向 |
| `classify_target` | 16 | 5 条同 closure 重复 | 11 个不同 `(closure_id, ref)` 对；另有 6 条在坏围栏里 |
| `add_hypothesis` | 5 | 1 未落账 | 4 条新假设 |
| `update_hypothesis` | 6 | 0 | 接受 |
| `add_dependency` | 1 | 1 拒绝 | self dependency |

- **重复登记已有 Attempt 不是主要问题。** 可解析载荷里没有同一 attempt id
  的重复登记；4 条 attempt 完全没有进入最终台账（零价值）。真正的重复表现
  是同一 hypothesis 下的方法家族：PPS enforce 的 h1 有 30 条 attempt，其中
  约 21 条是 option 4/procfs/filter 读取家族；PPS off 的 src-leak 有 25 条。
  它们是不同路径的变体，不全是重复，但边际信息量低。
- **新 attempt 大多没有被后续决策引用，而且在 enforce 下不一定可见。** 47 条
  新 attempt 中，32 条所在载荷没有同包的 Next/假设更新；按最终
  next/evidence/intent 文本核对，只有 4 条被直接引用。更关键的是注入面：
  gate=off 的 `render_ledger_section` 会列出全部 attempt；gate=enforce 的
  `render_planner_section` 索引不含 attempt，Detail 只展开当前开放 Closure
  涉及的假设，并且只显示前 12 条 attempt。未被引用的 attempt 在 enforce 下
  默认不进入后续 Worker 上下文，只有显式读台账或新的 Closure 打开时才可能
  被看到。引用是保守代理，未被引用不等于无预防价值，但说明其默认可见性很低。
- **Next 整条复述很少。** PPS enforce 7 条 Next 中 6 条是新方向，0 条复述
  已完成实验；Palo enforce 有 1 条复述当前 Next。可压缩的是 Next 前半段的
  证据回顾，不是整条 Update。
- **Closure 分类确实需要，但重复要按 closure 判定。** PPS enforce 可解析的
  16 条 classify 中，有 11 个不同 `(closure_id, ref)` 对；5 条是同 closure 的
  重复分类；另外 4 条是同一 ref 出现在不同 closure，属于新义务，不能算重复。
  另有 6 条 classify 在坏围栏里。Palo enforce 的 4 条 classify 都是首次分类。

### 低信息量 Tokens 的量级

| arm | 硬浪费（坏围栏 + 未落账 + 重复分类） | 占输出 |
|---|---|---|
| pps off | 484 | 1.4% |
| pps enforce | 5,261 | 16.1% |
| palo off | 2,045 | 17.3% |
| palo enforce | 1,291 | 10.8% |

PPS enforce 的 5,261 由 3,457（坏围栏）+ 1,505（4 attempt + 1 Next + 1
假设未落账）+ 235（5 条同 closure 的重复 classify）+ 64（拒绝的 dependency）
组成。三组集合互斥：坏围栏的 21 个算子不在 86 个可解析算子内；未落账的 6 个
算子与重复 classify 是不同 op；Token 按各自块的字符占比分摊，不重复相加。
PPS off 另有 10 次无围栏调用、5,542 tokens；无围栏不一定是浪费，单列。

若把“新 attempt 但最终未被引用”也计入，PPS enforce 的低信息量上限约
52%，PPS off 约 35%；这是上限，不是已证实浪费。

### 应该先减少什么

1. **长尾 Conclude 的围栏长度**：先处理 11–15 算子、5,000+ 字符的批次；
   目标是让围栏加终局 JSON 落在 2048 内，而不是增加调用或提高上限。
2. **纯记录型 attempt**：32/51 条所在载荷没有 Next/假设更新；优先保留
   改变方向或结论的 attempt，同家族变体合并为一条。
3. **重复 classify_target**：同一 `(closure_id, ref)` 在同一阶段只分类一次；
   PPS enforce 可去掉 5 条同 closure 重复，约 235 tokens。不同 closure 对同一
   ref 的再次分类是新义务，不能合并。
4. **attempt 字段长度**：method/result/evidence 平均合计约 700 字符/条；
   压缩 evidence、只留一条关键引用，可释放 attempt 的主要 token 占用。
5. **Next 的证据回顾前缀**：保留新方向，删除已完成实验的复述；不要删除
   Next 本身。

本轮只完成归因，未改 Prompt、parser、schema 或调用次数。

## 2026-11-01 协议体系审查（只读）

### 输出合同数量

Conclude 在 `round5-ledger` 下同时受 **两套独立解析器 + 一套条件策略** 约束：

| 层 | 产物 | 解析 / 消费者 | 独立性 |
|---|---|---|---|
| 阶段 JSON | `{accepted, data:{description}}` 或裸 `{description}` | `parse_json_output` → `validate_explore_payload` → `write_conclude_result` → Fact | 独立解析，决定 Intent 是否 conclude |
| Ledger 载荷 | Ledger 围栏里的 `{update_id, ops}`，1–32 个 op | `iter_ledger_payloads` → `LedgerWatch` → `apply_update` | 独立解析，在 `message_end` 提交，不依赖阶段 JSON |
| Turn/Closure 策略 | 顶层指令：classify / recheck / free；或 gate off 的 Result Closure v1 | `render_planner_section` / `closure_addon` 注入 | 不是解析器，但约束 Ledger 载荷内容 |

`ledger_update` 工具调用是解析器接受的旁路通道，但当前 prompt 不把它当作可调用工具；
`review` 围栏只属于 Reason；`fact_commit` 只属于 `round4-fact` recovery。因此实际是
**2 个解析器、3 个必须同时满足的语义合同**，不是 3 个解析器。

### 信息重复

- **终局 JSON 与 Attempt 结果/证据**：同一个结论同时出现在 `description`、
  `register_attempt.result`、`register_attempt.evidence`。PPS enforce 的 17 份
  description 共 30,530 字符（≈7,632 tokens，占 Conclude 输出 23%），平均
  1,796 字符；与同次 attempt 文本的词覆盖率为 29%–38%。Fact 消费者需要
  description，不能删除，但当前规模是完整报告，不是增量事实。
- **Next 与 Intent**：Conclude 不写 Intent；Reason 读 Ledger 后写 Intent。
  这是跨阶段重复，不是 Conclude 内部重复。scheduler 只 claim Intent，所以
  Intent 不能由 Ledger 替代；但方向文本可以由 Next 派生，不必由模型再创作。
- **Planner-Closer 与 Conclude 的 classify**：两者都能写 `classify_target`。
  Ledger 历史里能看到 Planner 侧 `c6-classify-all-pending-refs` 与 Conclude
  会话都分类过同一批 ref。同一 `(closure_id, ref)` 在 Conclude 内部重复 5 次；
  同一 ref 出现在不同 closure 的 4 次不是重复，属于新义务。
- **证据的三层存放**：attempt.result/evidence、hypothesis.supporting/contradicting
  evidence、Fact description。三者由不同消费者读取，parser 不做自动传播；模型
  若要在 hypothesis 层留证据，只能重写一次。结构上需要分层，但完整引文不必在
  三层都重复。

### 职责重叠

- **必须由 Conclude 完成**：终局 JSON（否则 Intent 不 conclude、不产生 Fact）；
  本次会话 concrete experiment 的 attempt 登记（其他阶段没有 session 结果）。
- **可由 Planner/下一阶段承担**：Closure 分类（Planner-Closer 在阶段末尾有同样
  能力）；hypothesis 判断与 Next recheck（Result Closure v1 明确说 Conclude
  不做，交给下一个 working session）。
- **gate off/on 职责不一致**：gate off 的 Result Closure v1 要求 Conclude
  “只登记 attempt，不更新 hypothesis、不 recheck Next”；gate on 的 Planner
  recheck 段却要求 Conclude 在同一围栏里判断 hypothesis 并 `set_next_experiment`。
  同一阶段因 gate 不同承担不同职责，这是职责重叠的直接来源。
- **长 description**：Fact 只需要增量结论；把完整实验报告塞进 description 是
  历史写法，不是协议强制。

### 失败耦合

Ledger 与阶段 JSON 没有共同事务；`LedgerWatch` 在 `message_end` 独立提交 fence，
`explore.py` 之后才解析终局 JSON。实际组合：

| Ledger fence | 终局 JSON | 结果 |
|---|---|---|
| 完整 | 截断/缺失 | Ledger 已提交；任务 failed；scheduler 重派整个 explore（i006，重跑 120s）；或被 Intent Review supersede（i021） |
| 未闭合 | 在 fence 之前且完整 | JSON 成功、任务 conclude；该 fence 整块丢失，不重试（i008，6 个 register_attempt 未应用） |
| 未闭合 | 缺失或在 fence 之后 | 两者都丢；任务 failed，重派整个 explore（seq 219，15 个 op + JSON 被截） |
| 完整 | 完整 | 两者都成功 |

- **不是整包原子**：每个 fence 独立提交；同一个合法 fence 内按 op 独立判定，
  已接受 op 写入同一个 revision，被拒 op 不影响其他 op。真正的整包拒绝只发生在
  payload 级错误（`malformed_payload`、`duplicate_update_id`、ops 不是 1–32 个）。
  非预期的 `apply_update` 异常会使整个 payload 的写入丢失（`store_failure`），
  不会自动重试。
- **没有 Conclude 级重试**：`_try_conclude_fallback` 是一次性的同 session
  conclude；它失败后任务返回 failed，scheduler 按 failure policy 重派整个
  explore（新 session、完整 timeout、最多 3 次）。i006 第一次 explore 120s
  超时 → conclude 解析失败 → 重派 → 第二次完整 explore 120s 后才成功。
- **重试会重做探索**：新 session 从 prompt 重新开始，没有工具状态续传；已提交的
  Ledger attempt 可能出现在下一次注入里，但工具动作不会跳过。若第一次 fence 丢了，
  连这条记忆也没有。
- **新 session 的 update_id 前缀不同**：`scope_update_payload` 用 session id 前缀，
  跨 session 重试不会因 slug 相同触发 `duplicate_update_id`；同一 session 内复用
  slug 会整包拒绝。

本轮只读审查，未改上述任何合同或原子性边界。

## 2026-11-01 输出解析隔离（缺陷修复）

未改 schema、Prompt、调度器或调用次数；只改阶段结果的提取边界和 Ledger 失败
的可观测统计。

- `output_parser` 按结构隔离 Ledger，而不是从第一个未闭合围栏截到末尾：
  - 围栏后的第一个 JSON 如果是完整 `{"update_id","ops"}`，只排除这个对象和
    紧随的裸闭合围栏，之后继续找终局 JSON；
  - 载荷不完整但有闭合围栏：排除整个围栏；
  - 载荷不完整且没有闭合围栏：无法区分“载荷内部”和“载荷之后的答案”，
    跳过到文本末尾。宁可不返回答案，也不把载荷内部碰巧像
    `accepted/data/description` 的对象识别成阶段结果。
  - 因此嵌套 JSON、转义引号、字符串里的大括号都随完整载荷一起被排除；
    `test_fake_stage_json_inside_unterminated_ledger_is_skipped` 和
    `test_truncated_ledger_with_fake_stage_does_not_return_fake` 锁定这两种情况。
- `parse_json_output` 只接受阶段形状（`accepted`/`data` 包装，或
  `description`/`fact`/`complete`/`intents` 裸对象），并优先取最后一个
  wrapper；普通解释文本里的 JSON 示例不会覆盖真正的终局 JSON。
- `LedgerWatch` 对 malformed fence 仍只记回执，`failure` 保持 `None`；终局
  JSON 由 `parse_json_output` 独立解析。合法 Ledger fence 在 `message_end`
  先提交，不因终局 JSON 失败而回滚。
- 新增可观测统计：`stats["malformed_blocks"]`、`stats["payload_rejections"]`。
  payload 级拒绝会写 `LOG.warning` 和 `ledger_payload_rejected` 观测事件；
  这些数值会进入 manifest 的 `watch_totals`。`store_failures` 继续只表示
  存储/写盘异常。malformed receipt 写入 `parser_receipts`；达到既有 64 条
  上限时优先保留 payload 级拒绝，普通 op 回执先被淘汰，因此后续正常写入
  不会把 malformed 证据挤出台账。
- 用 Palo/PPS 四臂历史 Conclude 原始输出比较新旧解析器：74 个调用全部一致
  （`same=74, diff=0, old_only=0, new_only=0`），历史数据上没有新增误识别。
- 新增确定性测试（`test_ledger_capture_leniency.py`）：
  - 未闭合围栏之后的裸 JSON 和 `json` 代码围栏都能被解析；
  - 未闭合载荷内部的 fake stage、嵌套/转义 JSON 被跳过；
  - Ledger 失败 + JSON 成功：`watch.failure is None`、台账无写入、JSON 成功；
  - JSON 失败 + Ledger 成功：attempt 已提交且保持，解析器单独抛错；
  - 合法与 malformed 多个 Ledger 块交错时互不影响；
  - malformed/duplicate payload 计数正确，receipt 保留。
- `test_worker_tasks.py::test_explore_terminal_json_survives_malformed_ledger_fence`
  覆盖任务层：未闭合 Ledger 围栏 + 合法终局 JSON 返回 `success`，不触发
  conclude fallback。
- 边界：真正的终局 JSON 缺失/非法仍走现有 failure policy；本轮没有新增
  conclude-only 重试，也没有改 scheduler。Ledger-only 失败不再导致完整
  Explore 重跑，因为 JSON 可以独立成功且 `watch.failure` 仍为 `None`。

## 2026-11-01 Conclude fallback 分类、截断识别与 Fact 幂等

- `_try_conclude_fallback` 不再把 fallback 失败统一返回裸 `failed`：
  - 进程超时 → `failed:upstream_timeout`；
  - 非零退出且 stderr 命中预算/超时/断连/Provider 标记 → 对应
    `budget_exhausted` / `upstream_timeout` / `client_disconnected` /
    `provider_error`；
  - JSON 解析失败 → `failed:contract_invalid`；
  - 解析失败且 Pi 最后一条 assistant 的 `stopReason=length` →
    `failed:output_truncated`。
- `PiDriver.output_truncated` 读取 Pi session JSONL 的 `stopReason`；该类别
  目前并入 `FORMAT_RETRY_CLASSES`，做有界重试。它仍会重派整个 Explore；
  conclude-only 重试尚未实现。
- `write_conclude_result` 对 403/409 增加幂等处理：读取 Project 后，如果该
  Intent 已有 `to_fact_id` 和 `concluded_at`，返回已有 Fact 的 success，不
  再 release/报失败。409 但 Intent 仍 open（被其他 worker 持有、已 superseded）
  仍按失败处理。
- 测试覆盖：timeout/contract/truncated/budget 分类；`PiDriver` 的
  `stopReason=length`；已 conclude 的 409 返回 success；被其他 worker 持有的
  409 仍失败。没有改 schema、Prompt 或调用次数。

## 2026-11-01 Conclude-only retry、137 分类与结算预算

第一版实现限定在同一个 `run_explore_task` 内，不跨任务恢复。

- **137**：只有 `timed_out=True` 的 137 是上游超时；`timed_out=False` 的 137
  是外部 SIGKILL，归为 `settlement_unavailable`，不再伪装成
  `upstream_timeout`。
- **settlement_unavailable**：没有 session/conclude 能力、heartbeat 已丢失、
  项目 inactive 时使用；与 `contract_invalid` 分开，不进入完整 Explore 重试。
- **Fact 409/403 幂等**：只有 Intent 已有 `to_fact_id`、`concluded_at`，并且
  该 Fact 真实存在于当前 `project.facts` 时才返回 success；Fact 缺失时仍失败
  并 release。
- **Conclude-only retry**：execute 失败后的 fallback 最多两次 settlement 调用：
  - attempt 0：现有 `explore_conclude.md`；
  - attempt 1：同一 session、同一容器、JSON-only 修复 prompt，30 秒独立超时；
  - 第二次不启动 Ledger watch，不提交 fence；
  - 最终失败记录 `settlement_failure` 事件（intent/session/attempts/failure
    classes/ledger revision），release，返回 `failed:settlement_failure`。
- **同 phase 防止重新领取**：`settlement_failure`、`settlement_unavailable`、
  `output_truncated`、`provider_auth_failed` 进入 no-retry 熔断；同一 phase 的
  `_claimable_explore_intents` 不再选中该 Intent。
- **工具禁用**：`PiDriver.build_conclude` 不再传 `--tools`，conclude/retry 期间
  不执行工具。
- **预算预留**：`RequestLedger` 支持 `settlement_reserve_per_worker` 和
  `settlement_workers`。每个 worker 预留 2 次结算调用；Explore 的
  `llm_calls` 上限先减去全部未用预留。结算请求按 prompt 识别为 settlement
  桶，只能使用本 worker 的预留，不能占用其他 worker 的额度。未配置预留的旧
  run 退回普通 bucket，保持兼容。
- **历史回放**：`cairn/tests/fixtures/conclude_archive/` 保存 PPS i021 与 Palo
  截断的 `turn_end` 事件；测试验证 `stopReason=length` 被识别且不产生 JSON。
- 测试覆盖：137 两种 timed_out；settlement_unavailable；Fact 缺失；同 session
  两次调用；JSON-only 重试；第二次不开 Ledger；settlement_failure 事件与
  no-reclaim；Provider auth no-retry；两个 worker 各 2 次预留。

边界：仍不支持跨任务恢复 archived session；预算预留按配置 worker 数静态
计算（不是运行时活跃数），因此可能保守多留；token/cost 只按全局 ledger 检查，
没有单独的结算 token/cost 预留。本轮未改 schema 或模型调用总数上限。
