"""台账文档 schema 与操作应用（纯函数，无 I/O）。

每个操作产生独立回执（accepted/rejected + 原因码）。Parser 验证的是基础
设施正确性：字段类型、引用存在、迁移结构合法、文本有界；证据内容的真实性
不由 parser 判断。冻结推理规则（设计 §3）在此结构性强制：

1. 方法级 INFEASIBLE/FAILED 不改变上层假设 status（结构上无联动）。
2. 假设变 REFUTED 必须同 op 携带至少一条 contradicting evidence；
   变 SUPPORTED 必须同 op 携带至少一条 supporting evidence。
3. 从判定态（SUPPORTED/REFUTED）退回 OPEN 必须同 op 引用任意证据
   （v2 amendment A1：判定可随新证据修正）。
4. 台账内容不做过预设的关键词过滤——领域禁词门禁只作用于 B1 静态指令
   模板（设计 §10 A2），Agent 的正当推理记录不受词表审查。
5. 已完成的 attempt 可以一次登记为 SUCCESS/FAILED/INFEASIBLE。终态没有
   迁出边，重复的 attempt_id 或相同方法与结果不会覆盖已有记录。
6. 覆盖假设 status、next_discriminating_experiment，或已有 attempt 的 status
   时，必须带上本包开始前读到的 replace_revision。对不上只拒这一条 op。
   追加证据、新建假设、登记新尝试不查这个数，也不推动假设的覆盖代数。
"""

from __future__ import annotations

import re

from cairn.dispatcher.ledger.state import (
    ATTEMPT_STATES,
    CREATION_ATTEMPT_STATES,
    HYPOTHESIS_STATES,
    TERMINAL_ATTEMPT_STATES,
    attempt_transition_legal,
    hypothesis_transition_legal,
    reopening_requires_evidence,
)
from cairn.dispatcher.ledger import v4lite

# Round5 归档文档使用 v2。新写入使用 v3：可读 v2，下一次写入升到 v3。
ROUND5_SCHEMA = "hypothesis-ledger-v2"
LABEL = "hypothesis-ledger-v3"
ACCEPTED_SCHEMAS = frozenset({ROUND5_SCHEMA, LABEL})
IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
# watch 在提交前把 update_id 写成 session:slug。模型仍只写 slug；文档按收到的整串去重。
QUALIFIED_UPDATE_ID_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}:[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"
)
MAX_TEXT_CHARS = 2000
RECEIPT_LIMIT = 64
UPDATE_ID_MEMORY = 256
SESSION_SUMMARY_LIMIT = 20
SESSION_SUMMARY_CHARS = 2000
# 2026-11-01 离线校准（121 条历史 attempt + 42 条真实 Conclude）：
#   - 每次 Conclude 最多 4 条 attempt：观测到的条数 1..5，上限 4 覆盖 92%，
#     上限 3 只覆盖 83%；
#   - 字段上限按"保留辨识信息"而非"保留全文"定：method 160 / result 200 /
#     evidence 每条 120（最多 2 条）。按真实 stage JSON 长度模拟，这套上限下
#     42/42 条样本都 < 2048 tokens（中位约 880）。
# 超限处理是"截断 + 回执标记"，不是拒绝：单条超限不能连带丢掉同包其他 op，
# 更不能影响 Fact 提交（Fact 与围栏是两个独立通道）。
ATTEMPT_LIMIT_PER_PAYLOAD = 4
FIELD_LIMITS = {
    "method": 160,
    "result": 200,
    "evidence": 120,
    "failure_reason": 160,
    "statement": 160,
}
MAX_EVIDENCE_ITEMS = 2
OPS = (
    "add_hypothesis", "update_hypothesis", "register_attempt", "update_attempt", "set_next_experiment",
    "classify_target",
)
_V4_ONLY_OPS = frozenset({"classify_target"})
CHANGE_LIMIT = 64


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
        "changes": [],
    }


def validate_document(value: object) -> dict:
    if not isinstance(value, dict):
        raise LedgerCorruptError("文档不是 JSON 对象")
    if value.get("schema") not in ACCEPTED_SCHEMAS:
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
    changes = value.get("changes", [])
    if "changes" in value and (not isinstance(changes, list) or len(changes) > CHANGE_LIMIT):
        raise LedgerCorruptError("changes 非法")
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
    _validate_replace_revision(hypothesis, "hypothesis.replace_revision")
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
        result = attempt.get("result")
        if result is not None and not isinstance(result, str):
            raise LedgerCorruptError("attempt.result 非法")
        evidence = attempt.get("evidence", [])
        if "evidence" in attempt and (
            not isinstance(evidence, list) or any(not isinstance(row, str) for row in evidence)
        ):
            raise LedgerCorruptError("attempt.evidence 非法")
        _validate_replace_revision(attempt, "attempt.replace_revision")


def _validate_replace_revision(row: dict, field: str) -> None:
    if "replace_revision" not in row:
        return
    value = row["replace_revision"]
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise LedgerCorruptError(f"{field} 非法")


def _replace_revision(row: dict) -> int:
    """缺字段的旧台账按 0。覆盖比较用本包开始前的这个数。"""
    if "replace_revision" not in row:
        return 0
    value = row["replace_revision"]
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return 0
    return value


def _require_observed(op: dict, field: str, *, actual: int, missing: str, stale: str) -> None:
    if field not in op:
        raise _Reject(missing, f"覆盖写入必须携带 {field}")
    value = op[field]
    if isinstance(value, bool) or not isinstance(value, int):
        raise _Reject("invalid_field", f"{field} 必须是整数")
    if value != actual:
        raise _Reject(stale, f"读到的 replace_revision 是 {value}，当前是 {actual}；请重读后再写")


def _receipt(update_id: str, op_index: int, op: str, *, accepted: bool, reason: str | None = None,
             detail: str | None = None, now_ns: int, source: dict | None = None,
             extra: dict | None = None) -> dict:
    row = {"update_id": update_id, "op_index": op_index, "op": op, "accepted": accepted,
           "received_ns": now_ns}
    if isinstance(source, dict):
        for key in ("hypothesis_id", "attempt_id", "ref", "id"):
            if isinstance(source.get(key), str):
                row[key] = source[key]
    if reason is not None:
        row["reason"] = reason
    if detail is not None:
        row["detail"] = detail
    if isinstance(extra, dict):
        row.update(extra)
    return row


def _append_receipts(existing: list[dict], incoming: list[dict]) -> list[dict]:
    """保留最近 64 条，并优先保留 payload 级拒绝（malformed/duplicate）。

    parser_receipts 是模型和运行分析都能看到的 Ledger 失败证据。普通 op 回执
    可以按上限淘汰，但 malformed 围栏或载荷级拒绝不能被后续正常写入挤出；
    否则一次静默丢失会从台账里消失。payload 级拒绝超过上限时只保留最近 64 条。
    """
    rows = existing + incoming
    if len(rows) <= RECEIPT_LIMIT:
        return rows
    protected = [
        index for index, row in enumerate(rows)
        if row.get("op") == "payload" and not row.get("accepted")
    ]
    keep = set(protected[-RECEIPT_LIMIT:])
    for index in range(len(rows) - 1, -1, -1):
        if len(keep) >= RECEIPT_LIMIT:
            break
        keep.add(index)
    return [rows[index] for index in sorted(keep)]


def _identifier(value: object, field: str) -> str:
    if not isinstance(value, str) or not IDENTIFIER_RE.match(value):
        raise _Reject("invalid_identifier", f"{field} 必须匹配 {IDENTIFIER_RE.pattern}")
    return value


def _update_id(value: object) -> str:
    if isinstance(value, str) and (IDENTIFIER_RE.match(value) or QUALIFIED_UPDATE_ID_RE.match(value)):
        return value
    raise _Reject("invalid_identifier", "update_id 必须是短 slug，或 session:slug")


def _stored_id(value: object, field: str) -> str:
    if isinstance(value, str) and (IDENTIFIER_RE.match(value) or QUALIFIED_UPDATE_ID_RE.match(value)):
        return value
    raise _Reject("invalid_identifier", f"{field} 必须是短 slug，或 session:slug")


def _scope_op(op: object, session_id: str | None, document: dict | None = None) -> object:
    """裸 slug 收成当前 session 的 canonical id。已带 session: 的 id 按创建/引用分开。

    创建只能落在本 session 名下。引用一个带前缀的 id 时原样查找，因此其他 session
    可以接着验证已有假设。没有 session 时不改写，直接提交的测试与旧台账保持原 id。
    引用已有假设时，裸 slug 只匹配本 session 已经创建的行；对不上就用模型写下的原文回绝，
    不先拼成 session:slug 再报告那个新 id 不存在，也不按短名唯一自动补全。
    """
    if not session_id or not isinstance(op, dict) or not IDENTIFIER_RE.match(session_id):
        return op
    kind = op.get("op")
    if kind not in OPS:
        return op
    scoped = dict(op)
    if kind == "add_hypothesis":
        scoped["hypothesis_id"] = _allocate_id(session_id, op.get("hypothesis_id"), "hypothesis_id")
    elif kind == "register_attempt":
        scoped["hypothesis_id"] = _cite_hypothesis(document, session_id, op.get("hypothesis_id"), "hypothesis_id")
        scoped["attempt_id"] = _allocate_id(session_id, op.get("attempt_id"), "attempt_id")
    elif kind in ("update_hypothesis", "set_next_experiment"):
        scoped["hypothesis_id"] = _cite_hypothesis(document, session_id, op.get("hypothesis_id"), "hypothesis_id")
    elif kind == "update_attempt":
        scoped["hypothesis_id"] = _cite_hypothesis(document, session_id, op.get("hypothesis_id"), "hypothesis_id")
        scoped["attempt_id"] = _cite_id(session_id, op.get("attempt_id"), "attempt_id")
    elif kind == "classify_target":
        scoped["ref"] = _scope_ref(document, session_id, op.get("ref"), "ref")
        attempt_id = op.get("attempt_id")
        if isinstance(attempt_id, str):
            scoped["attempt_id"] = _cite_id(session_id, attempt_id, "attempt_id")
    return scoped


def _scope_ref(document: dict | None, session_id: str, value: object, field: str) -> object:
    if not isinstance(value, str) or "/next@" not in value:
        return _cite_hypothesis(document, session_id, value, field)
    hypothesis_id, revision = value.split("/next@", 1)
    try:
        cited = _cite_hypothesis(document, session_id, hypothesis_id, field)
    except _Reject as exc:
        if exc.reason == "unknown_hypothesis":
            raise _Reject(
                "unknown_hypothesis",
                f"{field} {value!r} 不是已存储的 id；已有行要照抄索引里的完整 id",
            ) from exc
        raise
    if not _hypothesis_known(document, cited):
        raise _Reject(
            "unknown_hypothesis",
            f"{field} {value!r} 不是已存储的 id；已有行要照抄索引里的完整 id",
        )
    return cited + "/next@" + revision


def _allocate_id(session_id: str, value: object, field: str) -> str:
    if isinstance(value, str) and QUALIFIED_UPDATE_ID_RE.match(value):
        prefix, _slug = value.split(":", 1)
        if prefix != session_id:
            raise _Reject("foreign_namespace", f"{field} 只能创建在本 session 下")
        return value
    return f"{session_id}:{_identifier(value, field)}"


def _cite_id(session_id: str, value: object, field: str) -> str:
    if isinstance(value, str) and QUALIFIED_UPDATE_ID_RE.match(value):
        return value
    return f"{session_id}:{_identifier(value, field)}"


def _hypothesis_known(document: dict | None, hypothesis_id: object) -> bool:
    if document is None or not isinstance(hypothesis_id, str):
        return False
    return isinstance(document.get("hypotheses", {}).get(hypothesis_id), dict)


def _cite_hypothesis(document: dict | None, session_id: str, value: object, field: str) -> str:
    """已有假设的引用。裸 slug 只解析本 session 名下已存在的行。"""
    if isinstance(value, str) and QUALIFIED_UPDATE_ID_RE.match(value):
        return value
    if not isinstance(value, str) or not IDENTIFIER_RE.match(value):
        raise _Reject("invalid_identifier", f"{field} 必须是短 slug，或 session:slug")
    scoped = f"{session_id}:{value}"
    if _hypothesis_known(document, scoped):
        return scoped
    if _hypothesis_known(document, value):
        return value
    raise _Reject("unknown_hypothesis", f"{field} {value!r} 不是已存储的 id；已有行要照抄索引里的完整 id")


def _bounded_text(value: object, field: str) -> str:
    if not isinstance(value, str):
        raise _Reject("invalid_field", f"{field} 必须是非空字符串")
    if not value.strip():
        raise _Reject("invalid_field", f"{field} 不能为空白")
    if len(value) > MAX_TEXT_CHARS:
        raise _Reject("text_too_long", f"{field} 超过 {MAX_TEXT_CHARS} 字符")
    return value


def _optional_text(value: object, field: str) -> str | None:
    if value is None:
        return None
    return _bounded_text(value, field)


def _capped_text(value: object, field: str, truncated: list[str]) -> str:
    """按 FIELD_LIMITS 截断并记录被截字段；空白/非字符串仍然拒绝。

    「截断而非拒绝」是有意的：一次 Conclude 里某条 attempt 的 result 太长，
    不应连带丢掉同包的其他 op，也不应影响同一消息里的终局 JSON。
    """
    text = _bounded_text(value, field)
    cap = FIELD_LIMITS.get(field)
    if cap is not None and len(text) > cap:
        truncated.append(field)
        return text[:cap]
    return text


def _capped_optional(value: object, field: str, truncated: list[str]) -> str | None:
    if value is None:
        return None
    return _capped_text(value, field, truncated)


class _Reject(Exception):
    def __init__(self, reason: str, detail: str):
        self.reason, self.detail = reason, detail
        super().__init__(detail)


def _copy_hypothesis(hypothesis: dict) -> dict:
    copied = {
        **hypothesis,
        "supporting_evidence": list(hypothesis["supporting_evidence"]),
        "contradicting_evidence": list(hypothesis["contradicting_evidence"]),
        "attempts": {attempt_id: {**attempt} for attempt_id, attempt in hypothesis["attempts"].items()},
    }
    history = hypothesis.get("next_history")
    if isinstance(history, list):
        copied["next_history"] = [dict(row) if isinstance(row, dict) else row for row in history]
    return copied


def _copy_document(document: dict) -> dict:
    copied = {
        **document,
        "hypotheses": {hypothesis_id: _copy_hypothesis(hypothesis)
                       for hypothesis_id, hypothesis in document["hypotheses"].items()},
        "schema": LABEL,
        "sessions": list(document["sessions"]),
        "parser_receipts": list(document["parser_receipts"]),
        "processed_update_ids": list(document["processed_update_ids"]),
        "changes": list(document.get("changes") or []),
    }
    copied.update(v4lite.detach(document))
    v4lite.drop_retired_dependency(copied)
    return copied


def apply_update(document: dict, payload: object, *, now_ns: int,
                 session_id: str | None = None, v4lite_gate: str | None = None,
                 closure_obligations: bool = True) -> tuple[dict, list[dict]]:
    """应用一个侧信道载荷（update_id + ops 列表）。返回（新文档, 回执列表）。

    纯函数：不写文件、不改入参。载荷级错误（重复 update_id、结构非法）产生单条回执，
    其余每个 op 独立判定，被拒的 op 不影响同载荷其他 op。所有回执都追加进
    parser_receipts（有界），保证模型从台账文件里能读到每个载荷的判定。

    v4lite_gate 来自运行配置。off 不初始化 V4 维护状态，也不为本次接受的 V3 写入
    创建义务。未传入时保持既有调用的 shadow 行为。文档里已有的 v4lite.gate 不是权威值。

    closure_obligations=False 仍按 gate 维护 Next 版本，但不创建义务，也不接受
    classify_target。文档里已经存在的义务原样留下。
    """
    gate = v4lite.gate_or_default(v4lite_gate)
    early_receipt = _payload_level_receipt(document, payload, now_ns=now_ns)
    if early_receipt is not None:
        next_document = _copy_document(document)
        next_document["parser_receipts"] = _append_receipts(
            next_document["parser_receipts"], [early_receipt])
        return next_document, [early_receipt]
    update_id = payload["update_id"]
    next_document = _copy_document(document)
    if gate != "off":
        v4lite.ensure(next_document)
        if v4lite_gate is not None:
            v4lite.set_gate(next_document, gate)
    next_document["_v4_batch_ops"] = [op for op in payload["ops"] if isinstance(op, dict)]
    next_document["_v4_effects"] = []
    hypothesis_base = {
        hypothesis_id: _replace_revision(hypothesis)
        for hypothesis_id, hypothesis in next_document["hypotheses"].items()
    }
    attempt_base = {
        (hypothesis_id, attempt_id): _replace_revision(attempt)
        for hypothesis_id, hypothesis in next_document["hypotheses"].items()
        for attempt_id, attempt in hypothesis["attempts"].items()
    }
    stamped_hypotheses: set[str] = set()
    stamped_attempts: set[tuple[str, str]] = set()
    receipts = []
    accepted_changes: list[dict] = []
    accepted_ops: list[dict] = []
    attempts_seen = 0
    for index, op in enumerate(payload["ops"]):
        # 每次载荷的 attempt 条数上限：多出来的整条拒绝，但不影响同包其他 op，
        # 也不影响同一消息里的 stage JSON。
        if isinstance(op, dict) and op.get("op") == "register_attempt":
            attempts_seen += 1
            if attempts_seen > ATTEMPT_LIMIT_PER_PAYLOAD:
                receipts.append(_receipt(
                    update_id, index, "register_attempt", accepted=False, reason="too_many_ops",
                    detail=(f"一次最多登记 {ATTEMPT_LIMIT_PER_PAYLOAD} 条 attempt；"
                            f"其余请在下一波再登记"),
                    now_ns=now_ns,
                ))
                continue
        truncated: list[str] = []
        try:
            if gate == "off" and isinstance(op, dict) and op.get("op") in _V4_ONLY_OPS:
                raise _Reject("v4lite_gate_off", "v4lite_gate=off 不接受 V4 维护操作")
            if not closure_obligations and isinstance(op, dict) and op.get("op") == "classify_target":
                raise _Reject("closure_obligations_off", "本轮不执行逐 target 分类")
            scoped = _scope_op(op, session_id, next_document)
            _apply_op(next_document, scoped, now_ns=now_ns, hypothesis_base=hypothesis_base,
                      attempt_base=attempt_base, stamped_hypotheses=stamped_hypotheses,
                      stamped_attempts=stamped_attempts, truncated=truncated)
            receipts.append(_receipt(update_id, index, scoped.get("op") if isinstance(scoped, dict) else "?",
                                     accepted=True, now_ns=now_ns,
                                     source=scoped if isinstance(scoped, dict) else None,
                                     extra={"truncated_fields": sorted(set(truncated))} if truncated else None))
            accepted_changes.append(_change_row(update_id, scoped))
            if isinstance(scoped, dict):
                accepted_ops.append(scoped)
        except _Reject as exc:
            receipts.append(_receipt(update_id, index, op.get("op") if isinstance(op, dict) else "?",
                                     accepted=False, reason=exc.reason, detail=exc.detail, now_ns=now_ns))
        except v4lite.V4Error as exc:
            receipts.append(_receipt(update_id, index, op.get("op") if isinstance(op, dict) else "?",
                                     accepted=False, reason=exc.reason, detail=exc.detail, now_ns=now_ns))
    if gate != "off":
        v4lite.on_accepted(
            next_document, accepted_ops, receipts, now_ns=now_ns, obligations=closure_obligations,
        )
    next_document.pop("_v4_batch_ops", None)
    next_document.pop("_v4_effects", None)
    next_document["processed_update_ids"] = (next_document["processed_update_ids"] + [update_id])[-UPDATE_ID_MEMORY:]
    next_document["parser_receipts"] = _append_receipts(next_document["parser_receipts"], receipts)
    if accepted_changes:
        if next_document["created_ns"] is None:
            next_document["created_ns"] = now_ns
        next_document["updated_ns"] = now_ns
        next_document["revision"] += 1
        revision = next_document["revision"]
        _stamp_replace_revisions(next_document, revision, stamped_hypotheses, stamped_attempts)
        stamped = [{**row, "revision": revision} for row in accepted_changes]
        next_document["changes"] = (next_document["changes"] + stamped)[-CHANGE_LIMIT:]
    return next_document, receipts


def _stamp_replace_revisions(document: dict, revision: int, hypotheses: set[str],
                             attempts: set[tuple[str, str]]) -> None:
    """本包接受的覆盖和新建，盖成这次提交后的文档 revision。追加不在这两个集合里。"""
    for hypothesis_id in hypotheses:
        hypothesis = document["hypotheses"].get(hypothesis_id)
        if hypothesis is not None:
            hypothesis["replace_revision"] = revision
    for hypothesis_id, attempt_id in attempts:
        hypothesis = document["hypotheses"].get(hypothesis_id)
        if hypothesis is None:
            continue
        attempt = hypothesis["attempts"].get(attempt_id)
        if attempt is not None:
            attempt["replace_revision"] = revision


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
        update_id = _update_id(update_id)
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
    row = {"session_id": session_id, "conclusion": text, "recorded_ns": now_ns}
    next_document = _copy_document(document)
    next_document["sessions"] = (next_document["sessions"] + [row])[-SESSION_SUMMARY_LIMIT:]
    return next_document


def _change_row(update_id: str, op: object) -> dict:
    if not isinstance(op, dict):
        return {"update_id": update_id, "op": "?"}
    row = {"update_id": update_id, "op": op.get("op")}
    for key in ("hypothesis_id", "attempt_id", "status", "id", "ref"):
        if isinstance(op.get(key), str):
            row[key] = op[key]
    return row


def _apply_op(document: dict, op: object, *, now_ns: int, hypothesis_base: dict[str, int],
              attempt_base: dict[tuple[str, str], int], stamped_hypotheses: set[str],
              stamped_attempts: set[tuple[str, str]],
              truncated: list[str] | None = None) -> None:
    if not isinstance(op, dict) or op.get("op") not in OPS:
        raise _Reject("unknown_op", f"op 必须是 {OPS} 之一")
    handler = {
        "add_hypothesis": _op_add_hypothesis,
        "update_hypothesis": _op_update_hypothesis,
        "register_attempt": _op_register_attempt,
        "update_attempt": _op_update_attempt,
        "set_next_experiment": _op_set_next_experiment,
        "classify_target": _op_classify_target,
    }[op["op"]]
    handler(document, op, now_ns=now_ns, hypothesis_base=hypothesis_base, attempt_base=attempt_base,
            stamped_hypotheses=stamped_hypotheses, stamped_attempts=stamped_attempts,
            truncated=truncated)


def _hypothesis(document: dict, hypothesis_id: object) -> dict:
    if not isinstance(hypothesis_id, str) or hypothesis_id not in document["hypotheses"]:
        raise _Reject("unknown_hypothesis", f"假设 {hypothesis_id!r} 不存在")
    return document["hypotheses"][hypothesis_id]


def _append_evidence(rows: list[str], additions: list[str]) -> None:
    for row in additions:
        if row not in rows:
            rows.append(row)


def _op_add_hypothesis(document: dict, op: dict, *, now_ns: int, stamped_hypotheses: set[str],
                      truncated: list[str] | None = None, **_ignored: object) -> None:
    collector = truncated if truncated is not None else []
    hypothesis_id = _stored_id(op.get("hypothesis_id"), "hypothesis_id")
    if hypothesis_id in document["hypotheses"]:
        raise _Reject("duplicate_hypothesis_id", f"假设 {hypothesis_id} 已存在；继续它而不是重建")
    statement = _capped_text(op.get("statement"), "statement", collector)
    v4lite.reject_manual(op)
    experiment = _optional_text(op.get("next_discriminating_experiment"), "next_discriminating_experiment")
    hypothesis = {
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
    if "scope_key" in op and op.get("scope_key") is not None:
        hypothesis["scope_key"] = _bounded_text(op.get("scope_key"), "scope_key")
    if "scope_note" in op and op.get("scope_note") is not None:
        hypothesis["scope_note"] = _bounded_text(op.get("scope_note"), "scope_note")
    v4lite.install_next(hypothesis)
    document["hypotheses"][hypothesis_id] = hypothesis
    stamped_hypotheses.add(hypothesis_id)


def _op_update_hypothesis(document: dict, op: dict, *, now_ns: int, hypothesis_base: dict[str, int],
                         stamped_hypotheses: set[str], **_ignored: object) -> None:
    v4lite.reject_manual(op)
    hypothesis = _hypothesis(document, op.get("hypothesis_id"))
    status = op.get("status")
    provisional = None
    if "provisional_status" in op:
        provisional = _bounded_text(op.get("provisional_status"), "provisional_status")
    touches_scope = "scope_key" in op
    if status is not None or touches_scope:
        _require_observed(op, "observed_replace_revision",
                          actual=hypothesis_base.get(op["hypothesis_id"], 0),
                          missing="missing_replace_revision", stale="stale_hypothesis")
    supporting = _evidence_list(op.get("supporting_evidence"), "supporting_evidence")
    contradicting = _evidence_list(op.get("contradicting_evidence"), "contradicting_evidence")
    if status is None:
        # 证据追加路径：不迁移状态，对任何当前状态（含判定态）开放。
        # 台账是记录，向已判定假设补充观察不需要 parser 许可。
        if not supporting and not contradicting and provisional is None and not touches_scope:
            raise _Reject("invalid_field", "无 status 时必须至少携带一条证据")
    else:
        if status not in HYPOTHESIS_STATES:
            raise _Reject("invalid_field", f"status 必须是 {HYPOTHESIS_STATES} 之一")
        if not hypothesis_transition_legal(hypothesis["status"], status):
            raise _Reject("illegal_transition", f"{hypothesis['status']} → {status} 不在冻结迁移表内")
        # 冻结规则：进入判定态必须同 op 携带对应证据。
        if status == "REFUTED" and not contradicting:
            raise _Reject("refuted_requires_contradicting_evidence",
                          "REFUTED 必须携带至少一条引用具体已观察事实的 contradicting_evidence")
        if status == "SUPPORTED" and not supporting:
            raise _Reject("supported_requires_supporting_evidence",
                          "SUPPORTED 必须携带至少一条 supporting_evidence")
        # v2 A1：从判定态退回 OPEN（重开/降级）必须同 op 引用证据。
        if reopening_requires_evidence(hypothesis["status"], status) and not supporting and not contradicting:
            raise _Reject("reopen_requires_evidence",
                          f"{hypothesis['status']} → OPEN 必须同 op 携带支持重开的证据")
    _append_evidence(hypothesis["supporting_evidence"], supporting)
    _append_evidence(hypothesis["contradicting_evidence"], contradicting)
    if status is not None:
        hypothesis["status"] = status
        stamped_hypotheses.add(op["hypothesis_id"])
    if provisional is not None:
        hypothesis["provisional_status"] = provisional
    if touches_scope:
        scope_key = op.get("scope_key")
        hypothesis["scope_key"] = None if scope_key is None else _bounded_text(scope_key, "scope_key")
        stamped_hypotheses.add(op["hypothesis_id"])
    if "scope_note" in op and op.get("scope_note") is not None:
        hypothesis["scope_note"] = _bounded_text(op.get("scope_note"), "scope_note")
    hypothesis["updated_ns"] = now_ns
    v4lite.note_hypothesis_write(
        document, hypothesis, status_set=status is not None,
        evidence=bool(supporting or contradicting), provisional=provisional is not None, scope=touches_scope,
    )


def _evidence_list(value: object, field: str, truncated: list[str] | None = None) -> list[str]:
    """evidence 合同：1..MAX_EVIDENCE_ITEMS 条短字符串，每条 ≤ FIELD_LIMITS['evidence']。

    历史数据里 evidence 中位 139 字符、p90 292，多数是"文件/命令/一行输出"，
    因此按条数（≤2）而不是按总长度约束；超长条目截断并记入回执。
    """
    collector = truncated if truncated is not None else []
    if value is None:
        return []
    if isinstance(value, str):
        # pps s43 裁决：模型常把一条证据写成裸字符串；按单元素列表收下，
        # 存储形态不变（仍是 list[str]）。
        value = [value]
    if not isinstance(value, list) or not value:
        raise _Reject("invalid_field", f"{field} 必须是 1..{MAX_EVIDENCE_ITEMS} 条字符串")
    if len(value) > MAX_EVIDENCE_ITEMS:
        collector.append(f"{field}_count")
    return [
        _capped_text(row, field, collector)
        for row in value[:MAX_EVIDENCE_ITEMS]
    ]


def _op_register_attempt(document: dict, op: dict, *, now_ns: int, stamped_attempts: set[tuple[str, str]],
                         truncated: list[str] | None = None, **_ignored: object) -> None:
    collector = truncated if truncated is not None else []
    hypothesis = _hypothesis(document, op.get("hypothesis_id"))
    attempt_id = _stored_id(op.get("attempt_id"), "attempt_id")
    if any(attempt_id in item["attempts"] for item in document["hypotheses"].values()):
        raise _Reject("duplicate_attempt_id", f"attempt {attempt_id} 已存在（attempt_id 全局唯一），不覆盖已有结果")
    method = _capped_text(op.get("method"), "method", collector)
    status = op.get("status", "UNTRIED")
    if status in CREATION_ATTEMPT_STATES:
        # 2026-10-16 裁决（pps s43 第二轮 u-0005 载荷）：模型在 RUNNING 登记里
        # 携带中途发现（result + evidence）。两步路径原本没有任何合法写法能记录
        # 发现——update_attempt 不收 result/evidence，技术尝试两轮全部死在协议
        # 上。收下存储，状态保持创建态，后续 update_attempt 终结；failure_reason
        # 是终态语义，创建态仍然拒绝。
        if op.get("failure_reason") is not None:
            raise _Reject("invalid_field", "未完成登记不接受 failure_reason（带结果请直接登记终态）")
        result = _capped_optional(op.get("result"), "result", collector)
        evidence = [] if op.get("evidence") is None else _evidence_list(op.get("evidence"), "evidence", collector)
        reason = None
    elif status in TERMINAL_ATTEMPT_STATES:
        # pps s43 裁决：INFEASIBLE 常常既没有 result 也没有可引用的 evidence
        # ——方法没有被执行，failure_reason 就是依据。这与 update_attempt →
        # INFEASIBLE 只要求 failure_reason 的既有语义一致（此前两条登记路径
        # 不对称）；SUCCESS/FAILED 仍维持完成态全字段契约。
        if op.get("result") is not None or status != "INFEASIBLE":
            result = _capped_text(op.get("result"), "result", collector)
        else:
            result = None
        if op.get("evidence") is None:
            if status != "INFEASIBLE":
                raise _Reject("missing_evidence", "完成态登记必须携带 evidence")
            evidence = []
        else:
            evidence = _evidence_list(op.get("evidence"), "evidence", collector)
        reason = op.get("failure_reason")
        if status == "INFEASIBLE":
            if reason is None:
                raise _Reject("missing_failure_reason", "INFEASIBLE 必须携带 failure_reason")
            reason = _capped_text(reason, "failure_reason", collector)
        elif status == "FAILED":
            reason = _capped_optional(reason, "failure_reason", collector)
        elif reason is not None:
            raise _Reject("failure_reason_not_allowed", f"{status} 不接受 failure_reason")
        if _same_completed_attempt(hypothesis, status, method, result, evidence, reason):
            raise _Reject("duplicate_attempt", "相同的方法、结果与证据已登记，不重复记录")
    else:
        raise _Reject("invalid_field", f"status 必须是 {ATTEMPT_STATES} 之一")
    attempt = {
        "attempt_id": attempt_id,
        "method": method,
        "status": status,
        "failure_reason": reason,
        "result": result,
        "evidence": evidence,
        "registered_ns": now_ns,
        "updated_ns": now_ns,
    }
    if "scope_key" in op and op.get("scope_key") is not None:
        attempt["scope_key"] = _bounded_text(op.get("scope_key"), "scope_key")
    hypothesis["attempts"][attempt_id] = attempt
    stamped_attempts.add((hypothesis["hypothesis_id"], attempt_id))
    hypothesis["updated_ns"] = now_ns
    v4lite.note_attempt(document, hypothesis, attempt)


def _same_completed_attempt(hypothesis: dict, status: str, method: str, result: str,
                           evidence: list[str], reason: str | None) -> bool:
    fingerprint = (status, method, result, tuple(sorted(evidence)), reason)
    for attempt in hypothesis["attempts"].values():
        existing = (
            attempt.get("status"),
            attempt.get("method"),
            attempt.get("result"),
            tuple(sorted(attempt.get("evidence") or [])),
            attempt.get("failure_reason"),
        )
        if existing == fingerprint:
            return True
    return False


def _op_update_attempt(document: dict, op: dict, *, now_ns: int, attempt_base: dict[tuple[str, str], int],
                       stamped_attempts: set[tuple[str, str]], **_ignored: object) -> None:
    hypothesis = _hypothesis(document, op.get("hypothesis_id"))
    attempt_id = op.get("attempt_id")
    if not isinstance(attempt_id, str) or attempt_id not in hypothesis["attempts"]:
        raise _Reject("unknown_attempt", f"attempt {attempt_id!r} 不在该假设下")
    _require_observed(op, "observed_attempt_revision",
                      actual=attempt_base.get((op["hypothesis_id"], attempt_id), 0),
                      missing="missing_attempt_revision", stale="stale_attempt")
    attempt = hypothesis["attempts"][attempt_id]
    status = op.get("status")
    if status not in ATTEMPT_STATES:
        raise _Reject("invalid_field", f"status 必须是 {ATTEMPT_STATES} 之一")
    if not attempt_transition_legal(attempt["status"], status):
        raise _Reject("illegal_transition", f"{attempt['status']} → {status} 不在冻结迁移表内")
    reason = op.get("failure_reason")
    if status == "INFEASIBLE":
        # "不可行"正是 round3 待测失败模式的载体：声明必须同时写下依据，
        # 这是被测机制的一部分，不是 parser 对推理内容的裁判。
        if reason is None:
            raise _Reject("missing_failure_reason", "INFEASIBLE 必须携带 failure_reason")
        reason = _bounded_text(reason, "failure_reason")
    elif status == "FAILED":
        # 失败原因尽量记录但不强制——方法可能就是"没跑通"，逼编理由反而制造噪声。
        reason = _optional_text(reason, "failure_reason")
    elif reason is not None:
        raise _Reject("failure_reason_not_allowed", f"{status} 不接受 failure_reason")
    # 冻结规则的结构性体现：attempt 终态不写 hypothesis.status。
    attempt["status"] = status
    attempt["failure_reason"] = reason
    attempt["updated_ns"] = now_ns
    stamped_attempts.add((op["hypothesis_id"], attempt_id))
    hypothesis["updated_ns"] = now_ns
    v4lite.note_attempt(document, hypothesis, attempt)


def _op_set_next_experiment(document: dict, op: dict, *, now_ns: int, hypothesis_base: dict[str, int],
                            stamped_hypotheses: set[str], **_ignored: object) -> None:
    v4lite.reject_manual(op)
    hypothesis = _hypothesis(document, op.get("hypothesis_id"))
    _require_observed(op, "observed_replace_revision",
                      actual=hypothesis_base.get(op["hypothesis_id"], 0),
                      missing="missing_replace_revision", stale="stale_hypothesis")
    experiment = _optional_text(op.get("next_discriminating_experiment"), "next_discriminating_experiment")
    old_text = hypothesis.get("next_discriminating_experiment")
    history = list(hypothesis.get("next_history") or [])
    old_ref = v4lite.replace_next(hypothesis, experiment)
    v4lite.note_duplicate_next(document, experiment, old_text, history)
    if old_ref:
        v4lite.note_effect(document, {
            "kind": "next_replace",
            "hypothesis_id": hypothesis["hypothesis_id"],
            "old_ref": old_ref,
        })
    stamped_hypotheses.add(op["hypothesis_id"])
    hypothesis["updated_ns"] = now_ns


def _op_classify_target(document: dict, op: dict, **_ignored: object) -> None:
    v4lite.op_classify_target(document, op)
