"""Result Closure v1：终态 attempt 被接受之后的提示词策略。

只改变模型如何处理已经记下的结果。不改台账 schema，不改 register_attempt，
也不在解析器里强制闭环。off 时不向提示词追加任何文字。
"""

from __future__ import annotations

from typing import Literal

RESULT_CLOSURE_OFF = "off"
RESULT_CLOSURE_V1 = "v1"
ResultClosureMode = Literal["off", "v1"]
RESULT_CLOSURE_MODES = (RESULT_CLOSURE_OFF, RESULT_CLOSURE_V1)

_WORKING = frozenset({"bootstrap.md", "explore.md"})
_REASON = "reason.md"
_EXPLORE_CONCLUDE = "explore_conclude.md"

_WORKING_POLICY = """
## Result Closure

This section governs a finished attempt the ledger has already accepted. It does not replace the output contract of this phase. A ledger fence still does not replace the final JSON answer.

A finished attempt has status SUCCESS, FAILED, or INFEASIBLE. After one is accepted for a hypothesis you are acting on, do the following before the next technical experiment.

1. Interpret the result
In the working message, before the next ledger fence, name the concrete claim in the original statement that this result bears on. Give one reading: supports, contradicts, insufficient, or execution_failure. State whether that claim changed. An execution failure, or a failure of that one method, is not a refutation of the statement.

2. Update hypothesis-level evidence
You may judge that the result did not change the current hypothesis. Write "hypothesis unchanged", name the attempt id, and do not emit update_hypothesis. Leaving the status OPEN is allowed. Do not treat the attempt as absent: it remains in the attempts list.
When the result does bear on the statement, a later update_hypothesis may append supporting_evidence or contradicting_evidence. Change status only when the existing parser rules are met. REFUTED still requires contradicting evidence. A FAILED or INFEASIBLE attempt does not itself become REFUTED. If the evidence is insufficient, leave the status OPEN and do not write contradicting_evidence merely to fill the field.

3. Recheck the next experiment
A next written in the same update as the finished attempt is rendered as Last proposed experiment (not re-reviewed after finished attempts). Do not treat that line as the current action.
To keep the old direction, emit set_next_experiment in a later revision that restates it, and say which premise still holds. If a key premise of that experiment has been contradicted, revise the experiment in that set_next_experiment. While the hypothesis remains OPEN, this recheck is an accepted set_next_experiment after the finished attempt.

4. Commit the attempt, then close
The first ledger fence registers the finished attempt only. After a receipt shows it accepted, or after you reread a revision that contains it, submit a second fence for the hypothesis judgment and the next-experiment decision. If an operation is rejected, or the receipt says stale_hypothesis or stale_attempt, reread the current replace_revision, then resubmit or abandon that operation. Do not start the next technical experiment until that second fence is accepted.

5. An open Closure is not optional
If the injected ledger shows a Closure with Pending targets, this turn classifies each of those refs in one ledger fence, using the fence shape in that section. A reply of "no ledger update", or writing "hypothesis unchanged" and skipping the write, does not finish those refs. Sentences that say a ledger update is optional do not apply while those targets are pending. When the Closure section says there is no open closure, an empty ledger reply remains allowed.
"""

_REASON_POLICY = """
## Result Closure

The injected ledger may show a finished attempt whose next experiment has not been re-reviewed. Do not copy a line labeled Last proposed experiment (not re-reviewed after finished attempts) into an intent as the action to execute.

Before you put a next experiment into an intent, recheck it against the finished attempts already shown. Keep the old direction only when you can say which premise still holds. If a key premise of that experiment has been contradicted, propose a revised direction instead. This phase does not execute experiments. Use the replace_revision already shown in the injected ledger. Do not read the ledger file.

If the injected ledger shows a Closure with Pending targets, that closure is not finished. Do not copy an unclassified pending ref into an intent as the action to execute.
"""

_EXPLORE_CONCLUDE_POLICY = """
## Result Closure

If this session performed a concrete technical experiment that is not yet in the ledger, register that finished attempt in the ledger fence of this final message, with method, terminal status, result, and evidence. Do not update the hypothesis and do not recheck the next experiment in this message. The next working session that sees the accepted attempt does those steps. Then produce the required JSON summary and stop.

If the injected ledger shows a Closure with Pending targets, this message still emits one classify_target for each of those already listed refs, using the fence shape in that section. Omitting the fence, or replying "no ledger update", does not finish those refs. An attempt registered in this message is not classified here. When the Closure section says there is no open closure, emitting no ledger block remains allowed.
"""


def closure_addon(mode: str, filename: str) -> str:
    """按阶段返回要接在模板末尾的策略段。off 与无关阶段返回空串。"""
    if mode not in RESULT_CLOSURE_MODES:
        raise ValueError(f"result_closure 必须是 {list(RESULT_CLOSURE_MODES)} 之一，收到 {mode!r}")
    if mode == RESULT_CLOSURE_OFF:
        return ""
    if filename in _WORKING:
        return _WORKING_POLICY
    if filename == _REASON:
        return _REASON_POLICY
    if filename == _EXPLORE_CONCLUDE:
        return _EXPLORE_CONCLUDE_POLICY
    return ""
