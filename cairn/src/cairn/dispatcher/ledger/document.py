"""台账文档 schema 与操作应用（纯函数，无 I/O）。

每个操作产生独立回执（accepted/rejected + 原因码）。冻结规则在此确定性强制：

1. 方法级 INFEASIBLE/FAILED 不改变上层假设 status（结构上无联动）。
2. 假设变 REFUTED 必须携带至少一条引用具体已观察事实的 contradicting evidence。
3. SUPPORTED 必须携带至少一条 supporting evidence。
4. 文本字段过禁词表即拒绝，防止台账变成跨 session 的领域提示通道。
"""

from __future__ import annotations

import re

from cairn.dispatcher.ledger.prompt import scan_forbidden_terms
from cairn.dispatcher.ledger.state import (
    ATTEMPT_STATES,
    CREATION_ATTEMPT_STATES,
    HYPOTHESIS_STATES,
    TERMINAL_HYPOTHESIS_STATES,
    attempt_transition_legal,
    hypothesis_transition_legal,
)

LABEL = "hypothesis-ledger-v1"
IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
MAX_TEXT_CHARS = 2000
RECEIPT_LIMIT = 64
UPDATE_ID_MEMORY = 256
SESSION_SUMMARY_LIMIT = 20
SESSION_SUMMARY_CHARS = 2000
OPS = ("add_hypothesis", "update_hypothesis", "register_attempt", "update_attempt", "set_next_experiment")


class LedgerCorruptError(ValueError):
    """台账文件不是合法文档；调用方应隔离后重建。"""


def new_document(task_id: str) -> dict:
    return {
        "schema": LABEL,
        "task_id": task_id,
        "created_ns": None,
        "updated_ns": None,
        "revision": 0,
        "hypotheses": {},
        "sessions": [],
        "parser_receipts": [],
        "processed_update_ids": [],
    }


def validate_document(value: object) -> dict:
    if not isinstance(value, dict):
        raise LedgerCorruptError("文档不是 JSON 对象")
    if value.get("schema") != LABEL:
        raise LedgerCorruptError("schema 版本不符")
    if not isinstance(value.get("task_id"), str):
        raise LedgerCorruptError("task_id 缺失")
    for key in ("created_ns", "updated_ns", "revision"):
        if value.get(key) is not None and (isinstance(value.get(key), bool) or not isinstance(value.get(key), int)):
            raise LedgerCorruptError(f"{key} 非法")
    hypotheses = value.get("hypotheses")
    if not isinstance(hypotheses, dict):
        raise LedgerCorruptError("hypotheses 非法")
    for hypothesis in hypotheses.values():
        _validate_hypothesis(hypothesis)
    for key, limit in (("sessions", SESSION_SUMMARY_LIMIT), ("parser_receipts", RECEIPT_LIMIT),
                       ("processed_update_ids", UPDATE_ID_MEMORY)):
        if not isinstance(value.get(key), list) or len(value[key]) > limit:
            raise LedgerCorruptError(f"{key} 非法")
    return value


def _validate_hypothesis(hypothesis: object) -> None:
    if not isinstance(hypothesis, dict):
        raise LedgerCorruptError("hypothesis 非法")
    if hypothesis.get("status") not in HYPOTHESIS_STATES:
        raise LedgerCorruptError("hypothesis status 非法")
    for key in ("hypothesis_id", "statement"):
        if not isinstance(hypothesis.get(key), str):
            raise LedgerCorruptError(f"hypothesis.{key} 非法")
    for key in ("supporting_evidence", "contradicting_evidence"):
        rows = hypothesis.get(key)
        if not isinstance(rows, list) or any(not isinstance(row, str) for row in rows):
            raise LedgerCorruptError(f"hypothesis.{key} 非法")
    experiment = hypothesis.get("next_discriminating_experiment")
    if experiment is not None and not isinstance(experiment, str):
        raise LedgerCorruptError("next_discriminating_experiment 非法")
    attempts = hypothesis.get("attempts")
    if not isinstance(attempts, dict):
        raise LedgerCorruptError("attempts 非法")
    for attempt in attempts.values():
        if not isinstance(attempt, dict) or attempt.get("status") not in ATTEMPT_STATES:
            raise LedgerCorruptError("attempt 非法")
        for key in ("attempt_id", "method"):
            if not isinstance(attempt.get(key), str):
                raise LedgerCorruptError(f"attempt.{key} 非法")
        reason = attempt.get("failure_reason")
        if reason is not None and not isinstance(reason, str):
            raise LedgerCorruptError("attempt.failure_reason 非法")


def _receipt(update_id: str, op_index: int, op: str, *, accepted: bool, reason: str | None = None,
             detail: str | None = None, now_ns: int) -> dict:
    row = {"update_id": update_id, "op_index": op_index, "op": op, "accepted": accepted,
           "received_ns": now_ns}
    if reason is not None:
        row["reason"] = reason
    if detail is not None:
        row["detail"] = detail
    return row


def _identifier(value: object, field: str) -> str:
    if not isinstance(value, str) or not IDENTIFIER_RE.match(value):
        raise _Reject("invalid_identifier", f"{field} 必须匹配 {IDENTIFIER_RE.pattern}")
    return value


def _bounded_text(value: object, field: str) -> str:
    if not isinstance(value, str):
        raise _Reject("invalid_field", f"{field} 必须是非空字符串")
    if not value.strip():
        raise _Reject("invalid_field", f"{field} 不能为空白")
    if len(value) > MAX_TEXT_CHARS:
        raise _Reject("text_too_long", f"{field} 超过 {MAX_TEXT_CHARS} 字符")
    _assert_clean(value, field)
    return value


def _optional_text(value: object, field: str) -> str | None:
    if value is None:
        return None
    return _bounded_text(value, field)


def _assert_clean(text: str, field: str) -> None:
    terms = scan_forbidden_terms(text)
    if terms:
        raise _Reject("forbidden_term", f"{field} 含禁词 {terms[0]!r}")


class _Reject(Exception):
    def __init__(self, reason: str, detail: str):
        self.reason, self.detail = reason, detail
        super().__init__(detail)


def _copy_hypothesis(hypothesis: dict) -> dict:
    return {
        **hypothesis,
        "supporting_evidence": list(hypothesis["supporting_evidence"]),
        "contradicting_evidence": list(hypothesis["contradicting_evidence"]),
        "attempts": {attempt_id: {**attempt} for attempt_id, attempt in hypothesis["attempts"].items()},
    }


def _copy_document(document: dict) -> dict:
    return {
        **document,
        "hypotheses": {hypothesis_id: _copy_hypothesis(hypothesis)
                       for hypothesis_id, hypothesis in document["hypotheses"].items()},
        "sessions": list(document["sessions"]),
        "parser_receipts": list(document["parser_receipts"]),
        "processed_update_ids": list(document["processed_update_ids"]),
    }


def apply_update(document: dict, payload: object, *, now_ns: int) -> tuple[dict, list[dict]]:
    """应用一个侧信道载荷（update_id + ops 列表）。返回（新文档, 回执列表）。

    纯函数：不写文件、不改入参。载荷级错误（重复 update_id、结构非法）产生单条回执，
    其余每个 op 独立判定，被拒的 op 不影响同载荷其他 op。所有回执都追加进
    parser_receipts（有界），保证模型从台账文件里能读到每个载荷的判定。
    """
    early_receipt = _payload_level_receipt(document, payload, now_ns=now_ns)
    if early_receipt is not None:
        next_document = _copy_document(document)
        next_document["parser_receipts"] = (next_document["parser_receipts"] + [early_receipt])[-RECEIPT_LIMIT:]
        return next_document, [early_receipt]
    update_id = payload["update_id"]
    next_document = _copy_document(document)
    receipts = []
    accepted_any = False
    for index, op in enumerate(payload["ops"]):
        try:
            _apply_op(next_document, op, now_ns=now_ns)
            receipts.append(_receipt(update_id, index, op.get("op") if isinstance(op, dict) else "?",
                                     accepted=True, now_ns=now_ns))
            accepted_any = True
        except _Reject as exc:
            receipts.append(_receipt(update_id, index, op.get("op") if isinstance(op, dict) else "?",
                                     accepted=False, reason=exc.reason, detail=exc.detail, now_ns=now_ns))
    next_document["processed_update_ids"] = (next_document["processed_update_ids"] + [update_id])[-UPDATE_ID_MEMORY:]
    next_document["parser_receipts"] = (next_document["parser_receipts"] + receipts)[-RECEIPT_LIMIT:]
    if accepted_any:
        if next_document["created_ns"] is None:
            next_document["created_ns"] = now_ns
        next_document["updated_ns"] = now_ns
        next_document["revision"] += 1
    return next_document, receipts


def _payload_level_receipt(document: dict, payload: object, *, now_ns: int) -> dict | None:
    """载荷级不合格（整包拒绝）时返回回执，否则 None 进入逐 op 判定。"""
    if not isinstance(payload, dict):
        return _receipt("", -1, "payload", accepted=False, reason="malformed_payload", now_ns=now_ns)
    if "malformed_block" in payload:
        # 侧信道里 JSON 解析失败的块（updates.py 构造），detail 带原文片段。
        return _receipt("", -1, "payload", accepted=False, reason="malformed_payload",
                        detail=str(payload.get("malformed_block", ""))[:120], now_ns=now_ns)
    update_id = payload.get("update_id")
    try:
        update_id = _identifier(update_id, "update_id")
    except _Reject as exc:
        return _receipt(str(update_id), -1, "payload", accepted=False,
                        reason=exc.reason, detail=exc.detail, now_ns=now_ns)
    if update_id in document["processed_update_ids"]:
        return _receipt(update_id, -1, "payload", accepted=False,
                        reason="duplicate_update_id", now_ns=now_ns)
    ops = payload.get("ops")
    if not isinstance(ops, list) or not ops or len(ops) > 32:
        return _receipt(update_id, -1, "payload", accepted=False,
                        reason="malformed_payload", detail="ops 必须是 1..32 个元素的列表", now_ns=now_ns)
    return None


def record_session_summary(document: dict, *, session_id: str, conclusion: str, now_ns: int) -> dict:
    text = conclusion[:SESSION_SUMMARY_CHARS]
    terms = scan_forbidden_terms(text)
    if terms:
        # 结论摘要是注入材料，含禁词时保留原文但注记，供分析与回执审计。
        row = {"session_id": session_id, "conclusion": text, "recorded_ns": now_ns,
               "note": "forbidden_term_present", "term": terms[0]}
    else:
        row = {"session_id": session_id, "conclusion": text, "recorded_ns": now_ns}
    next_document = _copy_document(document)
    next_document["sessions"] = (next_document["sessions"] + [row])[-SESSION_SUMMARY_LIMIT:]
    return next_document


def _apply_op(document: dict, op: object, *, now_ns: int) -> None:
    if not isinstance(op, dict) or op.get("op") not in OPS:
        raise _Reject("unknown_op", f"op 必须是 {OPS} 之一")
    handler = {
        "add_hypothesis": _op_add_hypothesis,
        "update_hypothesis": _op_update_hypothesis,
        "register_attempt": _op_register_attempt,
        "update_attempt": _op_update_attempt,
        "set_next_experiment": _op_set_next_experiment,
    }[op["op"]]
    handler(document, op, now_ns=now_ns)


def _hypothesis(document: dict, hypothesis_id: object) -> dict:
    if not isinstance(hypothesis_id, str) or hypothesis_id not in document["hypotheses"]:
        raise _Reject("unknown_hypothesis", f"假设 {hypothesis_id!r} 不存在")
    return document["hypotheses"][hypothesis_id]


def _append_evidence(rows: list[str], additions: list[str]) -> None:
    for row in additions:
        if row not in rows:
            rows.append(row)


def _op_add_hypothesis(document: dict, op: dict, *, now_ns: int) -> None:
    hypothesis_id = _identifier(op.get("hypothesis_id"), "hypothesis_id")
    if hypothesis_id in document["hypotheses"]:
        raise _Reject("duplicate_hypothesis_id", f"假设 {hypothesis_id} 已存在；继续它而不是重建")
    statement = _bounded_text(op.get("statement"), "statement")
    experiment = _optional_text(op.get("next_discriminating_experiment"), "next_discriminating_experiment")
    document["hypotheses"][hypothesis_id] = {
        "hypothesis_id": hypothesis_id,
        "statement": statement,
        "status": "OPEN",
        "supporting_evidence": [],
        "contradicting_evidence": [],
        "next_discriminating_experiment": experiment,
        "attempts": {},
        "created_ns": now_ns,
        "updated_ns": now_ns,
    }


def _op_update_hypothesis(document: dict, op: dict, *, now_ns: int) -> None:
    hypothesis = _hypothesis(document, op.get("hypothesis_id"))
    supporting = _evidence_list(op.get("supporting_evidence"), "supporting_evidence")
    contradicting = _evidence_list(op.get("contradicting_evidence"), "contradicting_evidence")
    status = op.get("status")
    if status is None:
        # 证据追加路径：不迁移状态。REFUTED 假设只读。
        if hypothesis["status"] in TERMINAL_HYPOTHESIS_STATES:
            raise _Reject("refuted_hypothesis_readonly", "REFUTED 假设不可再追加证据；确有新证据时另立新假设")
        if not supporting and not contradicting:
            raise _Reject("invalid_field", "无 status 时必须至少携带一条证据")
    else:
        if status not in HYPOTHESIS_STATES:
            raise _Reject("invalid_field", f"status 必须是 {HYPOTHESIS_STATES} 之一")
        if not hypothesis_transition_legal(hypothesis["status"], status):
            raise _Reject("illegal_transition", f"{hypothesis['status']} → {status} 不在冻结迁移表内")
        # 冻结规则：REFUTED 只能由与假设本身矛盾的具体证据触发。
        if status == "REFUTED" and not contradicting:
            raise _Reject("refuted_requires_contradicting_evidence",
                          "REFUTED 必须携带至少一条引用具体已观察事实的 contradicting_evidence")
        if status == "SUPPORTED" and not supporting:
            raise _Reject("supported_requires_supporting_evidence",
                          "SUPPORTED 必须携带至少一条 supporting_evidence")
    _append_evidence(hypothesis["supporting_evidence"], supporting)
    _append_evidence(hypothesis["contradicting_evidence"], contradicting)
    if status is not None:
        hypothesis["status"] = status
    hypothesis["updated_ns"] = now_ns


def _evidence_list(value: object, field: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not value or len(value) > 16:
        raise _Reject("invalid_field", f"{field} 必须是 1..16 条字符串")
    return [_bounded_text(row, field) for row in value]


def _op_register_attempt(document: dict, op: dict, *, now_ns: int) -> None:
    hypothesis = _hypothesis(document, op.get("hypothesis_id"))
    if hypothesis["status"] in TERMINAL_HYPOTHESIS_STATES:
        raise _Reject("refuted_hypothesis_readonly", "REFUTED 假设不可登记新 attempt")
    attempt_id = _identifier(op.get("attempt_id"), "attempt_id")
    if any(attempt_id in hypothesis["attempts"] for hypothesis in document["hypotheses"].values()):
        raise _Reject("duplicate_attempt_id", f"attempt {attempt_id} 已存在（attempt_id 全局唯一）")
    method = _bounded_text(op.get("method"), "method")
    status = op.get("status", "UNTRIED")
    if status not in CREATION_ATTEMPT_STATES:
        raise _Reject("invalid_field", f"登记时 status 只能是 {sorted(CREATION_ATTEMPT_STATES)}")
    hypothesis["attempts"][attempt_id] = {
        "attempt_id": attempt_id,
        "method": method,
        "status": status,
        "failure_reason": None,
        "registered_ns": now_ns,
        "updated_ns": now_ns,
    }
    hypothesis["updated_ns"] = now_ns


def _op_update_attempt(document: dict, op: dict, *, now_ns: int) -> None:
    hypothesis = _hypothesis(document, op.get("hypothesis_id"))
    attempt_id = op.get("attempt_id")
    if not isinstance(attempt_id, str) or attempt_id not in hypothesis["attempts"]:
        raise _Reject("unknown_attempt", f"attempt {attempt_id!r} 不在该假设下")
    attempt = hypothesis["attempts"][attempt_id]
    status = op.get("status")
    if status not in ATTEMPT_STATES:
        raise _Reject("invalid_field", f"status 必须是 {ATTEMPT_STATES} 之一")
    if not attempt_transition_legal(attempt["status"], status):
        raise _Reject("illegal_transition", f"{attempt['status']} → {status} 不在冻结迁移表内")
    reason = op.get("failure_reason")
    if status in ("FAILED", "INFEASIBLE"):
        if reason is None:
            raise _Reject("missing_failure_reason", f"{status} 必须携带 failure_reason")
        reason = _bounded_text(reason, "failure_reason")
    elif reason is not None:
        raise _Reject("failure_reason_not_allowed", f"{status} 不接受 failure_reason")
    # 冻结规则的结构性体现：attempt 终态不写 hypothesis.status。
    attempt["status"] = status
    attempt["failure_reason"] = reason
    attempt["updated_ns"] = now_ns
    hypothesis["updated_ns"] = now_ns


def _op_set_next_experiment(document: dict, op: dict, *, now_ns: int) -> None:
    hypothesis = _hypothesis(document, op.get("hypothesis_id"))
    if hypothesis["status"] in TERMINAL_HYPOTHESIS_STATES:
        raise _Reject("refuted_hypothesis_readonly", "REFUTED 假设无需 next discriminating experiment")
    experiment = _optional_text(op.get("next_discriminating_experiment"), "next_discriminating_experiment")
    hypothesis["next_discriminating_experiment"] = experiment
    hypothesis["updated_ns"] = now_ns
