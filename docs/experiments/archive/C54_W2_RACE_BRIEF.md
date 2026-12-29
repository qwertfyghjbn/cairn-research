# C54 双 Worker 对照竞争条件——修复会话交接简报

> 交接来源：NYU admission 准备会话（2026-10-12 下午）。该会话已确认 nyuctf 适配器/服务沙箱改动与
> 本问题**正交**（c54 用 `fixture:` 任务走 offline 路径；HEAD `f75dbf5` worktree 实测单/双 Worker
> 全部通过）。本简报自包含，供完成下述阶段 1（裁决）与阶段 2（修复）的会话使用。

## 1. 问题

`python -m experiments.c54_observed` 的双 Worker（w2, `fixture:c5-concurrent`）对照在当前工作树上
**间歇性失败**；单 Worker 稳定通过。失败即阻塞 NYU admission 基线（身份链 §1.3 要求 campaign
`observed_evidence` 钉一个 `passed=true` 且 `source_frozen=true` 的 acceptance）。

## 2. 取证事实（全部来自本机已有产物，可复核）

### 2.1 同一软件身份下结果不确定（竞争条件定论）

| 时间 | 产物 | software_sha256 | 结果 | w2 失败项 |
| --- | --- | --- | --- | --- |
| 12:46 | smoke-results/20261012-ledger3-pilot/observed-01 | 7d765ad9… | **失败** | actual_driver_arguments, frozen_driver_request_parameters, pi_system_context_except_clock, session_turns, shared_fixture_usage, user_prompt_bytes |
| 12:50 | observed-02 | 7d765ad9…（同上） | **失败** | actual_driver_arguments, **fact_intent_semantics**, session_turns, user_prompt_bytes |
| 12:54 | observed-03 | 7d765ad9…（同上） | **通过** | — |
| 12:58 | observed-04 | 94965755…（工作树又改） | 通过 | — |
| 13:23 | observed-05 | c97a5bff…（又改） | 通过 | — |
| 16:02 | runs/c54-observed-20261012-nyu | 80ed3285…（含 nyu 会话脚本改动） | **失败** | 与 12:46 完全相同的 6 项 |

同一身份 `7d765ad9` 下 2 败 1 过 ⇒ **非确定性**。protocol_sha256 始终 `67ce4a86…` 不变。

### 2.2 失败形态：observed 侧多派发一个 worker 进程

对比 `runs/c54-observed-20261012-nyu/w2-{reference,observed}`（16:02 失败产物）：

- budget-audit ledger：ref 9 calls vs **obs 10 calls**（attempts 9→10，tokens/cost 等比例多）；
- `artifacts/runtime/driver-commands.jsonl`：ref 3 条（pi-001×1 + pi-002×2）vs **obs 4 条（pi-002×3）**——
  注意 **reference 侧自身也有 worker 重启**（pi-002 两次），observed 只是再多一次；
- events.jsonl：obs 侧 4 次 `worker_started`（4 个不同 invocation），第 4 次启动与
  `intent_completed i001` 同毫秒（26590ms）；多出的会话首条 prompt 为
  `# Task\nYou will receive a YAML snapshot of the task graph...`（完整 bootstrap 引导轮）；
- system_prompts：ref 9 条 vs obs 10 条，**内容集合相同仅条数不同**（strip_time 后多重集差异）；
- 5 项失败 check 全部是上述多派发的连锁结果，非独立问题。

### 2.3 相关背景

- Hypothesis Ledger v3（本工作树未提交）**有意修改了 instrumented worker 路径**：
  `CAIRN_PI_EXTENSION` → `PiDriver` argv 加 `-e <path>` + `--tools` 追加 `ledger_read_changes`；
  `LedgerWatch` 在 assistant `message_end` 提交围栏/发增量通知；Pi 扩展用
  `sendMessage(..., {deliverAs:"steer"})`（设计上不设 triggerTurn、不强发新回合）。
- recovery 合同 `recovery-v1`：`nonce-and-immutable-plan; gateway-lease-4s; independent-watchdog`——
  重启判定本身时序敏感（4s 租约 + 独立 watchdog），与「重启次数随负载/开销抖动」兼容
  （observed 模式多一层记录开销，时序更慢）。
- 12:50 的失败还伴随 `fact_intent_semantics` 失败——竞争激烈时图谱语义也受扰，说明竞争窗口在
  调度/意图生命周期层，不只发生在记录层。

## 3. 阶段 1：裁决（需 ledger3 设计意图，本简报作者无权代判）

**核心问题**：observed 双 Worker 多派发的一个完整 worker 生命周期（含一次成功模型调用与围栏
提交），是 ledger3/round4-recovery 改动的**有意行为**，还是**无意引入的时序回归**？

- **情形 A（无意回归）**→ 阶段 2 修代码，c54 对照合同一字不动；
- **情形 B（有意行为）**→ 阶段 2 修订 c54 对照合同（attempt 计数按调度语义对齐/按 attempt
  归一化比较），acceptance schema 版本化升级。

裁决材料：§2 全部事实 + LEDGER_V3.md + round4 recovery 设计文档（ROUND4_RECOVERY_DESIGN.md、
ROUND4B_*）。注意 12:50 的 `fact_intent_semantics` 失败无论 A/B 都难以解释为「有意」——
请一并判断是否存在两个独立问题（多派发 + 图谱竞争）。

## 4. 阶段 2：修复与验证（含验收门禁）

**不要用单次 pass/fail 做 patch 二分**（竞争条件下有误导）。建议：

1. **复现率基线**：当前工作树连续跑 c54 ≥5 次，记录 w2 失败率（~3.5 分钟/次）。
2. 按根因修复。若落在 `loop.py`/`client.py`/调度语义，须确认本会话有修改授权。
3. 修复后同一方法复测：≥5 次全部 passed 且 source_frozen=true 才算收敛（单次通过无意义）。
4. 全量回归门禁：
   ```bash
   python3 -m unittest discover -s experiments/protocol/tests -v
   python3 -m experiments.protocol.validate examples/run-v1/complete
   python3 -m pytest experiments/tests/ -q   # 含 test_round4b_campaign/test_ledger3pilot/test_fc2_pilot
   PYTHONPATH=cairn/src cairn/.venv/bin/python -m pytest cairn/tests/ -q
   NYU_SERVICE_DOCKER_TESTS=1 python3 -m pytest experiments/tests/test_service_sandbox.py -q
   ```
5. **产出物**：最终 acceptance.json（passed=true、source_frozen=true）落盘并登记 path+sha256，
   回填 `deepseek_contract` 的 observed_evidence 指向（round5.diff 中
   `LEDGER3_OBSERVED_RELATIVE` 同样需要指向最终通过的 acceptance）。

## 5. 环境备注

- Docker Desktop 本机可用（server 28.3.0，compose v2.38.1）；LEDGER_V3.md 末尾「Docker 不可用」
  的记录已过时。
- c54 运行需 Python ≥3.12：用 `cairn/.venv/bin/python`（3.14.4），`PYTHONPATH` 须含仓库根与
  `cairn/src`（venv 的 `cairn.pth` 指向主工作树绝对路径，worktree 场景必须显式覆盖）。
- 运行命令：`PYTHONPATH=cairn/src cairn/.venv/bin/python -m experiments.c54_observed --output <新目录>`
  （输出目录不可已存在）。

## 6. 完成后回到 NYU 身份链

c54 绿 → `scripts/nyu_admission_identity_chain.sh`（付费步骤需 `--with-paid`）→ basecamp 草案
（deepseek-flash / 2 workers / seeds 43/44/59 / budget 45m，见
docs/experiments/NYU_ADMISSION_IDENTITY_CHAIN.md §3，**待用户确认**）→ 基线会话。
