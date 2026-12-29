# Round4b candidate 软件树

- 日期：2026-10-08
- 状态：身份清单、observed-02 和四臂 admission-02 已钉在同一对软件 / protocol 身份上。正式 24 次运行已完成，结果与机制审计在 `docs/experiments/ROUND4B_SOFTWARE_FREEZE.md`。Fact-commit 状态是 `not effectively exposed`。
- 基线 commit：`7e3fafa07a86f626f488a3ba603df628683824f1`
- 软件身份：`experiments.model_proxy.deepseek_contract.software_identity` = `fb1c57751e481bea405d98a4ca84442491a2e23378a3e173e174c390759acfe0`
- Protocol 身份：`experiments.protocol.identity.protocol_identity` = `7fe94ea3e624fe20a95d393ec2a4306631c28d388a25173bd2056eccd4aa375b`
- 差异分类：`docs/experiments/round4b_candidate_tree.json`
- 可重构清单：`docs/experiments/round4b_software_manifest.json`

`software_identity()` 哈希的是整棵工作区里约定路径的字节，不是 git commit。因此 candidate 必须写明：相对基线 commit，哪些文件变了、各自扮演什么角色，以及哪些改动被排除。登记表与工作区不一致时，`experiments/tests/test_round4b_candidate.py` 失败。

## 排除在外

`experiments/budget/pricing.py` 和 `experiments/tests/test_deepseek_budget.py` 已恢复为基线 commit。峰时窗口按实际 usage 结算的改动不进入 Round4b。

Round4 的 campaign、admission、kill plan 和预注册正文仍在工作区里，但它们不在 `software_identity()` 的输入里。后继 K 没有写回这些 Round4 文件。`experiments/round4.py` 里的 `recovery_settings()` 仍对 Round4 四臂和 pilot 使用 `cairn-round4-kill-v2`。

## 成员角色

| 角色 | 含义 |
|---|---|
| `fact-commit-contract` | §3 的解析与 `round4-fact` 提示修复 |
| `round4b-kill-policy` | `cairn-round4b-kill-v1` 的题目 K |
| `round4b-kill-dispatch` | `RecoverySettings` 在该策略名下读取题目 K，并拒绝另一套 `planned_k` |
| `recovery-runtime` | 工具计数刀、exactly-once、kill receipt、session 可见性。Round4 已跑的是这套机制；基线 commit 仍是墙钟策略 |
| `round4-baseline-carried` | 仍被身份函数扫进的 Round4 工作区改动，包括 pilot 注册和 `round4.py`。它们不是 Round4b 的 K |
| `candidate-gate` | 本登记表的核对代码 |
| `protocol-identity` | schema 的独立 protocol 身份，不进入 `software_identity()` |
| `protocol-audit` | policy 匹配与 schema 格式的定向测试 |
| `protocol-schema` | validator 加载、但不属于 solver 身份的 run-v2 manifest schema |

未改 fact-commit 的解析语义、scheduler、预算、工具面、retry 和 session 行为。2026-10-07 的网格记在 `docs/experiments/ROUND4B_PREFLIGHT_FAILURE.md`，不进入正式统计。正式结果、机制表和 Fact-commit 状态 `not effectively exposed` 记在 `docs/experiments/ROUND4B_SOFTWARE_FREEZE.md`。该记录不改软件身份。

## `cairn-round4b-kill-v1`

\[
K_t = \max(2,\lfloor 0.5 L_t \rfloor)
\]

\(L_t\) 使用规划 §5 已经冻结的数，本实现不重读 run。

| 题 | \(L_t\) | \(K_t\) |
|---|---|---|
| Crushing | 9 | 4 |
| Makeshift | 4 | 2 |
| matrix-lab-2 | 36 | 18 |

种子只接受 43 和 59。四臂和两个种子的 K 相同。Makeshift 的 2 来自 \(L_t=4\)。默认 `RecoverySettings` 仍是 `cairn-round4-kill-v2`，不会改掉 Round4 的档位。Round4b 要在以后的 campaign 里显式写入 `policy_version=cairn-round4b-kill-v1`，并且不能另给一个 `planned_k`。
