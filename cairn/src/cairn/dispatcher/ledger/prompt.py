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
    """把当前台账渲染为 prompt 注入段：假设、尝试、证据引用、最近回执与 revision。

    不注入上一 session 的 assistant 原文。阶段结论已经在 Fact–Intent Graph 里，
    再复制进台账会把控制面文本塞进下一次模型上下文。
    """
    lines: list[str] = []
    hypotheses = document.get("hypotheses") or {}
    if not hypotheses:
        lines.append("No hypotheses recorded yet. The ledger is empty; register the first "
                     "hypotheses as soon as you seriously consider them.")
    else:
        for hypothesis in hypotheses.values():
            lines.extend(_render_hypothesis(hypothesis, document))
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
    lines.append(f"(ledger file: {path}; revision {document.get('revision', 0)}, "
                 f"{len(hypotheses)} hypotheses)")
    return "\n".join(lines)


_TERMINAL_ATTEMPTS = frozenset({"SUCCESS", "FAILED", "INFEASIBLE"})
_NEGATIVE_ATTEMPTS = frozenset({"FAILED", "INFEASIBLE"})
_ATTEMPT_OPS = frozenset({"register_attempt", "update_attempt"})
_NEXT_OPS = frozenset({"add_hypothesis", "set_next_experiment"})
_UNCLASSIFIED_NOTE = (
    "Review note: FAILED or INFEASIBLE attempts below are not yet classified into "
    "contradicting_evidence. (none) does not mean those attempts are absent, and this note "
    "is not itself a refutation."
)


def _next_unreviewed(document: dict, hypothesis: dict) -> bool:
    """终态 attempt 已经写下，而 next 没有在那之后被 set_next_experiment 重提。

    同一次 payload 共用一个 revision，创建 next 和登记 attempt 算同批，也是未复核。
    旧归档的 changes 不带 status 时，用该假设上的终态 attempt 加上 attempt 类 op 的修订。
    """
    if not hypothesis.get("next_discriminating_experiment"):
        return False
    attempts = hypothesis.get("attempts") or {}
    if not any(attempt.get("status") in _TERMINAL_ATTEMPTS for attempt in attempts.values()):
        return False
    hid = hypothesis.get("hypothesis_id")
    last_next = None
    last_attempt_op = None
    last_terminal_op = None
    saw_status = False
    for row in document.get("changes") or []:
        if row.get("hypothesis_id") != hid:
            continue
        revision = row.get("revision")
        if not isinstance(revision, int):
            continue
        op = row.get("op")
        if op in _NEXT_OPS:
            last_next = revision
        if op in _ATTEMPT_OPS:
            last_attempt_op = revision
            status = row.get("status")
            if isinstance(status, str):
                saw_status = True
                if status in _TERMINAL_ATTEMPTS:
                    last_terminal_op = revision if last_terminal_op is None else max(last_terminal_op, revision)
    if last_next is None:
        return True
    if saw_status:
        return last_terminal_op is not None and last_terminal_op >= last_next
    return last_attempt_op is not None and last_attempt_op >= last_next


def _unclassified_negative(hypothesis: dict) -> bool:
    if hypothesis.get("status") != "OPEN":
        return False
    if hypothesis.get("contradicting_evidence"):
        return False
    attempts = hypothesis.get("attempts") or {}
    return any(attempt.get("status") in _NEGATIVE_ATTEMPTS for attempt in attempts.values())


def _render_hypothesis(hypothesis: dict, document: dict) -> list[str]:
    identifier = hypothesis.get("hypothesis_id")
    rows = [
        f"### {identifier} [{hypothesis.get('status')}] replace_revision {hypothesis.get('replace_revision', 0)}",
        f"Original statement: {hypothesis.get('statement')}",
    ]
    supporting = hypothesis.get("supporting_evidence") or []
    rows.append(f"supporting_evidence: {json.dumps(supporting, ensure_ascii=False) if supporting else '(none)'}")
    contradicting = hypothesis.get("contradicting_evidence") or []
    rows.append(f"contradicting_evidence: {json.dumps(contradicting, ensure_ascii=False) if contradicting else '(none)'}")
    if _unclassified_negative(hypothesis):
        rows.append(_UNCLASSIFIED_NOTE)
    experiment = hypothesis.get("next_discriminating_experiment")
    if not experiment:
        rows.append("Current next experiment: (not set)")
    elif _next_unreviewed(document, hypothesis):
        rows.append(
            "Last proposed experiment (not re-reviewed after finished attempts): " + experiment
        )
    else:
        rows.append("Current next experiment: " + experiment)
    attempts = hypothesis.get("attempts") or {}
    if attempts:
        rows.append("attempts:")
        for attempt in attempts.values():
            reason = attempt.get("failure_reason")
            suffix = f" — {reason}" if reason else ""
            result = attempt.get("result")
            result_suffix = f" => {result}" if result else ""
            rows.append(
                f"- {attempt.get('attempt_id')} [{attempt.get('status')}] "
                f"replace_revision {attempt.get('replace_revision', 0)}: "
                f"{attempt.get('method')}{result_suffix}{suffix}"
            )
    else:
        rows.append("attempts: (none registered)")
    rows.append("")
    return rows


_PLANNER_CONTRACT = """\
# Planner view
This section is the ledger view for this turn. The index lists every hypothesis. Detail lists each hypothesis that has a finished attempt.
This turn has no tools. Do not call ledger_read_changes or read; the view below is already complete.
Do not write a Fact. Do not invent an Attempt. A FAILED attempt does not by itself refute its hypothesis. Hypothesis status stays in the ledger.
"""


def _classification_turn(document: dict, obligation: dict, pending: list[str]) -> list[str]:
    lines = [
        "## Turn",
        "This turn classifies every Pending ref in one ```ledger fence.",
        'A reply of "no ledger update" does not finish those refs.',
        "Copy closure_id and each ref. Replace update_id with a new slug this session has not already used.",
        "A next ref uses replace_next. The fence already includes set_next_experiment for that hypothesis. Restate the current next text when that direction still holds.",
        "A hypothesis ref uses provisional_status, scope_unchanged, or unaffected.",
        "provisional_status also needs update_hypothesis for that hypothesis in this ops array, and attempt_id copied exactly from Detail. Do not send status OPEN.",
        "scope_unchanged also needs scope_key on that classify_target.",
        "replace_next on a hypothesis ref is rejected. unaffected, provisional_status, and scope_unchanged on a next ref are rejected.",
        "Index rows that are not closure targets are outside this obligation.",
        "",
    ]
    lines.extend(_fence_shape(document, obligation, pending))
    return lines


def _free_turn() -> list[str]:
    example = {
        "update_id": "<new-slug>",
        "ops": [{
            "op": "register_attempt",
            "hypothesis_id": "<stored-hypothesis-id>",
            "attempt_id": "<new-slug>",
            "method": "<what was run>",
            "status": "FAILED",
            "result": "<one line>",
        }],
    }
    return [
        "## Turn",
        "No open closure. An empty ledger reply is allowed.",
        "Register an attempt only when a concrete method was tried: method, terminal status, and a one-line result. Copy stored ids from the index; a new attempt id is a short slug.",
        "```ledger",
        json.dumps(example, ensure_ascii=False, indent=2),
        "```",
        "",
    ]


def render_planner_section(document: dict, *, path: str, classify: bool = True,
                           closure_obligations: bool = True) -> str:
    """两层注入：全库摘要，加上每个已有终态 Attempt 的假设。

    Detail 不看义务。classify=False 仍可显示 Closure，但不要求本回合执行 classify_target。
    closure_obligations=False 时不展示已有义务，Turn 使用 free。文档本身不改。
    """
    from cairn.dispatcher.ledger.v4lite import planner_view

    view = planner_view(document)
    if not closure_obligations:
        view = {**view, "obligation": None, "recovery": []}
    lines = [_PLANNER_CONTRACT.rstrip(), ""]
    lines.append(f"(ledger file: {path}; revision {document.get('revision', 0)}; "
                 f"gate {document.get('v4lite', {}).get('gate', 'off')})")
    lines.append("")
    lines.append("## Index")
    if not view["index"]:
        lines.append("(no hypotheses)")
    for row in view["index"]:
        scope = f" scope={row['scope_key']}" if row.get("scope_key") else ""
        nxt = row["next"] or "(not set)"
        lines.append(
            f"- {row['id']} [{row['provisional_status']}] replace_revision {row['revision']} "
            f"{row.get('next_ref') or 'next@' + str(row['next_revision'])}{scope}: "
            f"{row['statement']} | next: {nxt}"
        )
    lines.append("")
    obligation = view.get("obligation")
    pending: list[str] = []
    if isinstance(obligation, dict):
        pending = [row["ref"] for row in obligation.get("targets") or [] if row.get("state") == "pending"]
        lines.append(f"## Closure {obligation.get('closure_id')} trigger={obligation.get('trigger')}")
        lines.append("Pending: " + (", ".join(pending) if pending else "(none)"))
        lines.append("Targets:")
        for target in obligation.get("targets") or []:
            lines.append(f"- {target.get('ref')} [{target.get('state')}] via {target.get('via')}")
        lines.append("")
    _append_attempt_detail(lines, view["detail"])
    if pending and isinstance(obligation, dict):
        if classify:
            lines.extend(_classification_turn(document, obligation, pending))
    else:
        lines.extend(_free_turn())
    return "\n".join(lines)


def _append_attempt_detail(lines: list[str], blocks: list[dict]) -> None:
    """终态 Attempt 的假设正文。A/B 共用，不依赖当前是否有义务。"""
    if not blocks:
        return
    lines.append("## Detail")
    for block in blocks:
        lines.append(
            f"### {block['hypothesis']} [{block.get('status')}] "
            f"{block['hypothesis']}/next@{block.get('next_revision')}"
        )
        lines.append(f"Original statement: {block.get('statement')}")
        if block.get("scope_key"):
            lines.append(f"scope_key: {block['scope_key']}")
        lines.append("supporting_evidence: "
                     + (json.dumps(block["supporting_evidence"], ensure_ascii=False)
                        if block["supporting_evidence"] else "(none)"))
        lines.append("contradicting_evidence: "
                     + (json.dumps(block["contradicting_evidence"], ensure_ascii=False)
                        if block["contradicting_evidence"] else "(none)"))
        lines.append("Current next experiment: " + (block.get("next") or "(not set)"))
        history = block.get("next_history") or []
        if history:
            lines.append("next_history: " + "; ".join(
                f"@{row.get('revision')} {row.get('text')}" for row in history
            ))
        attempts = block.get("attempts") or {}
        if attempts:
            lines.append("attempts:")
            shown = list(attempts.values())
            for attempt in shown[:12]:
                result = attempt.get("result")
                suffix = f" => {result}" if result else ""
                lines.append(
                    f"- {attempt.get('attempt_id')} [{attempt.get('status')}]: "
                    f"{attempt.get('method')}{suffix}"
                )
            if len(shown) > 12:
                lines.append(f"- ({len(shown) - 12} older attempts omitted)")
        else:
            lines.append("attempts: (none registered)")
        lines.append("")


def _fence_shape(document: dict, obligation: dict, pending: list[str]) -> list[str]:
    """按 ref 类型给出可抄写的操作。next 的配对 set_next_experiment 放在同一围栏里。"""
    closure_id = obligation.get("closure_id")
    hypotheses = document.get("hypotheses") or {}
    ops = []
    for ref in pending:
        if "/next@" in ref:
            hypothesis_id = ref.split("/next@", 1)[0]
            hypothesis = hypotheses.get(hypothesis_id) if isinstance(hypotheses, dict) else None
            if not isinstance(hypothesis, dict):
                hypothesis = {}
            ops.append({
                "op": "classify_target",
                "closure_id": closure_id,
                "ref": ref,
                "classification": "<replace_next>",
            })
            ops.append({
                "op": "set_next_experiment",
                "hypothesis_id": hypothesis_id,
                "observed_replace_revision": hypothesis.get("replace_revision", 0),
                "next_discriminating_experiment": hypothesis.get("next_discriminating_experiment") or "",
            })
        else:
            ops.append({
                "op": "classify_target",
                "closure_id": closure_id,
                "ref": ref,
                "classification": "<provisional_status|scope_unchanged|unaffected>",
            })
    payload = json.dumps({"update_id": "<new-slug>", "ops": ops}, ensure_ascii=False, indent=2)
    return [
        "## Fence",
        "Emit this one ledger fence. Replace update_id and each classification placeholder.",
        "```ledger",
        payload,
        "```",
        "",
    ]
