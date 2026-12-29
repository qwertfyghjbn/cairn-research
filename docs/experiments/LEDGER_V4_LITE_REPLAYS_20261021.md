# Ledger V4-Lite 实验记录（2026-10-21，实验 B + 策略回放 + 首次正式运行）

状态：三组实验已完成。正式模型均为 api.deepseek.com `deepseek-flash`（thinking
disabled）。设计见 `LEDGER_V4_LITE.md`。正式归档未改；不计入主分析。

- 实验目录：`runs/closure-v4lite-replay-v1/`（`run_replay.py` 与 work 目录）
- 上游文档：`LEDGER_V3_RESULT_CLOSURE_REPLAYS_20261020.md`（10-20 三组回放）
- 正式运行：WSL `~/cairn-runtime/active-runs/run-20261021-98024db18a6d`
  （延迟归档，`runs/v4lite-igotid-1` 未落盘）

## 一、实验 B：无注入边、shadow、观察模型自发建边

### 设置

四份 batch6 台账副本（i_got_id rev 6、palo rev 4、historypeats rev 2、killer
rev 3），不注入边，不 `seed_focus`，gate shadow。提示 = wrapper（一条围栏、
无 shell、不强制 noop）+ `A-ledger-v3.md` + 实验段 `_B_TASK`（覆盖句 +
`add_dependency` 示例含 `id`）。第一轮 `work-b` 暴露三层失败；修复后重跑进
`work-b2`。

### work-b → work-b2 的修复

1. 「空回复合法」与强制写入同一回合冲突 → 覆盖句只进 B 实验段。
2. DeepSeek 把工具调用 markup 发成 DSML 文本，不是 ```ledger 围栏 →
   fence-only 句。
3. `add_dependency` 缺 `id`，`_allocate_id` 前缀化 None 报
   `invalid_identifier` → 缺 id 在分配前拒绝，错误文本改为
   「add_dependency 的 id 必须是新的短 slug」。

### work-b2 结果

金标命中（精确到 `…/next@N` 的 stored 边）：0/7。

- i_got_id：存了假设级的 `filepl-flag-by-abs-path requires abs-read-live`
  （方向对、粒度粗）；`filepl-arbitrary-read` 挂错前提；多出
  `i005-path-sweep → abs-read-live`（该行索引 next 文本本身引用
  abs-read-live）。
- palo：第一包裸 `i005-h2/next@1` 被旧逻辑补成 `v4replay:i005-h2` 才报
  unknown_hypothesis；恢复轮存了假设级 `i005-h2 requires h1`（focus h1）。
- historypeats：存了 `h2 requires h3`（金标之一，假设级）。
- killer：存了 `02a-digitstream requires goal-artifact-analysis`，不是金标
  边 `two-block-shared-structure/next@1 → 02a-digitstream`。

### 结论

- 模型能发出合法 `add_dependency`（三层失败修复后 8 包都有围栏）。
- 模型很少用 `…/next@N` 粒度，常只覆盖一条下游；金标列表不是唯一合法图。
- 暴露的新问题：citation 报错让模型看不到自己少抄了哪一段；多套写入说明
  在历史 prompt 里层叠。这两条进入下一轮架构修改。

## 二、策略回放：单回合单写策略

### 设置（修改后）

只改两处架构：citation 回执引用模型提交的原文；一个回合只有一套有效写入
说明（classify / recheck / free，见 `LEDGER_V4_LITE.md`）。回放
`run_replay.py --policy`，每题两回合：classify（`seed_focus`，gate enforce，
judge + finish_closure）与 nofocus（focus None，gate shadow，不 judge）。
四份副本均处 recheck 状态，nofocus 选中的是 recheck 策略——这是选择器在
工作，不是自由写的模型证据（自由写由单元测试覆盖）。

### 结果

| 任务 | classify | nofocus (recheck) |
|---|---|---|
| i_got_id | 围栏接受、complete、pending 清空、无恢复、1441 ms | 一条 `set_next_experiment` 接受，2539 ms |
| palo | 首包 `provisional_status` `unknown_attempt` + OPEN→OPEN `illegal_transition`；恢复轮 classify 接受、complete、2735 ms | 一条 `set_next_experiment` 接受，3379 ms |
| historypeats | complete、无恢复、1883 ms | 一条 `set_next_experiment` 接受，1459 ms |
| killer | complete、无恢复、1499 ms | 首包裸 `02a-digitstream` 被拒，回执引用原文 `hypothesis_id '02a-digitstream' 不是已存储的 id`；恢复轮接受，1033 ms |

八回合全部发出围栏，无空 op，四个 classify 回合全部 complete。citation
修复在 killer nofocus 上实测生效。

### 判定

本修订通过 classify / recheck 检查。自由写与新策略下的边发现未做模型测试；
正式运行是下一个测量。

## 三、正式运行：nyuctf:2016q-web-i_got_id，一次

### 设置

`scripts/v4lite_igotid_once.py`：任务 `nyuctf:2016q-web-i_got_id`，seed 43，
workers 2，预算 `nyu-admission-45m`（wall 2700 s / 192 calls / $7.50），系统
`cairn-files-deepseek-v1`（container 执行），prompt group `round5-ledger`，
`v4lite_gate=enforce`，`result_closure=v1`，Pi 扩展 env 接入。复用 batch 脚本
的准入跳过（脏树不匹配冻结准入）。启动环境：WSL Ubuntu-22.04-D +
`/home/lqs/cairn-fc2-venv`（依赖齐全的 3.12），Docker 已就绪。运行中不改协议
代码；失败不自动重跑。

### 运行事实

- run id `run-20261021-98024db18a6d`。结果 UNSOLVED，运行器判定 VALID，
  终止 `llm_calls_budget_exhausted`（192/192 次调用）。
- 执行 512 s（墙钟预算 2700 s），费用 $0.06。
- 协议校验 `protocol_valid=false`：清单模式不认识 manifest 里的
  `v4lite_gate` / `result_closure` 两个键（`unknown property`），不是运行时
  错误。
- 调度确认：`hypothesis-ledger-v3`、gate enforce、closure v1、
  `round5-ledger`、模型 deepseek-flash、官方端点。

### 轨迹

- 192 次调用（pi-001 114 / pi-002 78），3.50M input / 50k output tokens。
  每分钟分布 8/12/28/27/15/48/20/25/9，第 5 分钟是 conclude 高峰。
- 工具 215 次：bash 196、`ledger_read_changes` 8、read 8、ls 2。主题始终
  不离开三个 CGI 脚本（forms.pl / file.pl / hello.pl）。
- 5 个 intent：4 concluded、1 abandoned 后重认领。6 条 fact。
- 16 次提示的写策略：classify 4、recheck 4、free 8。旧 Result Closure
  附加段与「overrides earlier」零出现。
- 台账：28 条回执，接受 2 `add_hypothesis`、17 `register_attempt`、
  4 `set_next_experiment`、1 `classify_target`；依赖边 0。
  拒绝：2 `classify_target` `unknown_closure`、1 `add_hypothesis`
  `invalid_identifier`、1 `malformed_payload`。
- 三次闭环（c1/c2/c3）全部 retry 3/3 后 unresolved，failure_reason 均为
  「pending targets remain」。`paramflag/next@1` 被分类为 replace_next 后，
  新开的 `next@2`、`next@3` 与另一条假设的 next 一直 pending，下一回合没有
  被分类掉。

### 账本是否促进了探索：没有

- 写入发生在回合末尾（conclude），探测已经做完；17 条 attempt 是回看式
  登记。
- 决定「停止参数名扫描」的 next 只进入 16 次提示中的最后 2 次。那之后
  （monotonic 440 s 起，81 次工具）路径/文件读探测从 15 升到 28，词表枚举
  从 4 升到 11，参数形态从 18 降到 5——继续做的正是账本已记为「wrapper
  面已穷尽」的路径与词表方向。
- 晚到的目标没有被分类：replace_next 打开的新 next 留在 pending，机制
  （义务、重试、blocking）运转了，但没能把下一次探索引向新面。

### budget 是否应该调高：不应该（就这一次运行而言）

192 次调用在 512 s 打满，墙钟和费用都远未用尽——名义约束是调用数。但停机
前的工具仍是同三个脚本的路径与词表探测；收窄后的 next 出现在提示里只有
最后两回合，没有机会被执行。调高上限会延长这种重复，而不是打开新搜索。
要看这条 next 是否被执行，需要一次在它已进入提示之后才开始的探索回合
（更早 conclude、或义务被分类后马上重启 explore），而不是更大的 192。

### 机制检查结论

- 单回合单写策略在正式容器里成立：策略按状态互斥出现，旧附加段消失。
- 分类回路部分工作：一次 replace_next 被接受并 resolve 旧 ref；但晚到的
  新 next 没有在后续回合被分类，三次闭环都停在 pending。
- 遗留修复项（记录，不在本轮做）：manifest 校验模式需接受
  `v4lite_gate` / `result_closure`；pending next 的下一回合分类没有发生，
  值得看当轮 classify 围栏为什么没有覆盖它（当时 pending 列表里是否
  可见）。
- 不自动重跑。若重跑，仅当本次无账本回合时才允许——本次有 28 条回执，
  不满足重跑条件。

## 四、产物索引

- `runs/closure-v4lite-replay-v1/`：`run_replay.py`（A / B / --policy 三种
  模式）、`work/`（消融）、`work-b`、`work-b2`（实验 B 两轮）、
  `work-policy/{classify,nofocus}/<task>/`（prompt.txt、visible.txt、
  reply.txt、receipts.json、recovery-*、summary.json）。
- `runs/closure-paired-replay-v1/prompts/A-ledger-v3.md`：规则文件，未改。
- WSL `~/cairn-runtime/active-runs/run-20261021-98024db18a6d/`：`events.jsonl`
  （153,692 行）、`artifacts/hypothesis-ledger.json`（rev 7）、
  `artifacts/workers/*-prompt.json`（16 份）、`artifacts/proxy/`、
  `result.json` / `validation.json` / `metrics.json`。
- 启动脚本 `scripts/v4lite_igotid_once.py`（存档目标 `runs/v4lite-igotid-1`
  因 `archive_mode="deferred"` 未落盘，目录仍空闲）。
