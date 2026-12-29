"""一次 Worker 阶段只做一次规划判决。不调用模型，也不改台账。"""

from __future__ import annotations

from cairn.dispatcher.tasks.intent_review import (
    _related_hypotheses,
    evidence_texts_for,
    hypothesis_of_ref,
    intents_affected_by_maintenance,
    supersede_authorized,
    supersede_coverage,
)
from cairn.server.models import Intent, ProjectDetail


def evaluate_planning_opportunity(
    *,
    phase_id: str,
    worker_candidates: list[dict],
    fact_delta: int,
    hint_delta: int,
    intent_changes: dict,
    settled_snapshot: dict,
    planner_result: dict,
    open_intents: list[Intent],
    project: ProjectDetail | None = None,
    baseline: dict | None = None,
    initial: bool = False,
    advice_events: list[dict] | None = None,
) -> dict:
    """汇总本阶段全部来源，决定要不要启动一次 Reason。"""
    baseline = baseline or {}
    advice_events = advice_events or []
    planner_changes = [
        row for row in (planner_result.get("changes") or [])
        if isinstance(row, dict) and row.get("accepted", True)
    ]
    maintenance_input = planner_result.get("input_revision")
    maintenance_output = planner_result.get("output_revision")
    maintenance_ran = (
        isinstance(maintenance_input, int)
        and isinstance(maintenance_output, int)
        and maintenance_output != maintenance_input
    )
    related = set()
    for intent in open_intents:
        if intent.review_note:
            related |= _related_hypotheses(intent.review_note, settled_snapshot)
    if maintenance_ran:
        for intent_id in intents_affected_by_maintenance(open_intents, planner_changes, baseline, settled_snapshot):
            intent = next((item for item in open_intents if item.id == intent_id), None)
            if intent is None:
                continue
            if intent.review_note:
                related |= _related_hypotheses(intent.review_note, settled_snapshot)
            related |= _hypotheses_named_by(intent, settled_snapshot)
    rules: list[str] = []
    audited: list[dict] = []

    def source_for(kind: str, hypothesis_id: str, attempt_id: str | None = None) -> str:
        for row in planner_changes:
            if row.get("kind") == kind and row.get("hypothesis_id") == hypothesis_id and row.get("attempt_id") == attempt_id:
                return "planner_closer"
            if row.get("hypothesis_id") == hypothesis_id and (
                (kind == "next" and row.get("op") == "set_next_experiment")
                or (kind == "status" and row.get("op") == "update_hypothesis")
            ):
                return "planner_closer"
        for row in worker_candidates:
            if row.get("kind") == kind and row.get("hypothesis_id") == hypothesis_id and row.get("attempt_id") == attempt_id:
                return "worker"
        return "worker"

    hypotheses = settled_snapshot.get("hypotheses") if isinstance(settled_snapshot, dict) else {}
    if not isinstance(hypotheses, dict):
        hypotheses = {}
    for hypothesis_id, hypothesis in hypotheses.items():
        if not isinstance(hypothesis, dict):
            continue
        before = baseline.get(hypothesis_id) or {}
        status = hypothesis.get("status")
        previous_status = before.get("status")
        maintained = maintenance_ran and _maintenance_touched(planner_changes, hypothesis_id)
        if hypothesis_id not in related and not maintained:
            if previous_status != status and status not in (None, "OPEN"):
                audited.append({
                    "kind": "status", "hypothesis_id": hypothesis_id, "attempt_id": None,
                    "source": source_for("status", hypothesis_id), "rule": None,
                })
            continue
        if status == "REFUTED" and previous_status != "REFUTED":
            texts = _hypothesis_texts(hypothesis)
            covered = any(_coverage(intent, texts, project, settled_snapshot) == "covered" for intent in open_intents)
            if covered or (maintained and not open_intents):
                rule = "premise_refuted" if covered else "plan_next_wave"
                rules.append(rule)
                audited.append({
                    "kind": "status", "hypothesis_id": hypothesis_id, "attempt_id": None,
                    "source": source_for("status", hypothesis_id), "rule": rule,
                    "purpose": "review_current_intents" if covered else "plan_next_wave",
                })
        next_text = _text(hypothesis.get("next_discriminating_experiment"))
        previous_next = _text(before.get("next"))
        if next_text != previous_next and not _new_open_registration(before, hypothesis):
            if hypothesis_id in related:
                rule = "next_changed"
                purpose = "review_current_intents"
            elif maintained:
                rule = "plan_next_wave"
                purpose = "plan_next_wave"
            else:
                rule = None
                purpose = None
            if rule:
                rules.append(rule)
                audited.append({
                    "kind": "next", "hypothesis_id": hypothesis_id, "attempt_id": None,
                    "source": source_for("next", hypothesis_id), "rule": rule, "purpose": purpose,
                })
        previous_attempts = before.get("attempts") or {}
        for attempt_id, attempt in (hypothesis.get("attempts") or {}).items():
            if not isinstance(attempt, dict) or attempt.get("status") not in {"SUCCESS", "FAILED", "INFEASIBLE"}:
                continue
            old = previous_attempts.get(attempt_id) or {}
            if old.get("status") in {"SUCCESS", "FAILED", "INFEASIBLE"}:
                continue
            texts = [" ".join(str(attempt.get(key) or "") for key in ("method", "result", "failure_reason", "evidence"))]
            coverages = [_coverage(intent, texts, project, settled_snapshot) for intent in open_intents]
            if any(item in {"covered", "partial"} for item in coverages):
                rules.append("evidence_may_invalidate")
                audited.append({
                    "kind": "attempt", "hypothesis_id": hypothesis_id, "attempt_id": attempt_id,
                    "source": source_for("attempt", hypothesis_id, attempt_id),
                    "rule": "evidence_may_invalidate",
                    "purpose": "review_current_intents",
                })

    for row in worker_candidates:
        if row.get("hypothesis_id") not in related and row.get("kind") != "advice":
            audited.append({**_brief(row), "source": "worker", "rule": None})
    previous_open = int(intent_changes.get("previous_open") or 0)
    open_count = int(intent_changes.get("open_count") or 0)
    if previous_open > 0 and open_count == 0:
        rules.append("open_intents_finished")
        audited.append({"kind": "intent_lifecycle", "hypothesis_id": None, "attempt_id": None,
                        "source": "intent_lifecycle", "rule": "open_intents_finished"})
    if fact_delta > 0:
        rules.append("fact_changed")
        audited.append({"kind": "fact", "hypothesis_id": None, "attempt_id": None,
                        "source": "fact", "rule": "fact_changed"})
    if hint_delta > 0:
        rules.append("hint_changed")
        audited.append({"kind": "hint", "hypothesis_id": None, "attempt_id": None,
                        "source": "hint", "rule": "hint_changed"})
    if initial:
        rules.append("initial")
        audited.append({"kind": "initial", "hypothesis_id": None, "attempt_id": None,
                        "source": "intent_lifecycle", "rule": "initial"})
    for event in advice_events:
        status = event.get("status")
        rule = "advice_premise_changed" if status == "drop" else None
        if rule:
            rules.append(rule)
        audited.append({
            "kind": "advice", "hypothesis_id": event.get("intent_id"), "attempt_id": None,
            "source": "worker", "rule": rule, "detail": status,
        })

    ordered = list(dict.fromkeys(rules))
    affected = intents_affected_by_maintenance(
        open_intents,
        planner_changes,
        baseline,
        settled_snapshot,
    ) if maintenance_ran else []
    return {
        "phase_id": phase_id,
        "worker_input_revision": planner_result.get("worker_input_revision", planner_result.get("input_revision")),
        "planner_input_revision": planner_result.get("input_revision"),
        "planner_output_revision": planner_result.get("output_revision"),
        "reason_input_revision": planner_result.get("output_revision"),
        "candidates": audited,
        "rules": ordered,
        "dispatch": bool(ordered),
        "skip_reason": None if ordered else "no_substantive_change",
        "authorize_supersede": False,
        "review_intents": affected,
    }


def supersede_authorized_coverage(coverage: str) -> bool:
    """触发门可以用 partial；关闭工单只接受 covered。"""
    return supersede_authorized(coverage)


def disposition_delta(before: list[dict], after: list[dict]) -> dict:
    """有效处置：新工单、关闭、任务文本变化、Advice 变成可执行的 reuse/revalidate。"""
    previous = {row["id"]: row for row in before}
    current = {row["id"]: row for row in after}
    new_intents = [key for key in current if key not in previous]
    closed = [
        key for key, row in current.items()
        if key in previous and _closed(row) and not _closed(previous[key])
    ]
    text_changed = [
        key for key, row in current.items()
        if key in previous and row.get("description") != previous[key].get("description")
    ]
    advice_ready = [
        key for key, row in current.items()
        if row.get("review_advice") in {"reuse", "revalidate", "adjust"}
        and (key not in previous or previous[key].get("review_advice") != row.get("review_advice")
             or previous[key].get("review_note") != row.get("review_note"))
    ]
    changed = bool(new_intents or closed or text_changed or advice_ready)
    return {
        "changed": changed,
        "new_intents": new_intents,
        "closed": closed,
        "text_changed": text_changed,
        "advice_ready": advice_ready,
    }


def summarize_planning(decisions: list[dict], phases: int) -> dict:
    dispatched = [row for row in decisions if row.get("dispatch")]
    noop = [row for row in dispatched if row.get("disposition_changed") is False]
    partial = [row for row in dispatched if "evidence_may_invalidate" in (row.get("rules") or [])]
    partial_noop = [row for row in partial if row.get("disposition_changed") is False]
    return {
        "reason_calls_per_worker_phase": (len(dispatched) / phases) if phases else 0,
        "planning_trigger_yield": (
            sum(1 for row in dispatched if row.get("disposition_changed")) / len(dispatched)
        ) if dispatched else 0,
        "noop_reason_rate": (len(noop) / len(dispatched)) if dispatched else 0,
        "partial_noop": len(partial_noop),
        "decisions": len(decisions),
    }


def _coverage(intent: Intent, texts: list[str], project: ProjectDetail | None, document: dict) -> str:
    if project is not None and intent.review_note:
        cited = evidence_texts_for(_refs(intent.review_note), project, document)
        if cited:
            texts = cited
    usable = [text for text in texts if text.strip()]
    if not usable:
        return "unknown"
    return supersede_coverage(intent.description, usable)


def _refs(note: str) -> list[str]:
    if "[" not in note or not note.rstrip().endswith("]"):
        return []
    body = note[note.rfind("[") + 1:-1]
    return [part.strip() for part in body.split(",") if part.strip()]


def _hypothesis_texts(hypothesis: dict) -> list[str]:
    pieces = [str(hypothesis.get("statement") or ""), str(hypothesis.get("status") or "")]
    cited = hypothesis.get("contradicting_evidence") or []
    if isinstance(cited, list):
        pieces.extend(str(item) for item in cited)
    return [" ".join(pieces)]


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _hypotheses_named_by(intent: Intent, document: dict) -> set[str]:
    """这条 Intent 与文档里哪些假设相关。

    有显式 source_next 时它就是唯一答案（不再用描述做词面猜测）；没有时退回
    "描述里点名假设"这一历史启发式，只为兼容 source_next 引入之前的旧工单。
    """
    source_next = getattr(intent, "source_next", None)
    if isinstance(source_next, str) and source_next:
        hypothesis_id = hypothesis_of_ref(source_next)
        return {hypothesis_id} if hypothesis_id else set()
    hypotheses = document.get("hypotheses") if isinstance(document, dict) else {}
    if not isinstance(hypotheses, dict):
        return set()
    lowered = (intent.description or "").lower()
    named = set()
    for hypothesis_id, row in hypotheses.items():
        names = {str(hypothesis_id)}
        if isinstance(row, dict):
            for key in ("hypothesis_id", "scope_key"):
                if isinstance(row.get(key), str):
                    names.add(row[key])
        if any(name.lower() in lowered for name in names if len(name) >= 4):
            named.add(str(hypothesis_id))
    return named


def _maintenance_touched(changes: list[dict], hypothesis_id: str) -> bool:
    """维护回执里，这条假设的下一步或状态被接受过。"""
    for row in changes:
        if row.get("op") not in {"set_next_experiment", "update_hypothesis"}:
            continue
        if row.get("hypothesis_id") == hypothesis_id:
            return True
        ref = row.get("ref")
        if isinstance(ref, str) and (ref == hypothesis_id or ref.startswith(hypothesis_id + "/")):
            return True
    return False


def _new_open_registration(before: dict, hypothesis: dict) -> bool:
    if before:
        return False
    attempts = hypothesis.get("attempts") or {}
    terminal = any(
        isinstance(row, dict) and row.get("status") in {"SUCCESS", "FAILED", "INFEASIBLE"}
        for row in (attempts.values() if isinstance(attempts, dict) else attempts)
    )
    return hypothesis.get("status") in (None, "OPEN") and not terminal


def _brief(row: dict) -> dict:
    return {
        "kind": row.get("kind"),
        "hypothesis_id": row.get("hypothesis_id"),
        "attempt_id": row.get("attempt_id"),
    }


def _closed(row: dict) -> bool:
    return bool(row.get("superseded_at") or row.get("to") or row.get("concluded_at"))
