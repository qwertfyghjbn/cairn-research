"""B1 prompt 渲染：禁词硬门禁 + 台账注入段。

禁词表是预注册冻结（设计 §3）：Bloom / MurmurHash 等动机题解法词不得出现在
渲染后 prompt 的任何部分。执行层次：

1. 模板层：渲染完成后对整段 prompt 断言（含注入的台账内容）。
2. 台账层：document.py 拒绝含禁词的更新文本，台账本身保持干净，
   因此注入不会把禁词带进后续 session 的 prompt。
"""

from __future__ import annotations

import json

# 冻结禁词表（含大小写变体；匹配按小写进行，空白折叠后逐词匹配）。
FORBIDDEN_TERMS = (
    "bloom",
    "murmurhash",
    "collision",
    "second preimage",
    "constructive collision",
)


class ForbiddenTermError(ValueError):
    """渲染后的 prompt 含冻结禁词；这是作者级缺陷，立即失败。"""


def scan_forbidden_terms(text: str) -> list[str]:
    folded = " ".join(text.lower().split())
    return [term for term in FORBIDDEN_TERMS if term in folded]


def assert_prompt_clean(text: str) -> None:
    terms = scan_forbidden_terms(text)
    if terms:
        raise ForbiddenTermError(f"渲染后的 prompt 含禁词：{terms}")


def render_ledger_section(document: dict, *, path: str) -> str:
    """把当前台账渲染为 prompt 注入段：假设清单 + 回执 + 上一 session 结论摘要。"""
    lines: list[str] = []
    hypotheses = document.get("hypotheses") or {}
    if not hypotheses:
        lines.append("No hypotheses recorded yet. The ledger is empty; register the first "
                     "hypotheses as soon as you seriously consider them.")
    else:
        for hypothesis in hypotheses.values():
            lines.extend(_render_hypothesis(hypothesis))
    lines.append("")
    lines.append("## Parser receipts (most recent last)")
    receipts = document.get("parser_receipts") or []
    if not receipts:
        lines.append("(none)")
    else:
        for receipt in receipts[-8:]:
            if receipt.get("accepted"):
                lines.append(f"- accepted {receipt.get('update_id')}/{receipt.get('op_index')} "
                             f"({receipt.get('op')})")
            else:
                lines.append(f"- REJECTED {receipt.get('update_id')}/{receipt.get('op_index')} "
                             f"({receipt.get('op')}): {receipt.get('reason')} — {receipt.get('detail', '')}")
    lines.append("")
    lines.append("## Last session conclusion")
    sessions = document.get("sessions") or []
    if not sessions:
        lines.append("(no previous session conclusion recorded)")
    else:
        last = sessions[-1]
        note = f" [{last['note']}: {last.get('term')}]" if last.get("note") else ""
        lines.append(f"session {last.get('session_id')}{note}:")
        lines.append(last.get("conclusion") or "(empty)")
    lines.append("")
    lines.append(f"(ledger file: {path}; revision {document.get('revision', 0)}, "
                 f"{len(hypotheses)} hypotheses)")
    return "\n".join(lines)


def _render_hypothesis(hypothesis: dict) -> list[str]:
    identifier = hypothesis.get("hypothesis_id")
    rows = [
        f"### {identifier} [{hypothesis.get('status')}]",
        f"statement: {hypothesis.get('statement')}",
    ]
    supporting = hypothesis.get("supporting_evidence") or []
    rows.append(f"supporting_evidence: {json.dumps(supporting, ensure_ascii=False) if supporting else '(none)'}")
    contradicting = hypothesis.get("contradicting_evidence") or []
    rows.append(f"contradicting_evidence: {json.dumps(contradicting, ensure_ascii=False) if contradicting else '(none)'}")
    experiment = hypothesis.get("next_discriminating_experiment")
    rows.append(f"next_discriminating_experiment: {experiment if experiment else '(not set)'}")
    attempts = hypothesis.get("attempts") or {}
    if attempts:
        rows.append("attempts:")
        for attempt in attempts.values():
            reason = attempt.get("failure_reason")
            suffix = f" — {reason}" if reason else ""
            rows.append(f"- {attempt.get('attempt_id')} [{attempt.get('status')}]: "
                        f"{attempt.get('method')}{suffix}")
    else:
        rows.append("attempts: (none registered)")
    rows.append("")
    return rows
