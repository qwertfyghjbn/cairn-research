"""一次 Planner-Closer 维护。读受控台账副本，把分类提示交给模型，再按角色门提交。"""

from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path
import sys
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "cairn" / "src"))

from cairn.dispatcher.collaboration.phase import PhaseGate, unresolved_obligations, watermark_note
from cairn.dispatcher.ledger.document import validate_document
from cairn.dispatcher.ledger.prompt import render_planner_section
from cairn.dispatcher.ledger.propagate import bind_phase, ledger_update
from cairn.dispatcher.ledger.store import FileLedger
from cairn.dispatcher.ledger.updates import iter_ledger_payloads
from cairn.dispatcher.ledger.v4lite import note_prompt, rebuild_indexes, set_gate
from scripts.smoke_api_worker import load_env


def _neutralize(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if key in {"statement", "method", "result", "next_discriminating_experiment", "failure_reason", "text"} and isinstance(item, str):
                value[key] = "retained"
            elif key in {"supporting_evidence", "contradicting_evidence", "evidence"} and isinstance(item, list):
                value[key] = ["retained"] if item else []
            else:
                _neutralize(item)
    elif isinstance(value, list):
        for item in value:
            _neutralize(item)


def controlled_document(source: dict) -> dict:
    document = copy.deepcopy(source)
    obligation = document["obligations"]["c1"]
    ref = next(
        target["ref"] for target in obligation["targets"]
        if target.get("state") == "pending" and "/next@" not in str(target.get("ref"))
    )
    hypothesis = document["hypotheses"][ref]
    _neutralize(hypothesis)
    document["hypotheses"] = {ref: hypothesis}
    obligation["targets"] = [
        target for target in obligation["targets"]
        if target.get("ref") == ref or str(target.get("ref", "")).startswith(ref + "/")
    ]
    obligation["watch_hypotheses"] = [ref]
    document["obligations"] = {obligation["closure_id"]: obligation}
    document["dependencies"] = {}
    document["changes"] = []
    document["parser_receipts"] = []
    document["processed_update_ids"] = []
    document["sessions"] = []
    set_gate(document, "enforce")
    rebuild_indexes(document)
    note_prompt(document)
    return validate_document(document)


def _pending(document: dict) -> list[str]:
    return [ref for row in unresolved_obligations(document) for ref in row["pending"]]


def _message_text(payload: dict) -> str:
    choices = payload.get("choices") or []
    if not choices:
        return ""
    message = choices[0].get("message") or {}
    content = message.get("content")
    return content if isinstance(content, str) else ""


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--workdir", type=Path, required=True)
    args = parser.parse_args()
    source = json.loads(args.source.read_text(encoding="utf-8"))
    document = controlled_document(source)
    args.workdir.mkdir(parents=True, exist_ok=True)
    store = FileLedger(args.workdir / "hypothesis-ledger.json", task_id=document["task_id"])
    store.replace_document(document)
    gate = PhaseGate()
    bind_phase(store, gate)
    gate.begin_drain()
    frozen = gate.freeze(lambda: store.load()["revision"])
    viewed = gate.planner_view(store.load())
    section = render_planner_section(store.load(), path=str(store.path))
    prompt_ready = "classify_target" in section and f"revision {frozen}" in section
    cfg = load_env(args.env_file)
    key = cfg["LLM_API_KEY"]
    body = {
        "model": "deepseek-flash",
        "messages": [{"role": "user", "content": section}],
        "max_tokens": 1024,
        "thinking": {"type": "disabled"},
    }
    request = urllib.request.Request(
        "https://api.deepseek.com/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=90) as response:
            http_status = response.status
            payload = json.loads(response.read().decode("utf-8"))
            error = None
    except urllib.error.HTTPError as exc:
        http_status = exc.code
        payload = {}
        error = exc.read(500).decode("utf-8", errors="replace").replace(key, "[REDACTED]")
    except (urllib.error.URLError, TimeoutError) as exc:
        http_status = None
        payload = {}
        error = str(exc).replace(key, "[REDACTED]")
    text = _message_text(payload)
    fences = [item for _index, item, _raw in iter_ledger_payloads(text) if isinstance(item, dict)]
    before = store.load()
    pending_before = _pending(before)
    receipts = []
    if fences:
        submitted = ledger_update(
            store, fences[0], role="planner", base_revision=frozen,
        )
        receipts = [
            {"op": row.get("op"), "accepted": row.get("accepted"), "reason": row.get("reason")}
            for row in submitted.get("receipts") or []
        ]
    after = store.load()
    output = after["revision"]
    gate.note_planner_result(after)
    mark = gate.resume(output, output)
    reason_write = ledger_update(
        store,
        {"update_id": "u-reason-after", "ops": [
            {"op": "add_hypothesis", "hypothesis_id": "h-reason", "statement": "reason"},
        ]},
        role="reason",
        phase_epoch=gate.epoch,
    )
    stale = ledger_update(
        store,
        {"update_id": "u-stale-worker", "ops": [
            {"op": "add_hypothesis", "hypothesis_id": "h-stale", "statement": "stale"},
        ]},
        role="explore",
        phase_epoch=1,
    )
    pending_after = _pending(store.load())
    accepted = [row for row in receipts if row["accepted"]]
    if accepted and not pending_after:
        outcome = "classified"
        unresolved_reason = None
    else:
        outcome = "pending"
        if error:
            unresolved_reason = "model_unavailable"
        elif not fences:
            unresolved_reason = "no_classification_fence"
        elif not accepted:
            unresolved_reason = next((row["reason"] for row in receipts if row["reason"]), "classification_rejected")
        else:
            unresolved_reason = "pending_targets_remain"
    report = {
        "prompt_ready": prompt_ready,
        "prompt_chars": len(section),
        "http_status": http_status,
        "error": error,
        "frozen_revision": frozen,
        "planner_input_revision": viewed["input_revision"],
        "output_revision": store.load()["revision"],
        "outcome": outcome,
        "unresolved_reason": unresolved_reason,
        "pending_before": len(pending_before),
        "pending_after": len(pending_after),
        "accepted_ops": len(accepted),
        "receipts": receipts,
        "worker_watermark": watermark_note(mark),
        "worker_sees_output": mark["ledger_revision"] == output and store.load()["revision"] == output,
        "worker_phase": gate.phase,
        "stale_worker": stale.get("reason"),
        "reason_write": reason_write.get("reason"),
    }
    print(json.dumps(report, ensure_ascii=False))
    return 0 if prompt_ready and report["worker_sees_output"] and report["stale_worker"] == "stale_phase_epoch" and report["reason_write"] == "role_denied" else 1


if __name__ == "__main__":
    raise SystemExit(main())
