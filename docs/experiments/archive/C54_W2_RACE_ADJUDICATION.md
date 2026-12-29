# C54 双 Worker 对照竞争条件——阶段 1 裁决与阶段 2 修复记录

> 输入：`docs/experiments/C54_W2_RACE_BRIEF.md`（2026-10-12 交接简报）。
> 本文档记录该简报阶段 1 的裁决结论、取证证据链，以及阶段 2 的修复内容与验证结果。
> 会话日期：2026-10-12。

## 1. 裁决结论：情形 B（有意/既有调度行为，非回归）

observed 双 Worker 多派发的一个完整 worker 生命周期**不是** ledger3/round4-recovery 改动引入的
时序回归，而是 dispatcher **HEAD 既有调度语义**在双 Worker 并发下的固有非确定性表现。
修复落在 c54 对照合同（v2 归一化 + schema 版本化升级），Cairn 调度代码一字未动。

## 2. 取证证据链

### 2.1 多出的 invocation 是一次 no-op reason 重派

对 `runs/c54-observed-20261012-nyu`（16:02 失败产物）两侧 `driver-commands.jsonl` 的逐条解析：

| 侧 | 命令序列 |
| --- | --- |
| reference（3 条） | explore i001 (pi-002) → explore i002 (pi-001) → **reason**，Valid facts `[origin, f001, f002]` |
| observed（4 条） | explore i001 (pi-002) → explore i002 (pi-001) → **reason**，Valid facts `[origin, f001]`（i002 仍在运行）→ **reason**，Valid facts `[origin, f001, f002]` |

多出的不是「worker 重启」，而是一次**中间态 reason 派发**：dispatcher 轮询恰好落在两个并发
intent 完成之间，`_reason_trigger`（facts 相对 checkpoint 增长即触发）在 facts 0→1 时点火。
该 reason 的 fixture 应答为空 data（见 2.2），对最终图无影响，只放大调用/会话/命令计数。

最终图逐字段核对：两侧 facts/intents/project_status 完全一致（i001→f001、i002→f002、
i003→goal），即本次失败中 `fact_intent_semantics` 通过，6 项失败 check 全部是多派发的计数级联。

### 2.2 fixture reason 应答是 prompt 的纯函数

`experiments/model_proxy/fixture.py` 的 reason 分支：`Valid facts` 中不同 `f\d{3}` 数量
≥ 2 → 返回 `complete`；< 2 → 返回 `{"accepted": true, "data": {}}`（空 data，无图变更）。
因此中间态 reason 重派必然是无操作，按 prompt 内容即可确定性识别，无需读取响应。

### 2.3 触发语义与 worker 指派均为 HEAD 既有行为

- `_reason_trigger` 在 HEAD（`ec17294`）`cairn/src/cairn/dispatcher/scheduler/loop.py:783` 即存在；
  本工作树未提交 diff 未触及该函数（diff 仅涉及熔断/退避分流与 `_permanently_stalled`）。
- `choose_worker`（`worker_select.py`）以 `random.random()` 做 (priority, running) 并列打破——
  **worker 指派本身就是随机语义**。reference 侧 reason 落在 pi-001、observed 落在 pi-002 属
  正常抖动；reference 自身出现 pi-002 两次 invocation 亦同源。
- c54 运行中 **recovery=null、hypothesis_ledger=null**（两侧 `dispatch.json` 核实），
  `CAIRN_PI_EXTENSION` 未设置：ledger v3 与 recovery-v1 在 c54 路径上完全惰性，
  软件身份变化（7d765ad9 等）不构成 c54 行为差异的机制。

### 2.4 12:50 的 `fact_intent_semantics` 失败：同一根因的另一表现

并发完成顺序会使 server 侧 fact id 分配顺序互换（i002 先完成则其 fact 抢得 `f001`），
intent→fact 配对随之互换。两侧 explore fact 描述相同（`C5 synthetic file proof`）时该互换
语义等价，但原合同按原始 id 精确比较即判失败。该失败与多派发同根因（并发时序），
不是独立的图谱竞争问题。归档留存的 16:02 产物中配对未互换，故 `fact_intent_semantics` 通过。

### 2.5 为什么不是情形 A

情形 A 要求「改动引入回归」：需要 ledger3/recovery 代码路径影响 c54 行为的机制。实测二者
在 c54 双侧均未配置（2.3），触发语义与指派随机性均在 HEAD 既有；c54 对照合同本身
（`ec17294` 冻结）自 round2 起未按双 Worker 并发语义校准，属**合同过度指定**，
与简报 §3 的情形 B 定义一致。

## 3. 阶段 2：对照合同 v2

修改文件：`experiments/c54_observed.py`（唯一）；`kind` 仍为 `c54-observed-comparison`，
`schema_version` 升为 `2`。

### 3.1 归一化规则

1. **no-op reason 重派剔除**：proxy request 与 driver 命令中按 prompt 内容识别
   「reason 且 Valid facts < 2」的 invocation，从比较视图剔除（两侧对称处理）；
   对应 ledger 调用按 call_id 精确扣减（attempted/completed/输入输出 tokens/cost）。
   设上界 `MAX_NOOP_REASON_DROPS=2`（每侧），超出即判
   `noop_reason_invocations_bounded` 失败，防止预算放大漏检。
2. **worker 身份去标识**：`actual_driver_arguments` 不再比较 `worker_id` 键，argv 内
   `/tmp/cairn-pi/pi-00x` 归一为 `pi-<worker>`（`choose_worker` 并列打破是随机语义；
   双 Worker 使用与并发重叠属性仍由 `two_workers_used`、
   `concurrent_tool_sessions_both_modes` 单独覆盖）。
3. **最终图按描述规范化**：`fact_intent_semantics` 改比较
   （facts 描述多重集；intents 的 (description, from-描述集合, to-描述, status)），
   仅豁免描述相同的 id 配对互换，描述分歧仍会被判失败。
4. **披露**：报告新增 `normalization`（每侧剔除计数与规则）、`allowed_differences` 增补两条，
   原始 evidence 不改写，全部归一化仅作用于比较视图。

### 3.2 离线回归验证

对归档失败产物 `runs/c54-observed-20261012-nyu` 离线重放 v2 `compare()`：
w1 全过；w2 全过（observed 剔除 1 次 no-op reason，reference 0 次），即 v2 合同在
旧合同判失败的产物对上收敛且披露归一化。

## 4. 复测与回归门禁

### 4.1 修复后复测（绑定门禁）

简报建议的「修复前 ≥5 次复现率基线」未单独执行：归档证据（同一身份 2 败 1 过）已确立
非确定性，且裁决为 B 后旧合同不再是被测对象；绑定门禁为修复后 ≥5 次全过。

执行记录（`smoke-results/20261012-c54-v2/summary.txt`）：

| 轮次 | 输出目录 | 结果 | 备注 |
| --- | --- | --- | --- |
| run 1 | runs/c54-v2-rerun-1 | 作废（exit=1） | 会话自身在运行期间编辑了 `experiments/round5.py`，run 内源码冻结看门狗判 `protocol_failure`（"运行期间源码或配置字节变化"）；w1 对照在 v2 合同下已全过 |
| run 2 | runs/c54-v2-rerun-2 | passed=true, source_frozen=true | noop 归一化 ref 0 / obs 1 |
| run 3 | runs/c54-v2-rerun-3 | passed=true, source_frozen=true | noop 归一化 ref 1 / obs 1——**reference 侧同样出现 no-op reason 重派**，直接证实竞争为双侧对称的调度非确定性 |
| run 4 | runs/c54-v2-rerun-4 | passed=true, source_frozen=true | noop 归一化 ref 0 / obs 1 |
| run 5 | runs/c54-v2-rerun-5 | passed=true, source_frozen=true | noop 归一化 ref 0 / obs 1 |
| run 6 | runs/c54-v2-rerun-6 | passed=true, source_frozen=true | 最终登记轮 |

**5 个连续有效轮次（run 2–6）全部 passed 且 source_frozen=true**，同一软件身份
`f0a07c05…`、protocol_sha256 `67ce4a86…` 不变。收敛门禁达成。

> 运行纪律备注：c54 运行期间禁止改动 `experiments/`、`cairn/src` 下任何 `.py/.md`
> （run 内源码冻结看门狗会立即判 protocol_failure）。本轮 run 1 即因此作废。

### 4.2 全量回归门禁

| 门禁 | 结果 |
| --- | --- |
| `python3 -m unittest discover -s experiments/protocol/tests` | 27 tests OK |
| `python3 -m experiments.protocol.validate examples/run-v1/complete` | valid (fast) |
| `PYTHONPATH=cairn/src python3 -m pytest experiments/tests/ -q` | 13 failed / 261 passed——其中 11 个 runner 集成为**解释器伪影**（系统 python3=3.10 < 3.12 被运行器拒绝）；改用 venv Python 复跑见下 |
| `PYTHONPATH=cairn/src cairn/.venv/bin/python -m pytest experiments/tests/ -q` | **272 passed**, 2 failed（`test_round4b_candidate` ×2，既有红，见 §6），6 skipped |
| `PYTHONPATH=cairn/src cairn/.venv/bin/python -m pytest cairn/tests/ -q` | **221 passed** |
| `NYU_SERVICE_DOCKER_TESTS=1 cairn/.venv/bin/python -m pytest experiments/tests/test_service_sandbox.py -q` | **19 passed** |

## 5. 产出物登记

- 最终 acceptance：`smoke-results/20261012-c54-v2/acceptance.json`
  （复制自 `runs/c54-v2-rerun-6/acceptance.json`，字节不变）
  sha256：`3be7bcf81dbc598d1ee764b76c2c3cae2afe801df087f00e4f1357a5e37fb290`
- `experiments/round5.py`：`LEDGER3_OBSERVED_RELATIVE` →
  `smoke-results/20261012-c54-v2/acceptance.json`（该编辑先于 run 2–6，已含于身份 `f0a07c05…`）。
- `configs/experiments/campaigns/ledger3-v3-pilot.json`：`observed_evidence` 回填为上述
  path+sha256；`experiments.model_proxy.deepseek_contract.require_observed("ledger3pilot")`
  运行时验证通过（含 software_sha256 == 当前身份、source_frozen、passed、
  real_provider_requests==0、w1+w2 cases 全 check 通过）。
- 归一化透明性：各轮 w2 对照的 `normalization.noop_reason_drops` 计数见 §4.1 表。

## 6. 既有红（非本次引入）

- `experiments/tests/test_round4b_candidate.py` 的 2 个测试在本次修改前即失败：
  round4b 冻结清单（`build_record`）与当前工作树大面积不一致（ledger v3 / recovery /
  round5 / NYU 会话共 40+ 个未分类成员文件），属工作树后续演进的已知状态，
  与 c54 合同 v2 修改无关，也不在本会话授权范围内收敛。
