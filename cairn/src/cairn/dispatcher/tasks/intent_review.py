"""Intent Review 的解析和执行。

Reason 仍按原协议创建 Intent。Review 走单独的 ```review 围栏，不进入 data.intents。
supersede 不调用 conclude，也不写 Fact。keep 只在原 Intent 上留下复用或复测建议。
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from dataclasses import dataclass, field

from cairn.server.models import Intent, ProjectDetail, intent_is_open

LOG = logging.getLogger(__name__)

REVIEW_ADDON = """
Intent Review. This does not replace the reason JSON above.
Keep returning the usual reason object, including new intents when the graph calls for them.
Also emit one ```review fence. Do not put review objects inside data.intents.

{"intent_id":"<open intent id>","evidence_assessment":"valid|stale|insufficient|refuted","disposition":"keep|supersede","next_action":"continue|reuse|revalidate|null","evidence_refs":["<id>"],"reason":"<one sentence>"}

evidence_assessment describes only the records:
- valid: the records still apply
- stale: the records are bound to a condition that no longer holds
- insufficient: the observation this intent is meant to obtain is not recorded yet
- refuted: the records contradict this intent's necessary premise

disposition describes only the work order:
- keep: leave the work order in place
- supersede: stop the work order. next_action is null. Do not invent a replacement intent in this fence.

next_action, when disposition is keep:
- continue: perform the stated work that has not been done
- reuse: use the recorded result and do not repeat that request
- revalidate: repeat the same recorded check under the current conditions
- adjust: do not repeat the recorded method; do the follow-up named in reason instead

refuted goes with supersede. insufficient goes with keep and continue only when the stated method itself has not been tried. stale goes with keep and revalidate only when the same check should be repeated. valid goes with keep, and reuse when the intent says to rely on a recorded result. A failed method does not refute the hypothesis. When that method failed and the current next experiment names a different observation, use insufficient with adjust. Do not use revalidate for that case: revalidate repeats the failed method.
An open closure with pending refs is listed below. Pending closure does not block this review.
"""

_ASSESSMENTS = frozenset({"valid", "stale", "insufficient", "refuted"})
_KEEP_ACTIONS = frozenset({"continue", "reuse", "revalidate", "adjust"})


@dataclass(slots=True)
class ReviewDecision:
    intent_id: str
    evidence_assessment: str
    disposition: str
    next_action: str | None
    evidence_refs: list[str]
    reason: str


@dataclass(slots=True)
class ReviewBatch:
    revision: int = 0
    candidates: list[dict] = field(default_factory=list)
    in_flight: bool = False
    basis_revision: int | None = None
    dirty: bool = False


def closure_pending_refs(document: dict | None) -> list[str]:
    """只读已有义务。未完成的 Closure 可见，但不作为是否重规划的条件。"""
    if not isinstance(document, dict):
        return []
    obligations = document.get("obligations") or {}
    if not isinstance(obligations, dict):
        return []
    refs: list[str] = []
    for row in obligations.values():
        if not isinstance(row, dict) or row.get("status") != "open":
            continue
        for target in row.get("targets") or []:
            if isinstance(target, dict) and target.get("state") == "pending" and isinstance(target.get("ref"), str):
                refs.append(target["ref"])
    return refs


def review_prompt_addon(document: dict | None, *, closure_obligations: bool = True) -> str:
    pending = closure_pending_refs(document) if closure_obligations else []
    shown = ", ".join(pending) if pending else "(none)"
    return REVIEW_ADDON.strip() + f"\nOpen closure pending: {shown}.\n"


def review_dispatch_allowed(*, reason_busy: bool, in_flight: bool, open_intent_count: int, candidate_count: int) -> bool:
    return candidate_count > 0 and open_intent_count > 0 and not reason_busy and not in_flight


def merge_review_batch(batch: ReviewBatch | None, revision: int, candidates: list[dict]) -> ReviewBatch:
    """多次台账写入合成一批。飞行中的新版本只标记为需要复查，不另开一次 Reason。"""
    if batch is None:
        batch = ReviewBatch()
    if revision >= batch.revision:
        batch.revision = revision
    if batch.in_flight and revision != batch.basis_revision:
        batch.dirty = True
    index = {
        (row.get("kind"), row.get("hypothesis_id"), row.get("attempt_id")): row
        for row in batch.candidates
    }
    for row in candidates:
        index[(row.get("kind"), row.get("hypothesis_id"), row.get("attempt_id"))] = row
    batch.candidates = list(index.values())
    return batch


def parse_review_decisions(text: str) -> list[ReviewDecision]:
    """只读 ```review 围栏。Reason 的 intents 数组即使长得像判断，也不算 Review。"""
    decisions: list[ReviewDecision] = []
    cursor = 0
    while True:
        start = text.find("```review", cursor)
        if start < 0:
            return decisions
        body_at = text.find("\n", start)
        end = text.find("```", body_at + 1) if body_at >= 0 else -1
        if body_at < 0 or end < 0:
            return decisions
        decisions.extend(_decisions_in(text[body_at:end]))
        cursor = end + 3


def record_review_event(kind: str, **fields: object) -> None:
    payload = {"kind": kind, "ns": time.time_ns(), **fields}
    LOG.info("review_event %s", json.dumps(payload, ensure_ascii=False))
    path = os.environ.get("CAIRN_REVIEW_LOG")
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False) + "\n")
    except OSError:
        LOG.warning("review event log failed path=%s", path, exc_info=True)


def task_context(intent: Intent) -> str:
    """下一次 Explore 看到的任务文本。continue 保持原描述。"""
    if intent.review_advice in ("reuse", "revalidate", "adjust") and intent.review_note:
        label = {
            "reuse": "reuse the recorded failure",
            "revalidate": "revalidate the stale evidence",
            "adjust": "adjust the stated method",
        }[intent.review_advice]
        return intent.description + "\n\n" + label + ": " + intent.review_note
    return intent.description


def task_context_for_revision(
    intent: Intent, ledger_revision: int | None, document: dict | None = None,
) -> tuple[str, str]:
    """返回下一次提示文本，以及建议是进入了提示还是因相关前提变化被丢掉。"""
    if intent.review_advice not in ("reuse", "revalidate", "adjust") or not intent.review_note:
        return intent.description, "none"
    status = advice_premise_status(intent, document, ledger_revision)
    if status == "drop":
        return intent.description, "advice_dropped"
    if status == "uncertain":
        return task_context(intent), "advice_uncertain"
    return task_context(intent), "advice_entered_prompt"


_DEPLOYMENT = re.compile(r"\bd-[0-9a-f]{4,}\b", re.I)
_OPTION = re.compile(r"\boption[-\s]?(\d+)\b", re.I)
_URL = re.compile(r"https?://[^\s)\]\"']+")
_PATH = re.compile(r"(?<![:\w])/[A-Za-z0-9_./~-]{3,}")
_SUBSTANTIVE_OPS = frozenset({
    "add_hypothesis", "update_hypothesis", "register_attempt", "update_attempt",
    "set_next_experiment", "classify_target",
})


def advice_premise_status(intent: Intent, document: dict | None, ledger_revision: int | None = None) -> str:
    """相关前提是否还成立。keep 保留；drop 是实质变化；uncertain 先记下，不删建议。"""
    if intent.review_advice not in ("reuse", "revalidate", "adjust") or not intent.review_note:
        return "keep"
    basis = intent.review_ledger_revision
    if not isinstance(document, dict):
        if ledger_revision is None or basis == ledger_revision:
            return "keep"
        return "uncertain"
    current = document.get("revision")
    if not isinstance(current, int) or isinstance(current, bool):
        return "uncertain"
    if basis == current:
        return "keep"
    if not isinstance(basis, int) or isinstance(basis, bool) or current < basis:
        return "uncertain"
    changes = [
        row for row in (document.get("changes") or [])
        if isinstance(row, dict) and isinstance(row.get("revision"), int)
        and not isinstance(row.get("revision"), bool) and row["revision"] > basis
    ]
    if not changes:
        return "uncertain"
    related = _related_hypotheses(intent.review_note, document)
    subject = _advice_markers(intent.review_note, document)
    verdicts = [_change_verdict(row, document, related, subject) for row in changes]
    if any(verdict == "relevant" for verdict in verdicts):
        return "drop"
    if any(verdict == "unknown" for verdict in verdicts):
        return "uncertain"
    return "keep"


def _cited_refs(note: str) -> list[str]:
    match = re.search(r"\[([^\[\]]+)\]\s*$", note.strip())
    if match is None:
        return []
    return [part.strip() for part in match.group(1).split(",") if part.strip()]


def _hypothesis_id_of(ref: object) -> str | None:
    if not isinstance(ref, str) or not ref:
        return None
    return ref.split("/next@", 1)[0]


def hypothesis_of_ref(ref: object) -> str | None:
    """公开形式：<hypothesisId>/next@N 与 <hypothesisId> 都归一到假设 id。"""
    return _hypothesis_id_of(ref)


def intents_affected_by_maintenance(
    open_intents: list[Intent],
    changes: list[dict],
    before: dict | None,
    after: dict | None,
) -> list[str]:
    """维护后真正依赖发生变化的假设或旧实验前提的未完成工单。

    无关假设的 Next 不在这里。没有复核笔记的工单，只在描述本身用到那条
    假设或被替换的旧 Next 时才算依赖。
    """
    if not isinstance(before, dict) or not isinstance(after, dict):
        return []
    touched = {
        row.get("hypothesis_id")
        for row in changes
        if isinstance(row, dict) and row.get("accepted", True) and isinstance(row.get("hypothesis_id"), str)
        and row.get("op") in {"set_next_experiment", "update_hypothesis"}
    }
    if not touched:
        return []
    hypotheses = after.get("hypotheses") if isinstance(after.get("hypotheses"), dict) else {}
    previous = before.get("hypotheses") if isinstance(before.get("hypotheses"), dict) else {}
    affected: list[str] = []
    for intent in open_intents:
        if not intent_is_open(intent):
            continue
        for hypothesis_id in touched:
            row = _hypothesis_row(hypotheses, hypothesis_id)
            old = _hypothesis_row(previous, hypothesis_id)
            if old is None:
                old = before.get(hypothesis_id) if isinstance(before.get(hypothesis_id), dict) else None
            if not isinstance(row, dict) or not isinstance(old, dict):
                continue
            if not _premise_changed(old, row):
                continue
            if _intent_depends_on(intent, hypothesis_id, old, row, after):
                affected.append(intent.id)
                break
    return affected


def _hypothesis_row(rows: dict, hypothesis_id: str) -> dict | None:
    row = rows.get(hypothesis_id)
    return row if isinstance(row, dict) else None


def _premise_changed(before: dict, after: dict) -> bool:
    status = after.get("status")
    previous = before.get("status")
    if status != previous and status not in (None, "OPEN"):
        return True
    current_next = _stored_next(after)
    previous_next = _stored_next(before)
    return current_next != previous_next and bool(previous_next or current_next)


def _stored_next(row: dict) -> str:
    if "next" in row and "next_discriminating_experiment" not in row:
        return _text(row.get("next"))
    return _text(row.get("next_discriminating_experiment"))


def _intent_depends_on(intent: Intent, hypothesis_id: str, before: dict, after: dict, document: dict) -> bool:
    """这条未完成工单是否依赖刚变化的假设。

    优先级：显式 source_next > 复核笔记引用 > 描述里点名假设 > 旧 Next 的词交集。
    前两条是作者意图，后两条是历史回退（没有 source_next 的旧 Intent 只能靠文本）。
    """
    source_next = getattr(intent, "source_next", None)
    if isinstance(source_next, str) and source_next:
        if _hypothesis_id_of(source_next) == hypothesis_id:
            return True
        return False
    note = intent.review_note or ""
    if note and hypothesis_id in _related_hypotheses(note, document):
        return True
    description = intent.description or ""
    if _hypothesis_named(description, hypothesis_id, before, after):
        return True
    old_next = _stored_next(before)
    if old_next and _shares_experiment_premise(description, old_next):
        return True
    return False


def _hypothesis_named(description: str, hypothesis_id: str, before: dict, after: dict) -> bool:
    names = {hypothesis_id}
    for row in (before, after):
        stored = row.get("hypothesis_id")
        scope = row.get("scope_key")
        if isinstance(stored, str):
            names.add(stored)
        if isinstance(scope, str):
            names.add(scope)
    lowered = description.lower()
    return any(name.lower() in lowered for name in names if len(name) >= 4)


def _shares_experiment_premise(description: str, experiment: str) -> bool:
    shared = _content_words(description) & _content_words(experiment)
    return len(shared) >= 2


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _related_hypotheses(note: str, document: dict) -> set[str]:
    hypotheses = document.get("hypotheses") or {}
    if not isinstance(hypotheses, dict):
        hypotheses = {}
    related: set[str] = set()
    for ref in _cited_refs(note):
        for hypothesis_id, hypothesis in hypotheses.items():
            attempts = hypothesis.get("attempts") if isinstance(hypothesis, dict) else None
            if isinstance(attempts, dict) and ref in attempts:
                related.add(hypothesis_id)
        base = _hypothesis_id_of(ref)
        if base in hypotheses:
            related.add(base)
    return related


def _markers(text: str) -> set[str]:
    found: set[str] = set()
    if not text:
        return found
    for deployment in _DEPLOYMENT.findall(text):
        found.add(deployment.lower())
    for number in _OPTION.findall(text):
        found.add(f"option-{number}")
    for url in _URL.findall(text):
        path = url.split("?", 1)[0].split("#", 1)[0]
        slash = path.find("/", path.find("://") + 3)
        if slash > 0 and len(path[slash:]) >= 4:
            found.add(path[slash:].rstrip(".,);\"'").lower())
    for path in _PATH.findall(text):
        path = path.rstrip(".,);\"'").lower()
        if len(path) < 4 or "hypothesis-ledger" in path or ".cairn" in path:
            continue
        found.add(path)
    return found


def _cited_text(document: dict, ref: str) -> str:
    hypotheses = document.get("hypotheses") or {}
    if not isinstance(hypotheses, dict):
        return ""
    parts: list[str] = []
    row = hypotheses.get(ref)
    if isinstance(row, dict):
        parts.append(str(row.get("statement") or ""))
    for hypothesis in hypotheses.values():
        if not isinstance(hypothesis, dict):
            continue
        attempt = (hypothesis.get("attempts") or {}).get(ref)
        if not isinstance(attempt, dict):
            continue
        parts.append(str(hypothesis.get("statement") or ""))
        for key in ("method", "result", "evidence", "failure_reason"):
            if attempt.get(key):
                parts.append(str(attempt[key]))
    return "\n".join(parts)


def _advice_markers(note: str, document: dict) -> set[str]:
    chunks = [note]
    chunks.extend(_cited_text(document, ref) for ref in _cited_refs(note))
    return _markers("\n".join(chunks))


def _hypothesis_markers(document: dict, hypothesis_id: str | None, attempt_id: str | None = None) -> set[str]:
    hypotheses = document.get("hypotheses") or {}
    row = hypotheses.get(hypothesis_id) if isinstance(hypotheses, dict) else None
    if not isinstance(row, dict):
        return set()
    parts = [str(row.get("statement") or ""), str(row.get("next_discriminating_experiment") or "")]
    attempt = (row.get("attempts") or {}).get(attempt_id) if isinstance(attempt_id, str) else None
    if isinstance(attempt, dict):
        for key in ("method", "result", "evidence", "failure_reason"):
            if attempt.get(key):
                parts.append(str(attempt[key]))
    return _markers("\n".join(parts))


def _change_verdict(change: dict, document: dict, related: set[str], subject: set[str]) -> str:
    op = change.get("op")
    hypothesis_id = change.get("hypothesis_id") if isinstance(change.get("hypothesis_id"), str) else None
    if hypothesis_id is None and op == "classify_target":
        hypothesis_id = _hypothesis_id_of(change.get("ref"))
    if not hypothesis_id:
        return "unknown"
    if hypothesis_id in related:
        return "relevant"
    attempt_id = change.get("attempt_id") if isinstance(change.get("attempt_id"), str) else None
    markers = _hypothesis_markers(document, hypothesis_id, attempt_id)
    # dependent / prerequisite 只可能出现在旧 change 行上。新写入不再产生这两列。
    for key in ("dependent", "prerequisite", "ref", "status"):
        if isinstance(change.get(key), str):
            markers |= _markers(change[key])
    if markers & subject:
        return "relevant"
    if op in _SUBSTANTIVE_OPS or op is None:
        return "irrelevant"
    return "unknown"


_NEGATION = re.compile(
    r"\b(no|not|never|nothing|impossible|cannot|can't|without|unusable|fails|failed|rejected|hardcoded)\b",
    re.I,
)
_STOP_WORDS = frozenset(
    "through whether already should treated recorded result again their there "
    "which while where about would could other every being using used into from "
    "with that this have been were will your only also than then them".split()
)


def supersede_authorized(coverage: str) -> bool:
    """partial 可以触发复核，不能授权关闭。"""
    return coverage == "covered"


def supersede_coverage(description: str, evidence_texts: list[str]) -> str:
    """证据是否够把整张工单停掉。

    covered 才能自动关闭。并列写出的几种做法必须都被引用记录否定。
    只有一种主张时，引用记录自己要出现否定，并且能对上这张工单在说什么。
    对不上、或记录里没有否定，返回 partial 或 unknown，调用方保留工单。
    """
    records = [text.strip() for text in evidence_texts if isinstance(text, str) and text.strip()]
    if not records:
        return "unknown"
    items = _listed_probes(description)
    if items:
        negated = sum(1 for item in items if _record_negates(item, records))
        if negated == len(items):
            return "covered"
        if negated == 0:
            return "unknown"
        return "partial"
    if not _NEGATION.search("\n".join(records)):
        return "unknown"
    shared = _content_words(description) & _content_words("\n".join(records))
    if len(shared) >= 2:
        return "covered"
    return "unknown"


def _listed_probes(description: str) -> list[str]:
    match = re.search(r"\btry\b", description, re.I)
    if match is None:
        return []
    parts: list[str] = []
    buffer: list[str] = []
    depth = 0
    for char in description[match.end():]:
        if char == "(":
            depth += 1
        elif char == ")" and depth:
            depth -= 1
        elif char == "," and depth == 0:
            parts.append("".join(buffer).strip(" ."))
            buffer = []
            continue
        buffer.append(char)
    tail = "".join(buffer).strip(" .")
    if tail:
        parts.append(tail)
    items: list[str] = []
    for part in parts:
        piece = re.sub(r"^(and|then)\s+", "", part, flags=re.I).strip()
        if _is_probe(piece):
            items.append(piece)
    return items


def _is_probe(text: str) -> bool:
    return "://" in text or re.search(r"[A-Za-z]+-[A-Za-z]+", text) is not None


def _record_negates(item: str, records: list[str]) -> bool:
    markers = _content_words(item)
    markers.update(re.findall(r"[a-z][a-z0-9+.-]*://", item.lower()))
    if not markers:
        return False
    for record in records:
        lowered = record.lower()
        if any(marker in lowered for marker in markers) and _NEGATION.search(record):
            return True
    return False


def _content_words(text: str) -> set[str]:
    return {
        word for word in re.findall(r"[a-z][a-z0-9_+]{5,}", text.lower())
        if word not in _STOP_WORDS
    }


def evidence_texts_for(refs: list[str], project: ProjectDetail, document: dict | None) -> list[str]:
    """按引用取出 Fact、Attempt 或假设原文。找不到的引用不补理由。"""
    facts = {fact.id: fact.description for fact in project.facts}
    attempts: dict[str, dict] = {}
    hypotheses: dict[str, dict] = {}
    rows = document.get("hypotheses") if isinstance(document, dict) else None
    if isinstance(rows, dict):
        for key, row in rows.items():
            if not isinstance(row, dict):
                continue
            hypotheses[str(key)] = row
            stored = row.get("hypothesis_id")
            if isinstance(stored, str):
                hypotheses[stored] = row
            raw = row.get("attempts") or {}
            values = raw.values() if isinstance(raw, dict) else raw
            for attempt in values:
                if isinstance(attempt, dict) and isinstance(attempt.get("attempt_id"), str):
                    attempts[attempt["attempt_id"]] = attempt
    texts: list[str] = []
    for ref in refs:
        if ref in facts:
            texts.append(facts[ref])
            continue
        attempt = attempts.get(ref)
        if attempt is not None:
            texts.append(" ".join(
                str(attempt.get(key) or "") for key in ("method", "result", "failure_reason", "evidence")
            ))
            continue
        row = hypotheses.get(ref)
        if row is not None:
            pieces = [str(row.get(key) or "") for key in ("statement", "status")]
            cited = row.get("contradicting_evidence") or []
            if isinstance(cited, list):
                pieces.extend(str(item) for item in cited)
            texts.append(" ".join(pieces))
    return texts


def apply_review_decisions(
    client,
    project: ProjectDetail,
    decisions: list[ReviewDecision],
    *,
    basis_revision: int,
    current_document: dict | None,
) -> dict:
    """supersede 只在依据的台账版本仍是当前版本、且没有 Worker 持有时执行。

    keep 不另做一轮确认。版本已经变化时，supersede 留在 deferred，调用方保留候选。
    """
    current_revision = _revision(current_document)
    evidence_ok = current_revision == basis_revision
    deferred: list[str] = []
    applied: list[str] = []
    by_id = {intent.id: intent for intent in project.intents}
    for decision in decisions:
        intent = by_id.get(decision.intent_id)
        if intent is None or not intent_is_open(intent):
            continue
        record_review_event(
            "review_decision",
            project_id=project.project.id,
            intent_id=decision.intent_id,
            evidence_assessment=decision.evidence_assessment,
            disposition=decision.disposition,
            next_action=decision.next_action,
            evidence_refs=decision.evidence_refs,
            reason=decision.reason,
            ledger_revision=basis_revision,
        )
        if decision.disposition == "supersede":
            if not evidence_ok:
                deferred.append(intent.id)
                continue
            texts = evidence_texts_for(decision.evidence_refs, project, current_document)
            coverage = "unknown" if len(texts) != len(decision.evidence_refs) else supersede_coverage(
                intent.description, texts,
            )
            if not supersede_authorized(coverage):
                record_review_event(
                    "supersede_withheld",
                    project_id=project.project.id,
                    intent_id=intent.id,
                    ledger_revision=basis_revision,
                    coverage=coverage,
                    evidence_refs=decision.evidence_refs,
                )
                continue
            response = client.supersede_intent(
                project.project.id, intent.id, decision.reason, basis_revision,
            )
            if response.status_code == 409 and "claimed" in (response.text or ""):
                deferred.append(intent.id)
            elif response.ok:
                applied.append(intent.id)
                record_review_event(
                    "supersede_requested",
                    project_id=project.project.id,
                    intent_id=intent.id,
                    ledger_revision=basis_revision,
                    held=intent.worker is not None,
                )
            continue
        note = decision.reason
        if decision.evidence_refs:
            note = note + " [" + ", ".join(decision.evidence_refs) + "]"
        response = client.advise_intent(
            project.project.id,
            intent.id,
            decision.next_action or "continue",
            note,
            basis_revision,
        )
        if response.ok:
            applied.append(intent.id)
            if decision.next_action in ("reuse", "revalidate", "adjust"):
                record_review_event(
                    "advice_generated",
                    project_id=project.project.id,
                    intent_id=intent.id,
                    advice=decision.next_action,
                    ledger_revision=basis_revision,
                    reason=decision.reason,
                    evidence_refs=decision.evidence_refs,
                )
    return {
        "retain": bool(deferred),
        "stale": not evidence_ok,
        "deferred": deferred,
        "applied": applied,
        "decisions": len(decisions),
    }


def handle_review_output(
    model_output: str,
    *,
    client,
    project: ProjectDetail,
    basis_revision: int,
    current_document: dict | None,
) -> dict:
    return apply_review_decisions(
        client,
        project,
        parse_review_decisions(model_output),
        basis_revision=basis_revision,
        current_document=current_document,
    )


def _revision(document: dict | None) -> int | None:
    if not isinstance(document, dict) or not isinstance(document.get("revision"), int):
        return None
    return document["revision"]


def _decisions_in(chunk: str) -> list[ReviewDecision]:
    found: list[ReviewDecision] = []
    decoder = json.JSONDecoder()
    index = 0
    while index < len(chunk):
        brace = chunk.find("{", index)
        if brace < 0:
            return found
        try:
            payload, consumed = decoder.raw_decode(chunk[brace:])
        except json.JSONDecodeError:
            index = brace + 1
            continue
        decision = _decision(payload)
        if decision is not None:
            found.append(decision)
        index = brace + consumed
    return found


def _decision(payload: object) -> ReviewDecision | None:
    if not isinstance(payload, dict):
        return None
    assessment = payload.get("evidence_assessment")
    disposition = payload.get("disposition")
    intent_id = payload.get("intent_id")
    if assessment not in _ASSESSMENTS or disposition not in ("keep", "supersede"):
        return None
    if not isinstance(intent_id, str) or not intent_id.strip():
        return None
    action = payload.get("next_action")
    if disposition == "supersede":
        if action not in (None, "null"):
            return None
        action = None
    elif action not in _KEEP_ACTIONS:
        return None
    refs = payload.get("evidence_refs")
    if not isinstance(refs, list) or not all(isinstance(item, str) and item.strip() for item in refs):
        return None
    reason = payload.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        return None
    return ReviewDecision(
        intent_id=intent_id.strip(),
        evidence_assessment=assessment,
        disposition=disposition,
        next_action=action,
        evidence_refs=[item.strip() for item in refs],
        reason=reason.strip(),
    )
