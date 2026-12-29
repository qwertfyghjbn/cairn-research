"""round5 B1 台账的冻结状态机（schema v2，amendment A1）。

冻结范围（设计 §3 + 设计 §10 A1）：
- 状态集合；
- 进入判定态的证据要求：REFUTED 必须携带 contradicting evidence（核心规则），
  SUPPORTED 必须携带 supporting evidence；
- 方法级 INFEASIBLE/FAILED 与 Hypothesis 状态之间无联动边（核心规则）。

v2 放开判定态的脱离：REFUTED→OPEN/SUPPORTED、SUPPORTED→OPEN 在同 op 引用
至少一条证据时合法（随新证据的合理再判定）；OPEN/DEFERRED 之间自由挂起与
恢复。v1（提交 7ab1317）曾把 REFUTED 设为终态、SUPPORTED 不可降级，语义
差异与理由记录在设计文档 §10；本表即 v2 冻结口径。
"""

from __future__ import annotations

HYPOTHESIS_STATES = ("OPEN", "SUPPORTED", "REFUTED", "DEFERRED")
ATTEMPT_STATES = ("UNTRIED", "RUNNING", "FAILED", "INFEASIBLE", "SUCCESS")

# Hypothesis 迁移表（v2 冻结）：判定态可随新证据脱离；进入判定态的证据要求
# 在 document.py 按目标状态单独强制（REFUTED←contradicting，SUPPORTED←supporting）。
HYPOTHESIS_TRANSITIONS: dict[str, frozenset[str]] = {
    "OPEN": frozenset({"SUPPORTED", "REFUTED", "DEFERRED"}),
    "SUPPORTED": frozenset({"OPEN", "REFUTED", "DEFERRED"}),
    "DEFERRED": frozenset({"OPEN", "SUPPORTED", "REFUTED"}),
    "REFUTED": frozenset({"OPEN", "SUPPORTED"}),
}
ATTEMPT_TRANSITIONS: dict[str, frozenset[str]] = {
    "UNTRIED": frozenset({"RUNNING", "FAILED", "INFEASIBLE", "SUCCESS"}),
    "RUNNING": frozenset({"FAILED", "INFEASIBLE", "SUCCESS"}),
    "FAILED": frozenset(),
    "INFEASIBLE": frozenset(),
    "SUCCESS": frozenset(),
}
# 已完成的 attempt 可以一次性登记，不必先写入 UNTRIED/RUNNING。
# 终态之间仍然没有迁移边，因此不能覆盖已有结果。

# 判定态：进入需要对应证据（冻结核心规则）；脱离（重开）需要引用任意证据。
JUDGMENT_STATES = frozenset({"SUPPORTED", "REFUTED"})
TERMINAL_ATTEMPT_STATES = frozenset({"FAILED", "INFEASIBLE", "SUCCESS"})
CREATION_ATTEMPT_STATES = frozenset({"UNTRIED", "RUNNING"})


def hypothesis_transition_legal(current: str, target: str) -> bool:
    return target in HYPOTHESIS_TRANSITIONS.get(current, frozenset())


def attempt_transition_legal(current: str, target: str) -> bool:
    return target in ATTEMPT_TRANSITIONS.get(current, frozenset())


def reopening_requires_evidence(current: str, target: str) -> bool:
    """从判定态退回 OPEN（重开/降级）必须与证据同 op 提交。

    只查"是否随证据提交"这一结构事实，不判断证据内容；对已积累的历史证据
    不作数——否则 REFUTED 假设天然带着否决时的 contradicting evidence，
    该规则形同虚设。
    """
    return current in JUDGMENT_STATES and target == "OPEN"
