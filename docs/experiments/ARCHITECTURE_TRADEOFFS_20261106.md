# 架构取舍（2026-11-06）

现行代码以本文件为准。`LEDGER_V4_LITE.md` 仍描述依赖边，那篇已冻结，不再当作实现说明。本轮没有改历史运行目录，也没有改 Conclude 的条数和字段上限。

## 本轮删除

Dependency 不再是一种机制。

- 写入侧没有 `add_dependency` / `update_dependency`。模型如果仍写出 `add_dependency`，回执是 `unknown_op`。
- 删掉了只返回空列表的依赖函数，以及 Planner 视图里的 `indirect_candidates` 和对应的 “Indirect candidates” 提示行。
- 新回执、变更行和维护提交不再抄 `dependent` / `prerequisite`。
- 旧台账里的 `dependencies`、`forward_index`、`reverse_index`、`dependency_epoch`、`missing_edge_watch` 仍可被读入。下一次写入的是副本，这些键在副本上丢掉。读入的原对象和磁盘上的历史文件都不会被改写。

Reason / Planner 不再带着 `ledger_read_changes` 进入会话。

- 只省略 `--tools` 时，pi 0.73 的允许列表是未设置，扩展注册的工具会全部启用。容器钉的是 `@mariozechner/pi-coding-agent@0.73.0`。
- 这两个阶段现在传 `--no-tools`，并且不加载台账扩展。
- Reason 提示不再要求“工具不在列表里就去读台账文件”。Planner 提示写明这一轮没有工具。
- 同一条助手消息里如果既有工具调用又有文本，取出的是文本。工具调用本身不是模型失败。最终消息完全没有文本时，仍是 `no_model_output`：这个阶段没有可解析的回答。

省下的执行成本是 Reason / Planner 会话里那些无文本的工具轮。归档里 Reason 侧是 PPS off 59 次调用中的 35 次、Palo r2 12 次中的 8 次；Planner 侧是 7 次调用中的 4 次。每次大约 24 tokens，没有阶段产出。Explore 和 Bootstrap 仍保留 `ledger_read_changes`，它们的工作就是读文件和执行。

## 保留

- Hypothesis 的证据、Attempt、Next 版本，以及 `classify_target`。一次写入的义务只覆盖这条假设和它自己的当前 Next。
- 旧 change 行上如果还有 `dependent` / `prerequisite`，Advice 的相关性判断仍会把这两列当文本看。新写入不会再产生这两列。
- `source_next`。带这个字段的 Intent 按引用判断维护影响，不再靠描述词面。
- PhaseGate、Advice、Conclude 的有界合同。Conclude 的 short / full 对照仍是 n=1，而且 full 臂没有实际输出围栏，不能据此再改 Conclude。

## 还没解决

- Next 与 Intent 的文本回退还在。没有 `source_next` 的旧 Intent 仍靠描述点名和词交集。此前可唯一判定的比例大约四分之一。新 Intent 已经有显式引用，这一轮没有强制所有 Intent 都带上。
- Planner 与 Reason 的职责没有合并。有效输出配对仍只有历史上的 3 对，不够决定合并，也不够证明 Planner 这次调用值得保留。
- 闭环仍会为“刚写过的假设和它的当前 Next”另开 Planner 调用，未分类时最多重试 3 次。依赖边删掉之后，这条路径不再覆盖别的假设。
- Explore / Bootstrap 里的 `ledger_read_changes` 仍会占一轮模型调用。那是这两个阶段的读取工具，不是本轮要关的空转。

## 已执行：删除 recheck Turn（2026-11-07）

没有 pending 时，Planner 段直接使用原来的 free 段。`_recheck_turn` 和选择它的分支已删除。

保留 `classify_target`、`set_next_experiment`、Planner、Closure Obligations、PhaseGate，以及 Next 的 `next_revision` / `next_history`。有 pending 时仍是分类围栏。

`_next_unreviewed` 还被 gate off 的台账标签使用，用来把 Next 渲染成 “Last proposed experiment (not re-reviewed after finished attempts)”。这条判定留下。`explore.md`、`reason.md`、`bootstrap.md` 里的对应句子也留下。那是另一个删除候选。

依据是离线审查：这条 Turn 在 palo r2 和 killer 中没有出现。palo enforce 里 31 次请求来自 2 个 Explore 会话，没有写出 `set_next_experiment`，工具仍是在读已有脚本。调度器不读这个判定。

## 状态

已删除：

- Dependency 独立依赖图。`add_dependency` 的回执是 `unknown_op`。旧台账上的依赖键仍可被读入，下一次写入的副本丢掉这些键。
- `_recheck_turn`。没有 pending 时使用 free。

已简化：

- Reason / Planner 的工具通道。这两个阶段使用 `--no-tools`，不加载台账扩展。Explore / Bootstrap 仍保留 `ledger_read_changes`。
- Conclude 的短合同。`round5-shortjson` 的 Conclude 只渲染台账正文。`round5-ledger` 的完整 Conclude 还在。
- Planner 段的回合选择。只剩 classify 与 free。

保留：

- `classify_target`、`set_next_experiment`、Next 的 `next_revision` / `next_history`。
- Closure Obligations、PhaseGate、Advice、`source_next`。
- gate off 的未复核标签，以及 `explore.md`、`reason.md`、`bootstrap.md` 里的对应句子。`_next_unreviewed` 只为这个标签服务。
- 旧 Ledger 的读入。`validate_document` 接受带有依赖键和 `next_history` 的文档。

证据不足，待消融：

- 独立 Closure Planner 的模型调用。现有归档不能把它和 Worker 分类、提示词、义务创建分开。
- `gate off` 对 `enforce` 不是这个调用的单变量对照。两者同时改变注入、义务创建、裁定和 Turn。

## 实验记录

`apply_ledger` 使用 `round5.effective_prompt_group`。manifest 的 `prompts.prompt_group` 与 `load_dispatch` 写入的组相同。`hashes` 和 `template_sources` 是 `load_prompt` 最终读到的模板文件。台账正文和 Turn 指令不在这些哈希里；渲染后的请求仍在 `artifacts/proxy/*-request.json`。源码指纹和 `spec.budget` 仍写在 manifest 与 `resolved-spec.json` 里。不回写旧 run。

## 离线收益指标

不新增观测。材料是 `artifacts/hypothesis-ledger.json`、`artifacts/proxy-audit.jsonl` 与对应 request、`artifacts/sessions/**/*.jsonl`。`planner_maintenance_*` 只在设置了 `CAIRN_REVIEW_LOG` 时出现，默认归档里没有。

- 通道：`update_id` 不含 session 前缀的是 Planner；`session:slug` 是 Worker。
- 文本变化：按 `changes` 顺序重放 `set_next_experiment`。与当前 Next 相同的写入不增加 `next_revision`。`next_history` 增长才算改了文本。
- 工具消费：维护完成之后的 Explore bash/read 里，出现新 Next 有、旧 Next 没有的具体标记（地址、路径、脚本名）。Intent 描述里的同句只算文本采纳。
- 义务：只读 `obligations.status`。`closure_outcomes` 与 watch 的裁定次数分开，不把裁定次数当成义务条数。
- 调用成本：专用 Planner 请求同时含 `# Planner view` 和 `This turn classifies`，且不含 `# Task`。费用取 `proxy-audit` 的 usage。
- Fact 数和总调用数不单独作为收益。

## 重新启动 P1 需要的证据

本轮不跑 P1。要重新启动，需要一次还没发生过的窗口：`gate=enforce` 不变，PhaseGate、Reason、Advice 不变；一臂只调用现有 Planner，Worker 看到 free；另一臂不调用 Planner，义务保持 open，Worker 看到 classify。第一次终态 Attempt 出现在预算前 50%，并且维护写入之后还有一整轮 Explore。主证据是 Next 文本被改写，随后的工具命令执行了这条新 Next，并且义务在另一臂没有写入的情况下收完。192 次归档里，可分类证据出现在会话末尾（约第 144–159 次），阶段本身只再等了数秒，后面没有这一轮 Explore。
