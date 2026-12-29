"""阶段边界：迟到提交、静默覆盖、维护期领取，以及 Planner / Reason 读到的版本。"""

from __future__ import annotations

import json
import threading
from pathlib import Path

from fastapi.testclient import TestClient

from cairn.dispatcher.collaboration.phase import (
    PhaseError,
    PhaseGate,
    bind_project_gate,
    watermark_note,
)
from cairn.dispatcher.ledger.propagate import bind_phase, ledger_update, replace_under_gate
from cairn.dispatcher.ledger.store import FileLedger
from cairn.dispatcher.ledger.watch import LedgerWatch
from cairn.server import db
from cairn.server.app import app


def _store(tmp_path: Path) -> FileLedger:
    return FileLedger(tmp_path / "hypothesis-ledger.json", task_id="phase")


def _add(epoch: int) -> dict:
    return {"update_id": f"u-add-{epoch}", "ops": [
        {"op": "add_hypothesis", "hypothesis_id": "h1", "statement": "option 8 is a fixed command"},
    ]}


def test_late_write_is_rejected_and_inflight_write_is_kept(tmp_path):
    store = _store(tmp_path)
    gate = PhaseGate()
    bind_phase(store, gate)
    epoch = gate.epoch
    assert gate.admit_write(epoch) is None
    settled = threading.Thread(target=lambda: gate.settle(lambda: store.load()["revision"]))
    settled.start()
    assert gate.closed.wait(timeout=2)
    late = {}

    def submit_late():
        late["result"] = ledger_update(store, {
            "update_id": "u-late",
            "ops": [{"op": "add_hypothesis", "hypothesis_id": "h-late", "statement": "late puns read"}],
        }, phase_epoch=epoch)

    late_thread = threading.Thread(target=submit_late)
    late_thread.start()
    kept = store.submit({
        "update_id": "u-inflight",
        "ops": [{"op": "add_hypothesis", "hypothesis_id": "h-kept", "statement": "already inside the boundary"}],
    })
    gate.finish_write()
    settled.join(timeout=2)
    late_thread.join(timeout=2)
    assert not settled.is_alive()
    assert not late_thread.is_alive()
    document, receipts = kept
    assert receipts[0]["accepted"]
    assert late["result"]["reason"] == "phase_closed"
    assert late["result"]["accepted"] == 0
    assert "h-late" not in document["hypotheses"]
    loaded = store.load()
    assert loaded["revision"] == document["revision"] == gate.frozen_revision
    assert "h-kept" in loaded["hypotheses"]
    assert "h-late" not in loaded["hypotheses"]
    assert "u-late" not in loaded["processed_update_ids"]


def test_stale_revision_does_not_overwrite_during_worker_phase(tmp_path):
    store = _store(tmp_path)
    gate = PhaseGate()
    bind_phase(store, gate)
    accepted = ledger_update(store, _add(gate.epoch), phase_epoch=gate.epoch)
    assert accepted["ok"]
    document = store.load()
    stale = ledger_update(store, {
        "update_id": "u-stale",
        "ops": [{
            "op": "update_hypothesis",
            "hypothesis_id": "h1",
            "status": "REFUTED",
            "contradicting_evidence": ["a different reading"],
            "observed_replace_revision": document["revision"] + 9,
        }],
    }, phase_epoch=gate.epoch)
    assert stale["ok"] is False
    loaded = store.load()
    assert loaded["revision"] == document["revision"]
    assert loaded["hypotheses"]["h1"]["status"] == "OPEN"
    assert loaded["hypotheses"]["h1"]["statement"] == "option 8 is a fixed command"


def test_planner_and_reason_read_the_settled_phase(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_db_path", None)
    db.configure(tmp_path / "phase.db")
    store = _store(tmp_path)
    gate = PhaseGate()
    bind_phase(store, gate)
    ledger_update(store, _add(gate.epoch), phase_epoch=gate.epoch)
    frozen = gate.settle(lambda: store.load()["revision"])
    document = store.load()
    skipped = gate.planner_view(document)
    assert skipped["skipped"] is True
    assert skipped["input_revision"] == frozen
    assert gate.planner_input_revision == frozen
    moved = dict(document)
    moved["revision"] = frozen + 1
    try:
        gate.planner_view(moved)
    except PhaseError as exc:
        assert exc.reason == "input_moved"
    else:
        raise AssertionError("planner accepted a moved ledger")
    gate.note_substantive(False)
    gate.close_planner()
    assert gate.reason_view(document) is None

    with TestClient(app) as http:
        created = http.post("/projects", json={
            "title": "phase", "origin": "start", "goal": "finish", "bootstrap_enabled": False,
        })
        project_id = created.json()["project"]["id"]
        bind_project_gate(project_id, gate)
        try:
            refused = http.post(
                f"/projects/{project_id}/reason/claim",
                json={"worker": "reasoner", "trigger": "ledger-review:1"},
            )
            assert refused.status_code == 409
            assert http.get(f"/projects/{project_id}").json()["project"]["reason"] is None
            gate.phase = "planner"
            gate.note_substantive(True)
            gate.close_planner()
            view = gate.reason_view(document)
            assert view["phase"] == "reason"
            assert view["ledger_revision"] == frozen
            assert view["planner_input_revision"] == frozen
            assert view["frozen_revision"] == frozen
            opened = http.post(
                f"/projects/{project_id}/reason/claim",
                json={"worker": "reasoner", "trigger": "ledger-review:1"},
            )
            assert opened.status_code == 200
            assert opened.json()["reason"]["worker"] == "reasoner"
        finally:
            bind_project_gate(project_id, None)


def test_watermark_keeps_processed_revision_apart_from_unresolved(tmp_path):
    store = _store(tmp_path)
    gate = PhaseGate()
    bind_phase(store, gate)
    ledger_update(store, _add(gate.epoch), phase_epoch=gate.epoch)
    gate.settle(lambda: store.load()["revision"])
    document = store.load()
    document["obligations"] = {
        "c1": {"id": "c1", "status": "open", "targets": [{"ref": "h1", "state": "pending"}]},
    }
    store.replace_document(document)
    view = gate.planner_view(store.load())
    assert view["skipped"] is False
    assert view["unresolved_obligations"] == [{"id": "c1", "status": "open", "pending": ["h1"]}]
    gate.close_planner()
    watermark = gate.resume(store.load()["revision"])
    assert watermark["planner_input_revision"] == watermark["ledger_revision"]
    assert watermark["unresolved_obligations"][0]["pending"] == ["h1"]
    note = watermark_note(watermark)
    assert str(watermark["ledger_revision"]) in note
    assert str(watermark["planner_input_revision"]) in note
    assert "h1" in note
    assert "must" not in note.lower()


def test_maintenance_rejects_claims_and_resume_rejects_stale_epoch(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_db_path", None)
    db.configure(tmp_path / "claims.db")
    gate = PhaseGate()
    epoch = gate.epoch
    with TestClient(app) as http:
        created = http.post("/projects", json={
            "title": "claims", "origin": "start", "goal": "finish", "bootstrap_enabled": False,
        })
        project_id = created.json()["project"]["id"]
        bind_project_gate(project_id, gate)
        try:
            held = http.post(f"/projects/{project_id}/intents", json={
                "from": ["origin"], "description": "keep looking", "creator": "tester",
            }).json()
            open_intent = http.post(f"/projects/{project_id}/intents", json={
                "from": ["origin"], "description": "not held", "creator": "tester",
            }).json()
            claimed = http.post(
                f"/projects/{project_id}/intents/{held['id']}/heartbeat",
                json={"worker": "holder", "phase_epoch": epoch},
            )
            assert claimed.status_code == 200
            gate.settle(lambda: 0)
            stolen = http.post(
                f"/projects/{project_id}/intents/{held['id']}/heartbeat",
                json={"worker": "other", "phase_epoch": gate.epoch},
            )
            assert stolen.status_code == 409
            renewed = http.post(
                f"/projects/{project_id}/intents/{held['id']}/heartbeat",
                json={"worker": "holder", "phase_epoch": gate.epoch},
            )
            assert renewed.status_code == 409
            grabbed = http.post(
                f"/projects/{project_id}/intents/{open_intent['id']}/heartbeat",
                json={"worker": "other", "phase_epoch": gate.epoch},
            )
            assert grabbed.status_code == 409
            current = http.get(f"/projects/{project_id}").json()["intents"]
            by_id = {item["id"]: item for item in current}
            assert by_id[held["id"]]["worker"] == "holder"
            assert by_id[open_intent["id"]]["worker"] is None
            watermark = gate.resume(0)
            stale = http.post(
                f"/projects/{project_id}/intents/{open_intent['id']}/heartbeat",
                json={"worker": "other", "phase_epoch": epoch},
            )
            assert stale.status_code == 409
            assert stale.json()["detail"] == "stale_phase_epoch"
            resumed = http.post(
                f"/projects/{project_id}/intents/{open_intent['id']}/heartbeat",
                json={"worker": "other", "phase_epoch": watermark["phase_epoch"]},
            )
            assert resumed.status_code == 200
            http.post(
                f"/projects/{project_id}/intents/{open_intent['id']}/release",
                json={"worker": "other"},
            )
            http.post(
                f"/projects/{project_id}/intents/{open_intent['id']}/supersede",
                json={"reason": "premise is gone", "ledger_revision": 0},
            )
            again = http.post(
                f"/projects/{project_id}/intents/{open_intent['id']}/heartbeat",
                json={"worker": "other", "phase_epoch": watermark["phase_epoch"]},
            )
            assert again.status_code == 409
            final = http.get(f"/projects/{project_id}").json()["intents"]
            stopped = next(item for item in final if item["id"] == open_intent["id"])
            assert stopped["worker"] is None
            assert stopped["superseded_at"] is not None
        finally:
            bind_project_gate(project_id, None)


def test_holder_can_renew_during_drain_and_a_new_claim_cannot(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_db_path", None)
    db.configure(tmp_path / "drain-claims.db")
    gate = PhaseGate()
    epoch = gate.epoch
    with TestClient(app) as http:
        created = http.post("/projects", json={
            "title": "drain", "origin": "start", "goal": "finish", "bootstrap_enabled": False,
        })
        project_id = created.json()["project"]["id"]
        bind_project_gate(project_id, gate)
        try:
            held = http.post(f"/projects/{project_id}/intents", json={
                "from": ["origin"], "description": "keep looking", "creator": "tester",
            }).json()
            other = http.post(f"/projects/{project_id}/intents", json={
                "from": ["origin"], "description": "not held", "creator": "tester",
            }).json()
            assert http.post(
                f"/projects/{project_id}/intents/{held['id']}/heartbeat",
                json={"worker": "holder", "phase_epoch": epoch},
            ).status_code == 200
            gate.begin_drain()
            renewed = http.post(
                f"/projects/{project_id}/intents/{held['id']}/heartbeat",
                json={"worker": "holder", "phase_epoch": epoch},
            )
            blocked = http.post(
                f"/projects/{project_id}/intents/{other['id']}/heartbeat",
                json={"worker": "other", "phase_epoch": epoch},
            )
            assert renewed.status_code == 200
            assert blocked.status_code == 409
            assert blocked.json()["detail"] == "phase_closed"
        finally:
            bind_project_gate(project_id, None)


def test_drain_lets_the_current_epoch_finish_then_rejects_it(tmp_path):
    store = _store(tmp_path)
    gate = PhaseGate()
    bind_phase(store, gate)
    epoch = gate.epoch
    phase_id = gate.begin_drain()
    assert phase_id == "phase-1"
    assert gate.writes_open and not gate.claims_open
    finished = ledger_update(store, {
        "update_id": "u-finish",
        "ops": [{"op": "add_hypothesis", "hypothesis_id": "h-finish", "statement": "submitted at the boundary"}],
    }, phase_epoch=epoch)
    assert finished["ok"]
    stale = ledger_update(store, {
        "update_id": "u-other-epoch",
        "ops": [{"op": "add_hypothesis", "hypothesis_id": "h-stale", "statement": "wrong epoch"}],
    }, phase_epoch=epoch + 1)
    assert stale["ok"] is False
    assert "h-stale" not in store.load()["hypotheses"]
    assert gate.admit_write(epoch) is None
    frozen = threading.Thread(target=lambda: gate.freeze(lambda: store.load()["revision"]))
    frozen.start()
    assert gate.closed.wait(timeout=2)
    kept = store.submit({
        "update_id": "u-inflight",
        "ops": [{"op": "add_hypothesis", "hypothesis_id": "h-kept", "statement": "already inside the boundary"}],
    })
    gate.finish_write()
    frozen.join(timeout=2)
    assert not frozen.is_alive()
    document, receipts = kept
    assert receipts[0]["accepted"]
    assert "h-finish" in document["hypotheses"]
    assert "h-kept" in document["hypotheses"]
    late = ledger_update(store, {
        "update_id": "u-after",
        "ops": [{"op": "add_hypothesis", "hypothesis_id": "h-after", "statement": "old epoch after freeze"}],
    }, phase_epoch=epoch)
    assert late["accepted"] == 0
    loaded = store.load()
    assert "h-after" not in loaded["hypotheses"]
    assert "u-after" not in loaded["processed_update_ids"]
    assert gate.frozen_revision == loaded["revision"]
    assert gate.phase == "planner"


def _assistant(session_id: str, update_id: str, hypothesis_id: str) -> str:
    payload = json.dumps({
        "update_id": update_id,
        "ops": [{"op": "add_hypothesis", "hypothesis_id": hypothesis_id, "statement": hypothesis_id}],
    })
    return "\n".join([
        json.dumps({"type": "session", "id": session_id}),
        json.dumps({"type": "message_end", "message": {
            "role": "assistant",
            "content": [{"type": "text", "text": f"```ledger\n{payload}\n```"}],
        }}),
        "",
    ])


def test_watch_submit_during_reason_does_not_move_the_frozen_revision(tmp_path):
    store = _store(tmp_path)
    gate = PhaseGate()
    bind_phase(store, gate)
    started = gate.epoch
    gate.begin_drain()
    draining = LedgerWatch(store, phase_epoch=started)
    draining.feed_text(_assistant("sess-drain", "u-drain", "h-drain"))
    loaded = store.load()
    assert "sess-drain:h-drain" in loaded["hypotheses"]
    frozen = loaded["revision"]
    gate.freeze(lambda: frozen)
    reason = LedgerWatch(store, phase_epoch=gate.epoch)
    reason.feed_text(_assistant("sess-reason", "u-reason", "h-reason"))
    kept = store.load()
    assert kept["revision"] == frozen
    assert "sess-reason:h-reason" not in kept["hypotheses"]
    assert reason.stats["ops_accepted"] == 0
    replaced = dict(kept)
    replaced["hypotheses"] = {**kept["hypotheses"], "h-side": {"statement": "side write"}}
    assert replace_under_gate(store, replaced, gate.epoch) == "phase_closed"
    assert "h-side" not in store.load()["hypotheses"]
    assert store.load()["revision"] == frozen
