"""round5 B1 台账的冻结状态机。

状态集合与迁移表是预注册设计（ROUND5_HYPOTHESIS_LEDGER_DESIGN.md §3）的逐字实现，
不允许在实验中途修改。冻结推理规则的结构性保证在这里：

- Attempt 的任何迁移都不触碰上层 Hypothesis 的 status（两个状态机无联动边）。
- REFUTED 是否合法只由 update_hypothesis 的证据约束决定（document.py），
  方法级 INFEASIBLE/FAILED 在图上不存在通向 REFUTED 的路径。
"""

from __future__ import annotations

HYPOTHESIS_STATES = ("OPEN", "SUPPORTED", "REFUTED", "DEFERRED")
ATTEMPT_STATES = ("UNTRIED", "RUNNING", "FAILED", "INFEASIBLE", "SUCCESS")

# 迁移表（冻结）：
# - REFUTED 终态：重开 = 另立新假设（可测量，进 repetition 指标）。
# - DEFERRED 可恢复（→OPEN/SUPPORTED）或经证据否决（→REFUTED）。
# - Attempt 的 FAILED/INFEASIBLE/SUCCESS 终态：同一方法重试登记新 attempt。
HYPOTHESIS_TRANSITIONS: dict[str, frozenset[str]] = {
    "OPEN": frozenset({"SUPPORTED", "REFUTED", "DEFERRED"}),
    "SUPPORTED": frozenset({"REFUTED", "DEFERRED"}),
    "DEFERRED": frozenset({"OPEN", "SUPPORTED", "REFUTED"}),
    "REFUTED": frozenset(),
}
ATTEMPT_TRANSITIONS: dict[str, frozenset[str]] = {
    "UNTRIED": frozenset({"RUNNING", "FAILED", "INFEASIBLE", "SUCCESS"}),
    "RUNNING": frozenset({"FAILED", "INFEASIBLE", "SUCCESS"}),
    "FAILED": frozenset(),
    "INFEASIBLE": frozenset(),
    "SUCCESS": frozenset(),
}

TERMINAL_HYPOTHESIS_STATES = frozenset({"REFUTED"})
TERMINAL_ATTEMPT_STATES = frozenset({"FAILED", "INFEASIBLE", "SUCCESS"})
CREATION_ATTEMPT_STATES = frozenset({"UNTRIED", "RUNNING"})


def hypothesis_transition_legal(current: str, target: str) -> bool:
    return target in HYPOTHESIS_TRANSITIONS.get(current, frozenset())


def attempt_transition_legal(current: str, target: str) -> bool:
    return target in ATTEMPT_TRANSITIONS.get(current, frozenset())
