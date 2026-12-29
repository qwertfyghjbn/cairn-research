"""受控台账上的一次生产调度维护。模型调用走调度器交给它的同一段提示。"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "cairn" / "src"))
sys.path.insert(0, str(ROOT / "cairn" / "tests"))

from cairn.dispatcher.ledger.document import apply_update, new_document
from cairn.dispatcher.ledger.runtime import LedgerSettings
from cairn.dispatcher.ledger.store import FileLedger
from cairn.dispatcher.ledger.v4lite import set_gate
from cairn.dispatcher.models import ReasonCheckpoint
from scripts.smoke_api_worker import load_env
from test_intent_review import _loop, _summary
from test_ledger_v4lite import _add, _attempt, _classify, _open
from test_phase_protocol import _arm, _events, _fail_reason


def _call(prompt: str, key: str) -> tuple[str, str | None]:
    body = {
        "model": "deepseek-flash",
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": 2048,
        "thinking": {"type": "disabled"},
    }
    request = urllib.request.Request(
        "https://api.deepseek.com/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            payload = json.loads(response.read().decode("utf-8"))
            status = response.status
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace").replace(key, "[REDACTED]")
        raise RuntimeError(f"http {exc.code}: {detail[:400]}") from None
    choices = payload.get("choices") or []
    message = (choices[0].get("message") or {}) if choices else {}
    text = message.get("content")
    if not isinstance(text, str):
        raise RuntimeError(f"empty model content status={status}")
    usage = payload.get("id")
    return text, usage if isinstance(usage, str) else None


def _maintenance(workdir: Path, key: str) -> dict:
    document, receipts = apply_update(new_document("chain"), {"update_id": "u1", "ops": [
        _add("h1", next_text="old next"),
        _attempt("h1", "a1"),
    ]}, now_ns=1)
    if not all(row["accepted"] for row in receipts):
        return {"ok": False, "error": "seed_rejected"}
    set_gate(document, "enforce")
    store = FileLedger(workdir / "ledger.json", task_id="chain")
    store.replace_document(document)
    obligation = _open(store.load())
    loop = _loop()
    from conftest import make_project
    project = make_project(intents=[])
    settings = LedgerSettings(task="chain", path=store.path, v4lite_gate="enforce")
    loop.config = loop.config.model_copy(update={
        "runtime": loop.config.runtime.model_copy(update={"hypothesis_ledger": settings}),
    })
    loop.planner_store = store
    seen: list[str] = []

    def model(prompt: str):
        seen.append(prompt)
        text, session = _call(prompt, key)
        return text, session or "model-session"

    loop.planner_model = model
    loop.worker_unhealthy_until = {}
    loop.worker_rejected_until = {}
    dispatched = _arm(loop, project, lambda _project_id: store.load())
    loop.reason_checkpoints["proj_001"] = ReasonCheckpoint(
        fact_count=2, hint_count=0, open_intent_count=0,
    )
    dispatched_ok = loop._try_dispatch_project(_summary())
    prompt = seen[0] if seen else ""
    updated = store.load()
    gate = loop._phase_gate("proj_001")
    log_path = workdir / "events.jsonl"
    completed = next((row for row in _events(log_path) if row["kind"] == "planner_maintenance_completed"), {})
    if dispatched_ok:
        future = next(iter(loop.futures))
        future.set_result("success")
        loop._reap_futures()
    mark = gate.last_watermark or {}
    pending = [
        ref
        for row in (mark.get("unresolved_obligations") or [])
        for ref in (row.get("pending") or [])
    ]
    return {
        "ok": bool(completed.get("accepted")) and gate.reason_input_revision == updated["revision"],
        "dispatched_reason": bool(dispatched_ok),
        "prompt_has_closure": "## Closure" in prompt and "Pending:" in prompt,
        "prompt_has_frozen_revision": f"revision {document['revision']}" in prompt,
        "input_revision": completed.get("input_revision"),
        "output_revision": completed.get("output_revision"),
        "reason_input_revision": gate.reason_input_revision,
        "accepted": completed.get("accepted"),
        "rejected": completed.get("rejected"),
        "error": completed.get("error"),
        "session_id": completed.get("session_id"),
        "worker_revision": mark.get("ledger_revision"),
        "worker_planner_input": mark.get("planner_input_revision"),
        "worker_pending": pending,
        "phase_after_resume": gate.phase,
        "dispatched": dispatched,
        "hypothesis_next": (updated.get("hypotheses") or {}).get("h1", {}).get("next_discriminating_experiment"),
        "closure_id": obligation["closure_id"],
    }


def _contract(workdir: Path) -> dict:
    from conftest import make_project
    loop = _loop()
    project = make_project(intents=[])
    os.environ["CAIRN_REVIEW_LOG"] = str(workdir / "contract-events.jsonl")
    dispatched = _arm(loop, project, lambda _project_id: {"revision": 0, "hypotheses": {}})
    loop.worker_unhealthy_until = {}
    loop.worker_rejected_until = {}
    loop.reason_checkpoints["proj_001"] = ReasonCheckpoint(fact_count=2, hint_count=0, open_intent_count=0)
    loop._try_dispatch_project(_summary())
    _fail_reason(loop, "failed:contract_invalid")
    during = loop._try_dispatch_project(_summary())
    for circuits in loop.failure_policy.circuits.values():
        for circuit in circuits.values():
            circuit.backoff_until = 0
    loop._try_dispatch_project(_summary())
    _fail_reason(loop, "failed:contract_invalid")
    for circuits in loop.failure_policy.circuits.values():
        for circuit in circuits.values():
            circuit.backoff_until = 0
    loop._try_dispatch_project(_summary())
    _fail_reason(loop, "failed:contract_invalid")
    after = loop._try_dispatch_project(_summary())
    kinds = [row["kind"] for row in _events(workdir / "contract-events.jsonl")]
    gate = loop._phase_gate("proj_001")
    return {
        "ok": during is False and after is False and list(loop.planning_decisions["proj_001"]) == ["phase-1"]
        and gate.phase == "reason" and "planning_contract_exhausted" in kinds and "phase-2" not in json.dumps(kinds),
        "dispatched": dispatched,
        "phase": gate.phase,
        "phase_ids": list(loop.planning_decisions["proj_001"]),
        "exhausted": "planning_contract_exhausted" in kinds,
    }


def main() -> int:
    env_file = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT.parents[1] / ".env"
    workdir = ROOT / "runs" / "planner-phase-chain"
    workdir.mkdir(parents=True, exist_ok=True)
    os.environ["CAIRN_REVIEW_LOG"] = str(workdir / "events.jsonl")
    key = load_env(env_file)["LLM_API_KEY"]
    report = {"maintenance": _maintenance(workdir, key), "contract": _contract(workdir)}
    report["ok"] = bool(report["maintenance"]["ok"] and report["contract"]["ok"]
                         and report["maintenance"]["prompt_has_closure"]
                         and report["maintenance"]["prompt_has_frozen_revision"])
    (workdir / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"ok": report["ok"], "report": str(workdir / "report.json")}, ensure_ascii=False))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
