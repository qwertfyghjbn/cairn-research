"""角色写入权限：epoch 标明阶段，角色决定能不能改台账。"""

from __future__ import annotations

import json
import threading
from pathlib import Path

from cairn.dispatcher.collaboration.phase import PhaseGate, reason_ledger_commits
from cairn.dispatcher.contracts import parse_json_output, validate_reason_payload
from cairn.dispatcher.ledger.propagate import bind_phase, ledger_update
from cairn.dispatcher.ledger.store import FileLedger
from cairn.dispatcher.ledger.watch import LedgerWatch
from cairn.dispatcher.models import ReasonCheckpoint
from conftest import make_project
from test_intent_review import _loop, _summary
from test_phase_protocol import _arm


def _store(tmp_path: Path) -> FileLedger:
    return FileLedger(tmp_path / "hypothesis-ledger.json", task_id="phase")


def _assistant(session_id: str, blocks: list[dict]) -> str:
    fences = "\n".join(f"```ledger\n{json.dumps(block)}\n```" for block in blocks)
    return "\n".join([
        json.dumps({"type": "session", "id": session_id}),
        json.dumps({"type": "message_end", "message": {
            "role": "assistant",
            "content": [{"type": "text", "text": fences}],
        }}),
        "",
    ])


def _add(hypothesis_id: str) -> dict:
    return {"update_id": f"u-{hypothesis_id}", "ops": [
        {"op": "add_hypothesis", "hypothesis_id": hypothesis_id, "statement": hypothesis_id},
    ]}


def test_drain_keeps_a_submit_that_already_entered(tmp_path):
    store = _store(tmp_path)
    gate = PhaseGate()
    bind_phase(store, gate)
    epoch = gate.epoch
    gate.begin_drain()
    assert gate.admit_claim(epoch) == "phase_closed"
    watch = LedgerWatch(store, phase_epoch=epoch, writer_role="explore")
    watch.feed_text(_assistant("sess-drain", [{
        "update_id": "u-drain",
        "ops": [{"op": "add_hypothesis", "hypothesis_id": "h-drain", "statement": "boundary"}],
    }]))
    assert "sess-drain:h-drain" in store.load()["hypotheses"]
    assert gate.admit_write(epoch, role="explore") is None
    frozen = threading.Thread(target=lambda: gate.freeze(lambda: store.load()["revision"]))
    frozen.start()
    assert gate.closed.wait(timeout=2)
    kept = store.submit({
        "update_id": "u-kept",
        "ops": [{"op": "add_hypothesis", "hypothesis_id": "h-kept", "statement": "already inside"}],
    })
    gate.finish_write()
    frozen.join(timeout=2)
    assert not frozen.is_alive()
    document, receipts = kept
    assert receipts[0]["accepted"]
    assert "h-kept" in document["hypotheses"]
    assert "sess-drain:h-drain" in document["hypotheses"]


def test_freeze_rejects_a_late_worker_write(tmp_path):
    store = _store(tmp_path)
    gate = PhaseGate()
    bind_phase(store, gate)
    epoch = gate.epoch
    assert ledger_update(store, _add("h-before"), phase_epoch=epoch)["ok"]
    revision = store.load()["revision"]
    gate.begin_drain()
    gate.freeze(lambda: revision)
    late = LedgerWatch(store, phase_epoch=epoch, writer_role="explore")
    late.feed_text(_assistant("sess-late", [_add("h-late")]))
    current = ledger_update(store, _add("h-current"), phase_epoch=gate.epoch, role="explore")
    loaded = store.load()
    assert loaded["revision"] == revision
    assert "sess-late:h-late" not in loaded["hypotheses"]
    assert "h-current" not in loaded["hypotheses"]
    assert current["reason"] == "phase_closed"
    assert late.stats["ops_accepted"] == 0


def test_planner_writes_a_classification_from_the_frozen_snapshot(tmp_path):
    store = _store(tmp_path)
    seeded = ledger_update(store, {"update_id": "u-seed", "ops": [
        {"op": "add_hypothesis", "hypothesis_id": "h1", "statement": "claim"},
        {"op": "register_attempt", "hypothesis_id": "h1", "attempt_id": "a1",
         "method": "read", "status": "SUCCESS", "result": "observed", "evidence": ["a1 log"]},
    ]})
    assert seeded["ok"]
    gate = PhaseGate()
    bind_phase(store, gate)
    gate.begin_drain()
    frozen = gate.freeze(lambda: store.load()["revision"])
    view = gate.planner_view(store.load())
    assert view["input_revision"] == frozen
    closure_id = next(
        row["closure_id"] for row in store.load()["obligations"].values() if row["status"] == "open"
    )
    classify = {"update_id": "u-class", "ops": [
        {"op": "classify_target", "closure_id": closure_id, "ref": "h1", "classification": "unaffected"},
    ]}
    explore = ledger_update(store, classify, role="explore", phase_epoch=gate.epoch)
    assert explore["reason"] == "phase_closed"
    mismatch = ledger_update(store, classify, role="planner", base_revision=frozen + 1, phase_epoch=gate.epoch)
    assert mismatch["reason"] == "snapshot_mismatch"
    accepted = ledger_update(store, classify, role="planner", base_revision=frozen, phase_epoch=999)
    assert accepted["ok"]
    updated = store.load()
    assert updated["revision"] == frozen + 1
    target = next(
        row for row in updated["obligations"][closure_id]["targets"]
        if row["ref"] == "h1"
    )
    assert target["state"] == "resolved"
    again = ledger_update(store, {"update_id": "u-again", "ops": classify["ops"]},
                          role="planner", base_revision=frozen)
    assert again["reason"] == "snapshot_mismatch"
    assert store.load()["revision"] == frozen + 1
    gate.note_planner_result(updated)
    mark = gate.resume(updated["revision"])
    assert mark["ledger_revision"] == updated["revision"]
    assert mark["planner_input_revision"] == frozen
    assert gate.planner_output_revision == updated["revision"]
    assert [ref for row in mark["unresolved_obligations"] for ref in row["pending"]] == [
        target["ref"] for target in updated["obligations"][closure_id]["targets"] if target["state"] == "pending"
    ]


def test_reason_fence_does_not_change_the_ledger_when_planning_json_is_valid(tmp_path):
    store = _store(tmp_path)
    gate = PhaseGate()
    bind_phase(store, gate)
    revision = store.load()["revision"]
    opened = ledger_update(
        store, _add("h-reason"), phase_epoch=gate.epoch, role="reason",
    )
    assert opened["reason"] == "role_denied"
    bare = FileLedger(tmp_path / "bare.json", task_id="phase")
    assert ledger_update(bare, _add("h-bare"), role="reason")["reason"] == "role_denied"
    watch = LedgerWatch(store, phase_epoch=gate.epoch, writer_role="reason")
    watch.feed_text(_assistant("sess-reason", [_add("h-fence")]))
    planning = parse_json_output('{"intents":[{"from":["f001"],"description":"look"}]}')
    kind, data = validate_reason_payload(planning, open_intents_empty=False, max_intents=3)
    assert kind == "intents"
    assert data[0]["description"] == "look"
    settled = watch.settle_reason_writes(contract_valid=True)
    loaded = store.load()
    assert loaded["revision"] == revision
    assert loaded["hypotheses"] == {}
    assert settled["applied"] == 0
    assert settled["discarded"] == 1
    assert "h-bare" not in bare.load()["hypotheses"]


def test_contract_invalid_discards_every_ledger_block(tmp_path):
    store = _store(tmp_path)
    gate = PhaseGate()
    bind_phase(store, gate)
    revision = store.load()["revision"]
    blocks = [_add("h-one"), _add("h-two")]
    watch = LedgerWatch(store, phase_epoch=gate.epoch, writer_role="reason")
    watch.feed_text(_assistant("sess-bad", blocks) + "\nnot-json {\n")
    try:
        parse_json_output("not-json {")
    except Exception:
        contract_valid = False
    else:
        contract_valid = True
    assert contract_valid is False
    assert reason_ledger_commits(blocks, contract_valid=False, allow_ledger=True) == []
    assert reason_ledger_commits(blocks, contract_valid=True, allow_ledger=True) == blocks
    settled = watch.settle_reason_writes(contract_valid=False)
    loaded = store.load()
    assert loaded["revision"] == revision
    assert loaded["hypotheses"] == {}
    assert settled == {"held": 2, "applied": 0, "discarded": 2}


def test_backoff_keeps_one_planning_opportunity():
    loop = _loop()
    project = make_project(intents=[])
    dispatched = _arm(loop, project, lambda _project_id: {"revision": 0, "hypotheses": {}})
    loop.reason_checkpoints["proj_001"] = ReasonCheckpoint(
        fact_count=2, hint_count=0, open_intent_count=0,
    )
    loop.failure_policy.record_failure(("proj_001", "reason", None), "generic", "w")
    assert loop._try_dispatch_project(_summary()) is False
    assert loop._try_dispatch_project(_summary()) is False
    assert loop.planning_decisions == {}
    assert loop._phase_gate("proj_001").phase == "worker"
    for circuits in loop.failure_policy.circuits.values():
        for circuit in circuits.values():
            circuit.backoff_until = 0
    assert loop._try_dispatch_project(_summary()) is True
    assert list(loop.planning_decisions["proj_001"]) == ["phase-1"]
    assert dispatched == ["planning:phase-1"]
    assert loop._try_dispatch_project(_summary()) is False
    assert dispatched == ["planning:phase-1"]


def test_closed_gate_records_skip_and_keeps_the_obligation():
    loop = _loop()
    gate = loop._phase_gate("proj_001")
    document = {
        "revision": 0,
        "obligations": {"c1": {
            "status": "open",
            "closure_id": "c1",
            "targets": [{"ref": "h3", "state": "pending"}],
        }},
    }
    gate.begin_drain()
    gate.freeze(lambda: 0)
    result = loop._run_planner_closer(gate, document)
    assert result["maintenance_skip"] == "v4lite_gate_off"
    assert result["output_revision"] == 0
    assert document["obligations"]["c1"]["status"] == "open"
    assert document["obligations"]["c1"]["targets"][0]["state"] == "pending"
