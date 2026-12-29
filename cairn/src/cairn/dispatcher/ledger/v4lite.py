"""Ledger V4-Lite：版本化 next 与闭环义务。

阶段 1 默认 shadow。义务会写入文档，供恢复轮读取；`apply_update` 不因
未分类义务拒绝 Ledger v3 原本合法的操作。`finish_closure` 给出是否可收尾，
`blocking` 只在 gate=enforce 且仍有 pending 时为真。

假设状态不写入 Fact。FAILED attempt 不改假设 status。一次写入只把当前假设
和它自己的 next 放进义务；没有跨假设的依赖边。
"""

from __future__ import annotations

import copy
import json
import re

GATE_SHADOW = "shadow"
GATE_ENFORCE = "enforce"
NEXT_HISTORY_LIMIT = 8
REVIEW_MARK_LIMIT = 32
DEFAULT_RETRY_LIMIT = 3
CLASSIFICATIONS = ("replace_next", "provisional_status", "scope_unchanged", "unaffected")
HYPOTHESIS_CLASSIFICATIONS = ("provisional_status", "scope_unchanged", "unaffected")
NEXT_CLASSIFICATIONS = ("replace_next",)
_NEXT_REF_RE = re.compile(r"^(.+)/next@([1-9][0-9]*)$")
_NOOP_RE = re.compile(r"^no ledger update\.?$", re.IGNORECASE)
# 归档 ledger 里没有真实依赖边。这些键只在下一次写入时从副本丢掉，
# 不回写历史运行目录。
_V4_KEYS = ("obligations", "v4lite")
_RETIRED_DEPENDENCY_KEYS = ("dependencies", "forward_index", "reverse_index")
_MANUAL_KEYS = ("next_revision", "next_history")


class V4Error(Exception):
    def __init__(self, reason: str, detail: str):
        self.reason, self.detail = reason, detail
        super().__init__(detail)


def empty_metrics() -> dict:
    return {
        "input_tokens_per_invocation": [],
        "expanded_hypotheses": [],
        "expanded_attempts": [],
        "obligation_count": [],
        "accepted_resolutions": 0,
        "resolution_attempts": 0,
        "planner_latency_ms": [],
        "closure_retry_count": 0,
        "duplicate_next_proposals": 0,
        "repeats_avoided": 0,
    }


def detach(document: dict) -> dict:
    """深拷贝 V4 容器，避免 apply_update 改到调用方持有的文档。"""
    out = {}
    for key in _V4_KEYS:
        if key in document:
            out[key] = copy.deepcopy(document[key])
    return out


def drop_retired_dependency(document: dict) -> None:
    """丢掉已停用的依赖表。调用方传入的是写入副本或当次内存视图，不是归档文件。"""
    for stale in _RETIRED_DEPENDENCY_KEYS:
        document.pop(stale, None)
    meta = document.get("v4lite")
    if isinstance(meta, dict):
        meta.pop("dependency_epoch", None)
        meta.pop("missing_edge_watch", None)


def ensure(document: dict) -> None:
    """补上 V4 字段。旧 next 字符串成为 revision 1。不为 attempt 虚构 experiment。"""
    drop_retired_dependency(document)
    meta = document.get("v4lite")
    if not isinstance(meta, dict):
        meta = {}
        document["v4lite"] = meta
    meta.setdefault("gate", GATE_SHADOW)
    meta.setdefault("closure_seq", 0)
    meta.setdefault("retry_limit", DEFAULT_RETRY_LIMIT)
    meta.setdefault("review_marks", [])
    if not isinstance(meta.get("metrics"), dict):
        meta["metrics"] = empty_metrics()
    else:
        for key, value in empty_metrics().items():
            meta["metrics"].setdefault(key, copy.deepcopy(value))
    if not isinstance(document.get("obligations"), dict):
        document["obligations"] = {}
    for hypothesis in document.get("hypotheses", {}).values():
        if not isinstance(hypothesis, dict):
            continue
        if "next_revision" not in hypothesis:
            text = hypothesis.get("next_discriminating_experiment")
            hypothesis["next_revision"] = 1 if text else 0
            hypothesis["next_history"] = []
        elif not isinstance(hypothesis.get("next_history"), list):
            hypothesis["next_history"] = []


def gate_or_default(gate: str | None) -> str:
    """运行配置没传 gate 时保持既有 shadow。off 必须由调用方显式传入。"""
    if gate is None:
        return GATE_SHADOW
    if gate not in (GATE_SHADOW, GATE_ENFORCE, "off"):
        raise V4Error("invalid_field", "v4lite_gate 必须是 off、shadow 或 enforce")
    return gate


def set_gate(document: dict, gate: str) -> None:
    if gate not in (GATE_SHADOW, GATE_ENFORCE):
        raise V4Error("invalid_field", "gate 必须是 shadow 或 enforce")
    ensure(document)
    document["v4lite"]["gate"] = gate


def reject_manual(op: dict) -> None:
    found = [key for key in _MANUAL_KEYS if key in op]
    if found:
        raise V4Error("manual_runtime_field", f"运行时字段不能由写入方提供：{', '.join(found)}")


def install_next(hypothesis: dict) -> None:
    text = hypothesis.get("next_discriminating_experiment")
    hypothesis["next_revision"] = 1 if text else 0
    hypothesis["next_history"] = []


def replace_next(hypothesis: dict, new_text: str | None) -> str | None:
    """替换当前 next。原文不变时不分配新版本。

    分类围栏会带上 set_next_experiment，并允许照抄当前 next。若照抄也升版本，
    同一次分类会把刚写上的版本再变成 Pending，形成 next@1、next@2、next@3。
    """
    old_text = hypothesis.get("next_discriminating_experiment")
    if new_text == old_text:
        return None
    old_revision = int(hypothesis.get("next_revision") or 0)
    hypothesis_id = hypothesis.get("hypothesis_id")
    old_ref = f"{hypothesis_id}/next@{old_revision}" if old_revision else None
    if old_revision:
        history = hypothesis.setdefault("next_history", [])
        history.append({"revision": old_revision, "text": old_text})
        del history[:-NEXT_HISTORY_LIMIT]
    hypothesis["next_revision"] = (old_revision + 1) if old_revision else 1
    hypothesis["next_discriminating_experiment"] = new_text
    return old_ref


def note_duplicate_next(document: dict, new_text: str | None, old_text: str | None, history: list) -> None:
    if not new_text:
        return
    prior = [old_text] if old_text else []
    prior.extend(row.get("text") for row in history)
    if new_text in prior:
        ensure(document)
        document["v4lite"]["metrics"]["duplicate_next_proposals"] += 1


def note_effect(document: dict, effect: dict) -> None:
    document.setdefault("_v4_effects", []).append(effect)


def note_attempt(document: dict, hypothesis: dict, attempt: dict) -> None:
    status = attempt.get("status")
    if status not in ("SUCCESS", "FAILED", "INFEASIBLE"):
        return
    hypothesis_scope = hypothesis.get("scope_key")
    attempt_scope = attempt.get("scope_key")
    note_effect(document, {
        "kind": "attempt",
        "hypothesis_id": hypothesis.get("hypothesis_id"),
        "attempt_id": attempt.get("attempt_id"),
        "scope_shift": bool(hypothesis_scope and attempt_scope and hypothesis_scope != attempt_scope),
    })


def note_hypothesis_write(document: dict, hypothesis: dict, *, status_set: bool,
                          evidence: bool, provisional: bool, scope: bool) -> None:
    hypothesis_id = hypothesis.get("hypothesis_id")
    if status_set:
        note_effect(document, {"kind": "status", "hypothesis_id": hypothesis_id})
    elif evidence:
        note_effect(document, {"kind": "evidence", "hypothesis_id": hypothesis_id})
    if provisional:
        note_effect(document, {"kind": "provisional", "hypothesis_id": hypothesis_id})
    if scope:
        note_effect(document, {"kind": "scope", "hypothesis_id": hypothesis_id})


def hypothesis_of(ref: str) -> str:
    match = _NEXT_REF_RE.match(ref)
    return match.group(1) if match else ref


def parse_ref(ref: object) -> tuple[str, int | None]:
    if not isinstance(ref, str) or not ref or ref.startswith("/"):
        raise V4Error("invalid_field", "ref 必须是假设 id，或 hypothesis/next@revision")
    match = _NEXT_REF_RE.match(ref)
    if match is None:
        if "/next@" in ref or ref.endswith("/next"):
            raise V4Error("invalid_field", "next 引用必须是 hypothesis/next@revision")
        return ref, None
    return match.group(1), int(match.group(2))


def _hypothesis_row(document: dict, hypothesis_id: str) -> dict:
    row = document.get("hypotheses", {}).get(hypothesis_id)
    if not isinstance(row, dict):
        raise V4Error("unknown_hypothesis", f"假设 {hypothesis_id!r} 不存在")
    return row


def _current_scope_refs(document: dict, hypothesis_id: str) -> list[str]:
    """直接受影响的引用：该假设和它的当前 next。"""
    hypothesis = document["hypotheses"][hypothesis_id]
    refs = [hypothesis_id]
    revision = int(hypothesis.get("next_revision") or 0)
    if revision and hypothesis.get("next_discriminating_experiment"):
        refs.append(f"{hypothesis_id}/next@{revision}")
    return refs


def _open_obligation(document: dict) -> dict | None:
    found = None
    for row in document.get("obligations", {}).values():
        if isinstance(row, dict) and row.get("status") == "open":
            found = row
    return found


def _add_target(obligation: dict, ref: str, *, via: str) -> None:
    for target in obligation["targets"]:
        if target.get("ref") == ref:
            return
    obligation["targets"].append({
        "ref": ref,
        "state": "pending",
        "via": via,
        "classification": None,
    })


def _ensure_obligation(document: dict, *, trigger: str, trigger_kind: str,
                       hypothesis_id: str | None, now_ns: int) -> dict:
    existing = _open_obligation(document)
    if existing is not None:
        if hypothesis_id and hypothesis_id not in existing["watch_hypotheses"]:
            existing["watch_hypotheses"].append(hypothesis_id)
        return existing
    meta = document["v4lite"]
    meta["closure_seq"] = int(meta.get("closure_seq") or 0) + 1
    closure_id = f"c{meta['closure_seq']}"
    obligation = {
        "closure_id": closure_id,
        "trigger": trigger,
        "trigger_kind": trigger_kind,
        "watch_hypotheses": [hypothesis_id] if hypothesis_id else [],
        "old_next_ref": None,
        "targets": [],
        "status": "open",
        "retry_count": 0,
        "retry_limit": meta.get("retry_limit", DEFAULT_RETRY_LIMIT),
        "failure_reason": None,
        "needs_worker_evidence": False,
        "created_ns": now_ns,
    }
    document["obligations"][closure_id] = obligation
    return obligation


def _mark_review(document: dict, hypothesis_id: str, kind: str) -> None:
    marks = document["v4lite"]["review_marks"]
    marks.append({"ref": hypothesis_id, "kind": kind})
    del marks[:-REVIEW_MARK_LIMIT]


def _refs_for_effect(document: dict, effect: dict) -> list[tuple[str, str]]:
    """返回 (ref, via)。只覆盖这次写入的假设和它当前的 next。"""
    kind = effect["kind"]
    if kind == "attempt":
        rows = [("direct", ref) for ref in _current_scope_refs(document, effect["hypothesis_id"])]
        if effect.get("scope_shift"):
            rows.extend(("scope", ref) for ref in _current_scope_refs(document, effect["hypothesis_id"]))
        return [(ref, via) for via, ref in rows]
    if kind in ("status", "scope"):
        return [(ref, kind) for ref in _current_scope_refs(document, effect["hypothesis_id"])]
    if kind == "next_replace":
        old_ref = effect.get("old_ref")
        if not old_ref:
            return []
        return [(old_ref, "next_replace")]
    return []


def _ids_match(stored: str, raw: object) -> bool:
    if not isinstance(raw, str):
        return False
    if stored == raw:
        return True
    return stored.endswith(":" + raw) or raw.endswith(":" + stored)


def _batch_has(document: dict, op_name: str, hypothesis_id: str) -> bool:
    for op in document.get("_v4_batch_ops") or []:
        if not isinstance(op, dict) or op.get("op") != op_name:
            continue
        if _ids_match(hypothesis_id, op.get("hypothesis_id")):
            return True
    return False


def _attempt_exists(document: dict, attempt_id: object) -> bool:
    if not isinstance(attempt_id, str) or not attempt_id:
        return False
    for hypothesis in document.get("hypotheses", {}).values():
        if attempt_id in (hypothesis.get("attempts") or {}):
            return True
    return False


def _reject_illegal_classification(ref: str, classification: str) -> None:
    """next 行只能 replace_next。假设行不能用 replace_next 收尾。"""
    _hypothesis_id, revision = parse_ref(ref)
    allowed = NEXT_CLASSIFICATIONS if revision is not None else HYPOTHESIS_CLASSIFICATIONS
    if classification in allowed:
        return
    kind = "next target" if revision is not None else "假设 target"
    names = "、".join(allowed)
    raise V4Error("classification_target_mismatch", f"{ref} 是{kind}，允许 {names}")


def op_classify_target(document: dict, op: dict) -> None:
    ensure(document)
    reject_manual(op)
    closure_id = op.get("closure_id")
    obligation = document.get("obligations", {}).get(closure_id)
    if not isinstance(obligation, dict) or obligation.get("status") != "open":
        raise V4Error("unknown_closure", f"没有开放的闭环 {closure_id!r}")
    ref = op.get("ref")
    if not isinstance(ref, str):
        raise V4Error("invalid_field", "ref 必须是义务 target")
    classification = op.get("classification")
    if classification not in CLASSIFICATIONS:
        raise V4Error("invalid_field", f"classification 必须是 {CLASSIFICATIONS} 之一")
    target = next((row for row in obligation["targets"] if row.get("ref") == ref and row.get("state") == "pending"), None)
    if target is None:
        raise V4Error("unknown_obligation_target", f"{ref} 不在该闭环的 pending 中")
    hypothesis_id = hypothesis_of(ref)
    _hypothesis_row(document, hypothesis_id)
    _reject_illegal_classification(ref, classification)
    if classification == "replace_next" and not _batch_has(document, "set_next_experiment", hypothesis_id):
        raise V4Error("classification_requires_op", "replace_next 需要同包的 set_next_experiment")
    if classification == "provisional_status":
        if not _attempt_exists(document, op.get("attempt_id")):
            raise V4Error("unknown_attempt", "provisional_status 必须引用已存在的 attempt_id")
        if not _batch_has(document, "update_hypothesis", hypothesis_id):
            raise V4Error("classification_requires_op", "provisional_status 需要同包的 update_hypothesis")
    if classification == "scope_unchanged":
        scope_key = op.get("scope_key")
        if not isinstance(scope_key, str) or not scope_key.strip():
            raise V4Error("invalid_field", "scope_unchanged 必须带 scope_key")
    note_effect(document, {
        "kind": "classify",
        "closure_id": closure_id,
        "ref": ref,
        "classification": classification,
        "attempt_id": op.get("attempt_id"),
        "scope_key": op.get("scope_key"),
        "index_hint": ref,
    })


def _accepted_pair(accepted_ops: list[dict], classification: str, ref: str) -> bool:
    hypothesis_id = hypothesis_of(ref)
    if classification == "replace_next":
        return any(op.get("op") == "set_next_experiment" and _ids_match(hypothesis_id, op.get("hypothesis_id"))
                   for op in accepted_ops)
    if classification == "provisional_status":
        return any(op.get("op") == "update_hypothesis" and _ids_match(hypothesis_id, op.get("hypothesis_id"))
                   for op in accepted_ops)
    return True


def _commit_classifications(document: dict, accepted_ops: list[dict], receipts: list[dict]) -> None:
    metrics = document["v4lite"]["metrics"]
    queue = [receipt for receipt in receipts if receipt.get("op") == "classify_target" and receipt.get("accepted")]
    for effect in document.get("_v4_effects") or []:
        if effect.get("kind") != "classify":
            continue
        metrics["resolution_attempts"] += 1
        receipt = queue.pop(0) if queue else None
        obligation = document["obligations"].get(effect["closure_id"])
        target = None
        if isinstance(obligation, dict):
            target = next((row for row in obligation["targets"] if row.get("ref") == effect["ref"] and row.get("state") == "pending"), None)
        paired = target is not None and _accepted_pair(accepted_ops, effect["classification"], effect["ref"])
        if not paired:
            if receipt is not None:
                receipt["accepted"] = False
                receipt["reason"] = "classification_requires_op"
                receipt["detail"] = "同包的配套写入没有被接受"
            continue
        target["state"] = "resolved"
        target["classification"] = effect["classification"]
        if effect.get("attempt_id"):
            target["attempt_id"] = effect["attempt_id"]
        if effect.get("scope_key"):
            target["scope_key"] = effect["scope_key"]
        metrics["accepted_resolutions"] += 1
        if effect["classification"] in ("replace_next", "unaffected") and "/next@" in effect["ref"]:
            metrics["repeats_avoided"] += 1


def on_accepted(document: dict, accepted_ops: list[dict], receipts: list[dict], *, now_ns: int,
                obligations: bool = True) -> None:
    ensure(document)
    if not obligations:
        return
    _commit_classifications(document, accepted_ops, receipts)
    obligation = None
    for effect in document.get("_v4_effects") or []:
        kind = effect.get("kind")
        if kind in ("evidence", "provisional"):
            _mark_review(document, effect["hypothesis_id"], kind)
            continue
        if kind == "classify":
            continue
        grouped = _refs_for_effect(document, effect)
        if not grouped:
            continue
        watch_id = None
        if kind in ("attempt", "status", "scope"):
            watch_id = effect.get("hypothesis_id")
        if obligation is None:
            trigger = effect.get("attempt_id") or effect.get("hypothesis_id") or kind
            obligation = _ensure_obligation(
                document, trigger=str(trigger), trigger_kind=kind,
                hypothesis_id=watch_id, now_ns=now_ns,
            )
        elif watch_id and watch_id not in obligation["watch_hypotheses"]:
            obligation["watch_hypotheses"].append(watch_id)
        if kind == "next_replace" and effect.get("old_ref") and not obligation.get("old_next_ref"):
            obligation["old_next_ref"] = effect["old_ref"]
        for ref, via in grouped:
            _add_target(obligation, ref, via=via)


def _recompute_pending(document: dict, obligation: dict) -> list[str]:
    """收尾只补被替换掉的旧 Next。已 resolved 的 ref 不会被改回 pending。"""
    added = []
    old_ref = obligation.get("old_next_ref")
    if old_ref:
        before = len(obligation["targets"])
        _add_target(obligation, old_ref, via="next_replace")
        if len(obligation["targets"]) != before:
            added.append(old_ref)
    return added


def pending_targets(obligation: dict) -> list[dict]:
    return [dict(row) for row in obligation.get("targets") or [] if row.get("state") == "pending"]


def recovery_targets(document: dict, closure_id: str) -> list[dict]:
    ensure(document)
    obligation = document["obligations"].get(closure_id)
    if not isinstance(obligation, dict):
        raise V4Error("unknown_closure", f"没有闭环 {closure_id!r}")
    return pending_targets(obligation)


def is_noop(reply: object) -> bool:
    if reply is None:
        return True
    if isinstance(reply, str) and (not reply.strip() or _NOOP_RE.match(reply.strip())):
        return True
    return False


def seed_focus(document: dict, hypothesis_id: str, *, now_ns: int = 0,
               obligations: bool = True) -> dict | None:
    """为一次实验回合打开义务：该假设和它的当前 next。

    已有开放义务时只补 targets，不新开一条。冻结台账上的旧 Attempt 不会因此
    获得 experiment_id。obligations=False 时不创建、不补 target。
    """
    if not obligations:
        return None
    ensure(document)
    _hypothesis_row(document, hypothesis_id)
    existing = _open_obligation(document)
    if existing is None:
        existing = _ensure_obligation(
            document, trigger=f"focus:{hypothesis_id}", trigger_kind="focus",
            hypothesis_id=hypothesis_id, now_ns=now_ns,
        )
    elif hypothesis_id not in existing["watch_hypotheses"]:
        existing["watch_hypotheses"].append(hypothesis_id)
    for ref in _current_scope_refs(document, hypothesis_id):
        _add_target(existing, ref, via="focus")
    return existing


def prepare_turn_document(document: dict, *, gate: str, focus: str | None, now_ns: int = 0,
                          obligations: bool = True) -> dict:
    """注入前把 gate 和 focus 义务写进文档。gate=off 时原样返回。

    obligations=False 仍写入 gate，供 Next 版本和阶段使用，但不播种义务。
    """
    if gate == GATE_SHADOW or gate == GATE_ENFORCE:
        ensure(document)
        set_gate(document, gate)
        if focus and obligations:
            seed_focus(document, focus, now_ns=now_ns, obligations=True)
        return document
    if gate != "off":
        raise V4Error("invalid_field", "v4lite_gate 必须是 off、shadow 或 enforce")
    return document


def _remember_judgment(obligation: dict, result: dict) -> dict:
    obligation["last_judgment"] = {
        "complete": bool(result.get("complete")),
        "blocking": bool(result.get("blocking")),
        "pending": list(result.get("pending") or []),
        "noop": result.get("noop"),
    }
    return result


def note_prompt(document: dict) -> int:
    """一次注入展示了当前开放义务。同一注入里的后续 assistant 消息不再另计重试。"""
    ensure(document)
    seq = int(document["v4lite"].get("prompt_seq") or 0) + 1
    document["v4lite"]["prompt_seq"] = seq
    for row in document.get("obligations", {}).values():
        if isinstance(row, dict) and row.get("status") == "open":
            row["shown_prompt"] = seq
    return seq


def finish_closure(document: dict, closure_id: str | None, reply: object = "", *, now_ns: int = 0,
                   count_retry: bool = True) -> dict:
    """重算直接依赖者。新 target 补成 pending。不撤销已接受写入，也不把未完成标成成功。"""
    ensure(document)
    if closure_id is None:
        obligation = _open_obligation(document)
        if obligation is None:
            return {"complete": True, "blocking": False, "pending": [], "reason": "empty_targets",
                    "gate": document["v4lite"]["gate"]}
        closure_id = obligation["closure_id"]
    obligation = document["obligations"].get(closure_id)
    if not isinstance(obligation, dict):
        raise V4Error("unknown_closure", f"没有闭环 {closure_id!r}")
    gate = document["v4lite"]["gate"]
    if obligation["status"] == "complete":
        return _remember_judgment(obligation, {
            "complete": True, "blocking": False, "pending": [], "closure_id": closure_id, "gate": gate,
        })
    if obligation["status"] == "unresolved":
        blocking = gate == GATE_ENFORCE
        return _remember_judgment(obligation, {
            "complete": False, "blocking": blocking,
            "pending": [row["ref"] for row in pending_targets(obligation)],
            "closure_id": closure_id, "gate": gate, "stopped": True,
            "failure_reason": obligation.get("failure_reason"),
        })
    added = _recompute_pending(document, obligation)
    obligation["recompute_added"] = added
    pending = pending_targets(obligation)
    if not pending:
        obligation["status"] = "complete"
        obligation["finished_ns"] = now_ns
        return _remember_judgment(obligation, {
            "complete": True, "blocking": False, "pending": [], "closure_id": closure_id, "gate": gate,
            "noop": is_noop(reply),
        })
    if count_retry:
        document["v4lite"]["metrics"]["closure_retry_count"] += 1
        obligation["retry_count"] = int(obligation.get("retry_count") or 0) + 1
        if obligation["retry_count"] >= int(obligation.get("retry_limit") or DEFAULT_RETRY_LIMIT):
            obligation["status"] = "unresolved"
            obligation["failure_reason"] = "pending targets remain"
            obligation["needs_worker_evidence"] = True
    blocking = gate == GATE_ENFORCE
    return _remember_judgment(obligation, {
        "complete": False,
        "blocking": blocking,
        "pending": [row["ref"] for row in pending],
        "closure_id": closure_id,
        "gate": gate,
        "noop": is_noop(reply),
        "needs_worker_evidence": obligation.get("needs_worker_evidence", False),
    })


def _terminal_detail_ids(document: dict) -> list[str]:
    """Detail 只跟有终态 Attempt 的假设走，两臂相同，不看义务 target。"""
    found: list[str] = []
    hypotheses = document.get("hypotheses") or {}
    if not isinstance(hypotheses, dict):
        return found
    for hypothesis in hypotheses.values():
        if not isinstance(hypothesis, dict):
            continue
        attempts = hypothesis.get("attempts") or {}
        if not isinstance(attempts, dict):
            continue
        finished = any(
            isinstance(attempt, dict) and attempt.get("status") in ("SUCCESS", "FAILED", "INFEASIBLE")
            for attempt in attempts.values()
        )
        hypothesis_id = hypothesis.get("hypothesis_id")
        if finished and isinstance(hypothesis_id, str) and hypothesis_id not in found:
            found.append(hypothesis_id)
    return found


def planner_view(document: dict, closure_id: str | None = None) -> dict:
    """全局索引是摘要。细节层展开每个已有终态 Attempt 的假设。"""
    ensure(document)
    index = []
    for hypothesis in document["hypotheses"].values():
        attempts = list((hypothesis.get("attempts") or {}).keys())
        statement = hypothesis.get("statement") or ""
        next_text = hypothesis.get("next_discriminating_experiment") or ""
        index.append({
            "id": hypothesis.get("hypothesis_id"),
            "statement": statement[:160],
            "provisional_status": hypothesis.get("provisional_status") or hypothesis.get("status"),
            "next": next_text[:160],
            "next_revision": hypothesis.get("next_revision") or 0,
            # 供 Intent.source_next 逐字复制的完整引用；与义务 target 的 ref 同形。
            "next_ref": f"{hypothesis.get('hypothesis_id')}/next@{hypothesis.get('next_revision') or 0}",
            "revision": hypothesis.get("replace_revision", 0),
            "recent_attempts": attempts[-3:],
            "scope_key": hypothesis.get("scope_key"),
        })
    obligation = None
    if closure_id is not None:
        obligation = document["obligations"].get(closure_id)
    elif _open_obligation(document) is not None:
        obligation = _open_obligation(document)
    detail_ids = _terminal_detail_ids(document)
    detail = []
    expanded_attempts = 0
    for hypothesis_id in detail_ids:
        hypothesis = document["hypotheses"][hypothesis_id]
        attempts = hypothesis.get("attempts") or {}
        expanded_attempts += len(attempts)
        detail.append({
            "hypothesis": hypothesis_id,
            "statement": hypothesis.get("statement"),
            "status": hypothesis.get("status"),
            "provisional_status": hypothesis.get("provisional_status"),
            "scope_key": hypothesis.get("scope_key"),
            "next_revision": hypothesis.get("next_revision"),
            "next": hypothesis.get("next_discriminating_experiment"),
            "next_history": list(hypothesis.get("next_history") or []),
            "supporting_evidence": list(hypothesis.get("supporting_evidence") or []),
            "contradicting_evidence": list(hypothesis.get("contradicting_evidence") or []),
            "attempts": {key: dict(value) for key, value in attempts.items()},
        })
    return {
        "index": index,
        "detail": detail,
        "obligation": copy.deepcopy(obligation) if obligation else None,
        "recovery": pending_targets(obligation) if isinstance(obligation, dict) else [],
        "expanded_hypotheses": len(detail_ids),
        "expanded_attempts": expanded_attempts,
    }


def record_invocation(document: dict, closure_id: str | None = None, *,
                      input_tokens: int | None = None, latency_ms: float | None = None) -> dict:
    ensure(document)
    view = planner_view(document, closure_id)
    if input_tokens is None:
        input_tokens = max(1, len(json.dumps(view, ensure_ascii=False)) // 4)
    metrics = document["v4lite"]["metrics"]
    metrics["input_tokens_per_invocation"].append(int(input_tokens))
    metrics["expanded_hypotheses"].append(view["expanded_hypotheses"])
    metrics["expanded_attempts"].append(view["expanded_attempts"])
    open_count = sum(1 for row in document["obligations"].values() if row.get("status") == "open")
    pending_count = 0
    if view["obligation"] is not None:
        pending_count = sum(1 for row in view["obligation"]["targets"] if row.get("state") == "pending")
    metrics["obligation_count"].append({"open": open_count, "pending": pending_count})
    if latency_ms is not None:
        metrics["planner_latency_ms"].append(latency_ms)
    return view


def metrics_summary(document: dict) -> dict:
    ensure(document)
    metrics = document["v4lite"]["metrics"]
    attempts = metrics["resolution_attempts"]
    return {
        **metrics,
        "accepted_resolution_rate": (metrics["accepted_resolutions"] / attempts) if attempts else None,
        "repeat_exploration_delta": metrics["repeats_avoided"] - metrics["duplicate_next_proposals"],
        "gate": document["v4lite"]["gate"],
    }


CLOSURE_OUTCOMES = ("complete", "unresolved", "open")


def _closure_order(closure_id: str) -> tuple[int, str]:
    digits = "".join(character for character in closure_id if character.isdigit())
    return (int(digits) if digits else 0, closure_id)


def closure_outcomes(document: dict) -> dict:
    """按唯一 closure_id 统计义务结果：complete、unresolved、仍然 open。

    与 watch 的裁定尝试次数是两个口径。同一条义务会被多个并发 watch 在不同
    session 里反复裁定，把尝试次数求和会把它当成多条义务；义务结果的唯一真相
    是文档里的 status，所以这里只读文档，不读计数。
    """
    ensure(document)
    rows = []
    obligations = document.get("obligations") or {}
    for closure_id in sorted(obligations, key=_closure_order):
        obligation = obligations[closure_id]
        if not isinstance(obligation, dict):
            continue
        status = obligation.get("status")
        targets = [row for row in obligation.get("targets") or [] if isinstance(row, dict)]
        rows.append({
            "closure_id": closure_id,
            "outcome": status if status in ("complete", "unresolved") else "open",
            "trigger_kind": obligation.get("trigger_kind"),
            "targets": len(targets),
            "resolved": sum(1 for row in targets if row.get("state") == "resolved"),
            "pending": [row.get("ref") for row in targets if row.get("state") == "pending"],
            "retry_count": int(obligation.get("retry_count") or 0),
            "failure_reason": obligation.get("failure_reason"),
        })
    return {
        "distinct_closures": len(rows),
        "outcomes": {name: sum(1 for row in rows if row["outcome"] == name) for name in CLOSURE_OUTCOMES},
        "closures": rows,
    }
