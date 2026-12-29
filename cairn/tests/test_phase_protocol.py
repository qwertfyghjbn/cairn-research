"""一个 Worker 阶段只判决一次，所有触发来源汇进同一次判决。"""

from __future__ import annotations

import json
from concurrent.futures import Future

from cairn.dispatcher.collaboration.planning import (
    disposition_delta,
    evaluate_planning_opportunity,
    summarize_planning,
    supersede_authorized_coverage,
)
from cairn.dispatcher.ledger.document import apply_update, new_document
from cairn.dispatcher.ledger.runtime import LedgerSettings
from cairn.dispatcher.ledger.store import FileLedger
from cairn.dispatcher.ledger.v4lite import set_gate
from cairn.dispatcher.models import ReasonCheckpoint, RunningTask
from cairn.dispatcher.runtime.cancellation import TaskCancellation
from cairn.dispatcher.tasks.intent_review import supersede_authorized
from cairn.server.models import Fact, Hint
from conftest import make_intent, make_project
from test_intent_review import _client, _loop, _summary
from test_ledger_v4lite import _add, _attempt, _classify, _open


def _block_explore(loop) -> None:
    def blocked(key):
        if key[1] == "explore":
            return ("circuit_open", {
                "failure_class": "held", "retry_count": 1, "retry_limit": 1,
                "terminal_reason": "circuit_open:held",
            })
        return None

    loop._circuit_blocked = blocked


def _arm(loop, project, reader):
    loop.client = _client(project)
    loop.ledger_shadow_reader = reader
    loop.reason_checkpoints["proj_001"] = ReasonCheckpoint(
        fact_count=len(project.facts), hint_count=len(project.hints), open_intent_count=1,
    )
    dispatched: list[str] = []

    def dispatch(*args):
        dispatched.append(args[2])
        future = Future()
        loop.futures[future] = RunningTask(
            "proj_001", "reason", "reasoner", TaskCancellation(),
            fact_count=len(project.facts), hint_count=len(project.hints),
            open_intent_count=sum(1 for intent in project.intents if intent.superseded_at is None and intent.to is None),
        )
        return True

    loop._dispatch_reason = dispatch
    loop._dispatch_explore = lambda *_args: dispatched.append("explore") or True
    return dispatched


def test_claimable_intent_keeps_the_worker_phase():
    loop = _loop()
    intent = make_intent()
    intent.worker = None
    project = make_project(intents=[intent])
    dispatched = _arm(loop, project, lambda _project_id: {"revision": 1, "hypotheses": {}})
    assert loop._try_dispatch_project(_summary())
    assert dispatched == ["explore"]
    assert loop.planning_decisions == {}
    assert loop._phase_gate("proj_001").phase == "worker"
    assert loop._dispatch_pending_review(project) is False


def test_one_phase_folds_candidates_facts_and_hints_into_one_decision():
    loop = _loop()
    intent = make_intent()
    intent.worker = None
    project = make_project(intents=[intent])
    first = {"revision": 1, "hypotheses": {"h9": {"status": "OPEN", "next_discriminating_experiment": "look", "attempts": {}}}}
    second = {"revision": 2, "hypotheses": {"h9": {"status": "REFUTED", "next_discriminating_experiment": "look", "attempts": {}}}}
    documents = [first, second, second]
    dispatched = _arm(loop, project, lambda _project_id: documents.pop(0))
    assert loop._try_dispatch_project(_summary())
    project.facts.append(Fact(id="f002", description="another observation"))
    project.hints.append(Hint(id="h002", content="another clue", creator="human", created_at="2026-01-02T00:00:00Z"))
    project.intents[0].superseded_at = "2026-01-02T00:00:00Z"
    assert loop._try_dispatch_project(_summary())
    book = loop.planning_decisions["proj_001"]
    assert list(book) == ["phase-1"]
    decision = book["phase-1"]
    assert decision["dispatch"] is True
    assert "fact_changed" in decision["rules"]
    assert "hint_changed" in decision["rules"]
    assert "open_intents_finished" in decision["rules"]
    assert dispatched == ["explore", "planning:phase-1"]
    assert loop._try_dispatch_project(_summary()) is False
    assert dispatched == ["explore", "planning:phase-1"]
    assert list(loop.planning_decisions["proj_001"]) == ["phase-1"]
    assert loop._phase_gate("proj_001").phase == "reason"


def test_related_refutation_starts_one_reason_and_partial_does_not_authorize_close():
    loop = _loop()
    intent = make_intent()
    intent.worker = None
    intent.description = "A fabricated session bypasses authentication."
    intent.review_note = "session premise [h1]"
    project = make_project(intents=[intent])
    _block_explore(loop)
    document = {"revision": 4, "hypotheses": {"h1": {
        "status": "REFUTED",
        "statement": "A fabricated session bypasses authentication.",
        "contradicting_evidence": ["A fabricated session bypasses authentication and was rejected."],
        "next_discriminating_experiment": "",
        "attempts": {},
    }}}
    loop.phase_baselines = {"proj_001": {"h1": {"status": "OPEN", "next": "", "attempts": {}}}}
    loop._ledger_shadow_seen = {"proj_001": {"h1": {"status": "OPEN", "next": "", "attempts": {}}}}
    dispatched = _arm(loop, project, lambda _project_id: document)
    assert loop._try_dispatch_project(_summary())
    decision = loop.planning_decisions["proj_001"]["phase-1"]
    assert decision["rules"] == ["premise_refuted"]
    assert decision["dispatch"] is True
    assert decision["authorize_supersede"] is False
    assert dispatched == ["planning:phase-1"]
    assert supersede_authorized("partial") is False
    assert supersede_authorized("covered") is True
    partial_intent = make_intent("i-partial")
    partial_intent.review_note = "probe [h1]"
    partial_intent.description = "try glob://secret, and php://filter"
    partial = evaluate_planning_opportunity(
        phase_id="phase-9",
        worker_candidates=[],
        fact_delta=0,
        hint_delta=0,
        intent_changes={"previous_open": 1, "open_count": 1},
        settled_snapshot={"revision": 3, "hypotheses": {"h1": {
            "status": "OPEN",
            "next_discriminating_experiment": "",
            "attempts": {"a1": {"status": "SUCCESS", "method": "try", "result": "glob://secret was rejected"}},
        }}},
        planner_result={"input_revision": 3, "output_revision": 3, "changes": []},
        open_intents=[partial_intent],
        baseline={"h1": {"status": "OPEN", "next": "", "attempts": {}}},
    )
    assert partial["dispatch"] is True
    assert partial["rules"] == ["evidence_may_invalidate"]
    assert partial["authorize_supersede"] is False
    assert supersede_authorized_coverage("partial") is False


def test_maintenance_plans_the_next_wave_without_an_open_intent():
    before = {"status": "OPEN", "next": "retry the same patch", "attempts": {}}
    changed = evaluate_planning_opportunity(
        phase_id="phase-2",
        worker_candidates=[],
        fact_delta=0,
        hint_delta=0,
        intent_changes={"previous_open": 0, "open_count": 0},
        settled_snapshot={"revision": 5, "hypotheses": {"h1": {
            "status": "OPEN", "next_discriminating_experiment": "parse the constructor at 0x8222810", "attempts": {},
        }}},
        planner_result={
            "input_revision": 2,
            "output_revision": 5,
            "changes": [{"op": "set_next_experiment", "hypothesis_id": "h1", "accepted": True, "source": "planner_closer"}],
        },
        open_intents=[],
        baseline={"h1": before},
    )
    assert changed["dispatch"] is True
    assert changed["rules"] == ["plan_next_wave"]
    assert changed["planner_input_revision"] == 2
    assert changed["planner_output_revision"] == 5
    assert changed["candidates"][0]["purpose"] == "plan_next_wave"
    assert changed["candidates"][0]["source"] == "planner_closer"

    same_text = evaluate_planning_opportunity(
        phase_id="phase-2",
        worker_candidates=[],
        fact_delta=0,
        hint_delta=0,
        intent_changes={"previous_open": 0, "open_count": 0},
        settled_snapshot={"revision": 3, "hypotheses": {"h1": {
            "status": "OPEN", "next_discriminating_experiment": "retry the same patch", "attempts": {},
        }}},
        planner_result={
            "input_revision": 2,
            "output_revision": 3,
            "changes": [{"op": "classify_target", "hypothesis_id": "h1", "accepted": True}],
        },
        open_intents=[],
        baseline={"h1": before},
    )
    assert same_text["dispatch"] is False
    assert same_text["skip_reason"] == "no_substantive_change"


def test_unrelated_change_and_net_zero_next_do_not_start_reason():
    intent = make_intent()
    intent.review_note = "current direction [h1]"
    snapshot = {"revision": 2, "hypotheses": {
        "h1": {"status": "OPEN", "next_discriminating_experiment": "probe health", "attempts": {}},
        "h9": {"status": "REFUTED", "next_discriminating_experiment": "elsewhere", "attempts": {}},
        "h2": {"status": "OPEN", "next_discriminating_experiment": "register me", "attempts": {}},
    }}
    baseline = {
        "h1": {"status": "OPEN", "next": "probe health", "attempts": {}},
        "h9": {"status": "OPEN", "next": "elsewhere", "attempts": {}},
    }
    decision = evaluate_planning_opportunity(
        phase_id="phase-2",
        worker_candidates=[{"kind": "next", "hypothesis_id": "h1", "attempt_id": None},
                           {"kind": "status", "hypothesis_id": "h9", "attempt_id": None}],
        fact_delta=0,
        hint_delta=0,
        intent_changes={"previous_open": 1, "open_count": 1},
        settled_snapshot=snapshot,
        planner_result={"input_revision": 2, "output_revision": 2, "changes": []},
        open_intents=[intent],
        baseline=baseline,
    )
    assert decision["dispatch"] is False
    assert decision["skip_reason"] == "no_substantive_change"


def test_planner_next_change_is_in_the_same_decision_and_reason_reads_the_output():
    loop = _loop()
    intent = make_intent()
    intent.worker = None
    intent.review_note = "current direction [h1]"
    project = make_project(intents=[intent])
    _block_explore(loop)
    document = {
        "revision": 2,
        "hypotheses": {"h1": {"status": "OPEN", "next_discriminating_experiment": "probe health", "attempts": {}}},
        "obligations": {"c1": {"status": "open", "targets": [{"ref": "h1/next@1", "state": "pending"}]}},
    }
    loop.phase_baselines = {"proj_001": {"h1": {"status": "OPEN", "next": "probe health", "attempts": {}}}}

    def closer(source):
        updated = {
            "revision": 5,
            "hypotheses": {"h1": {"status": "OPEN", "next_discriminating_experiment": "probe debug", "attempts": {}}},
            "obligations": source["obligations"],
        }
        return updated, [{"kind": "next", "hypothesis_id": "h1", "attempt_id": None}]

    loop.planner_maintenance = closer
    dispatched = _arm(loop, project, lambda _project_id: document)
    assert loop._try_dispatch_project(_summary())
    decision = loop.planning_decisions["proj_001"]["phase-1"]
    assert decision["rules"] == ["next_changed"]
    assert decision["worker_input_revision"] == 2
    assert decision["planner_input_revision"] == 2
    assert decision["planner_output_revision"] == 5
    assert decision["reason_input_revision"] == 5
    assert any(row["source"] == "planner_closer" and row["rule"] == "next_changed" for row in decision["candidates"])
    assert dispatched == ["planning:phase-1"]
    gate = loop._phase_gate("proj_001")
    assert gate.reason_input_revision == 5
    assert gate.planner_input_revision == 2


def test_skipped_maintenance_still_records_the_input_revision():
    loop = _loop()
    intent = make_intent()
    intent.worker = None
    intent.review_note = "current direction [h1]"
    project = make_project(intents=[intent])
    _block_explore(loop)
    document = {"revision": 6, "hypotheses": {
        "h1": {"status": "OPEN", "next_discriminating_experiment": "probe health", "attempts": {}},
        "h9": {"status": "REFUTED", "next_discriminating_experiment": "elsewhere", "attempts": {}},
    }}
    loop.phase_baselines = {"proj_001": {
        "h1": {"status": "OPEN", "next": "probe health", "attempts": {}},
        "h9": {"status": "OPEN", "next": "elsewhere", "attempts": {}},
    }}
    loop._ledger_shadow_seen = {"proj_001": loop.phase_baselines["proj_001"]}
    dispatched = _arm(loop, project, lambda _project_id: document)
    assert loop._try_dispatch_project(_summary()) is False
    decision = loop.planning_decisions["proj_001"]["phase-1"]
    assert decision["dispatch"] is False
    assert decision["planner_input_revision"] == 6
    assert decision["worker_input_revision"] == 6
    assert dispatched == []
    mark = loop._phase_gate("proj_001").last_watermark
    assert mark["ledger_revision"] == 6
    assert mark["planner_input_revision"] == 6
    assert "Worker prompt revision 6." in __import__(
        "cairn.dispatcher.collaboration.phase", fromlist=["watermark_note"]
    ).watermark_note(mark)


def test_advice_uncertainty_does_not_create_its_own_reason():
    intent = make_intent()
    intent.review_advice = "revalidate"
    intent.review_note = "option-8 [h1]"
    uncertain = evaluate_planning_opportunity(
        phase_id="phase-3",
        worker_candidates=[],
        fact_delta=0,
        hint_delta=0,
        intent_changes={"previous_open": 1, "open_count": 1},
        settled_snapshot={"revision": 1, "hypotheses": {}},
        planner_result={"input_revision": 1, "output_revision": 1, "changes": []},
        open_intents=[intent],
        advice_events=[{"intent_id": intent.id, "status": "uncertain"}],
    )
    dropped = evaluate_planning_opportunity(
        phase_id="phase-3",
        worker_candidates=[],
        fact_delta=0,
        hint_delta=0,
        intent_changes={"previous_open": 1, "open_count": 1},
        settled_snapshot={"revision": 1, "hypotheses": {}},
        planner_result={"input_revision": 1, "output_revision": 1, "changes": []},
        open_intents=[intent],
        advice_events=[{"intent_id": intent.id, "status": "drop"}],
    )
    assert uncertain["dispatch"] is False
    assert dropped["dispatch"] is True
    assert dropped["rules"] == ["advice_premise_changed"]


def test_planning_metrics_count_disposition_beyond_supersede():
    before = [{"id": "i1", "description": "old", "review_advice": None, "review_note": None}]
    after = [
        {"id": "i1", "description": "old", "review_advice": "revalidate", "review_note": "check [h1]"},
        {"id": "i2", "description": "new task", "review_advice": None, "review_note": None},
    ]
    delta = disposition_delta(before, after)
    assert delta["changed"] is True
    assert delta["new_intents"] == ["i2"]
    assert delta["advice_ready"] == ["i1"]
    summary = summarize_planning([
        {"dispatch": True, "disposition_changed": True, "rules": ["premise_refuted"]},
        {"dispatch": True, "disposition_changed": False, "rules": ["evidence_may_invalidate"]},
        {"dispatch": False, "rules": []},
    ], phases=3)
    assert summary["reason_calls_per_worker_phase"] == 2 / 3
    assert summary["noop_reason_rate"] == 0.5
    assert summary["partial_noop"] == 1
    assert summary["planning_trigger_yield"] == 0.5


def test_call_375_next_change_holds_only_the_dependent_intent():
    """口令构造被拒、Next 改为先看消费字节时，旧工单要复核，不能直接再派。

    无关假设的 Next 变化不把另一张工单送进同一轮复核。
    """
    loop = _loop()
    i025 = make_intent("i025")
    i025.worker = None
    i025.description = (
        "Use option3-fgets-desync. Select option 5, send the password construction "
        "180019117 followed by a vertical tab, and read the flag."
    )
    other = make_intent("i099")
    other.worker = None
    other.description = "Map the unrelated menu option and record its prompt."
    project = make_project(intents=[i025, other])
    _block_explore(loop)
    before = {
        "revision": 4,
        "hypotheses": {
            "option3-fgets-desync": {
                "hypothesis_id": "option3-fgets-desync",
                "status": "OPEN",
                "scope_key": "option3-fgets-desync",
                "statement": "option 3 fscanf/fgets desync leaves a usable line",
                "next_discriminating_experiment": "send password construction 180019117 and a vertical tab",
                "attempts": {},
            },
            "unrelated-menu": {
                "hypothesis_id": "unrelated-menu",
                "status": "OPEN",
                "statement": "an unrelated menu option has its own prompt",
                "next_discriminating_experiment": "read the menu prompt",
                "attempts": {},
            },
        },
    }
    after = {
        "revision": 5,
        "hypotheses": {
            "option3-fgets-desync": {
                "hypothesis_id": "option3-fgets-desync",
                "status": "OPEN",
                "scope_key": "option3-fgets-desync",
                "statement": "option 3 fscanf/fgets desync leaves a usable line",
                "next_discriminating_experiment": "discover the input bytes actually consumed before another password",
                "attempts": {"a375": {
                    "attempt_id": "a375",
                    "method": "password construction 180019117 plus vertical tab",
                    "status": "FAILED",
                    "result": "You may not pass (word).",
                    "evidence": ["that password construction was rejected"],
                }},
            },
            "unrelated-menu": {
                "hypothesis_id": "unrelated-menu",
                "status": "OPEN",
                "statement": "an unrelated menu option has its own prompt",
                "next_discriminating_experiment": "count the unrelated menu lines",
                "attempts": {},
            },
        },
    }
    before["obligations"] = {"c375": {"status": "open", "targets": [{"ref": "option3-fgets-desync/next@1", "state": "pending"}]}}
    after["obligations"] = before["obligations"]
    loop.phase_baselines = {"proj_001": before}

    def closer(source):
        return after, [
            {"op": "set_next_experiment", "hypothesis_id": "option3-fgets-desync", "accepted": True},
            {"op": "set_next_experiment", "hypothesis_id": "unrelated-menu", "accepted": True},
            {"op": "register_attempt", "hypothesis_id": "option3-fgets-desync", "attempt_id": "a375", "accepted": True},
        ]

    loop.planner_maintenance = closer
    dispatched = _arm(loop, project, lambda _project_id: before)
    assert loop._try_dispatch_project(_summary())
    decision = loop.planning_decisions["proj_001"]["phase-1"]
    assert "next_changed" in decision["rules"]
    assert decision["review_intents"] == ["i025"]
    assert "i099" not in decision["review_intents"]
    assert i025.superseded_at is None
    assert dispatched == ["planning:phase-1"]
    assert loop._review_pending("proj_001", "i025")
    assert not loop._review_pending("proj_001", "i099")
    assert [intent.id for intent in loop._claimable_explore_intents(project)] == []

    loop._release_review_hold("proj_001", {"phase_id": "phase-1", "decisions": 0, "applied": [], "deferred": []})
    assert loop._review_pending("proj_001", "i025")
    loop._release_review_hold("proj_001", {
        "phase_id": "phase-1", "decisions": 1, "applied": ["i025"], "deferred": [],
    })
    assert not loop._review_pending("proj_001", "i025")


def test_reason_backoff_waits_instead_of_opening_an_empty_phase():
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
    assert dispatched == []
    for circuits in loop.failure_policy.circuits.values():
        for circuit in circuits.values():
            circuit.backoff_until = 0
    assert loop._try_dispatch_project(_summary()) is True
    assert list(loop.planning_decisions["proj_001"]) == ["phase-1"]
    assert dispatched == ["planning:phase-1"]
    assert loop._try_dispatch_project(_summary()) is False
    assert dispatched == ["planning:phase-1"]


def test_unarmed_obligation_is_kept_and_marked_unclassified():
    loop = _loop()
    gate = loop._phase_gate("proj_001")
    document = {
        "revision": 0,
        "obligations": {
            "c1": {
                "status": "open",
                "closure_id": "c1",
                "targets": [{"ref": "h3", "state": "pending"}],
            },
        },
    }
    gate.begin_drain()
    gate.freeze(lambda: 0)
    result = loop._run_planner_closer(gate, document)
    assert result["maintenance_skip"] == "v4lite_gate_off"
    assert result["output_revision"] == 0
    assert result["unresolved_obligations"]
    assert document["obligations"]["c1"]["status"] == "open"
    assert document["obligations"]["c1"]["targets"][0]["state"] == "pending"


def _events(path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _fail_reason(loop, outcome: str) -> None:
    future = next(iter(loop.futures))
    future.set_result(outcome)
    loop._reap_futures()


def test_ablation_returns_to_worker_without_closure_planner(tmp_path, monkeypatch):
    """旧 open 义务不触发分类。Fact 仍能走完 Worker 阶段 → Reason → Worker。"""
    log_path = tmp_path / "events.jsonl"
    monkeypatch.setenv("CAIRN_REVIEW_LOG", str(log_path))
    loop = _loop()
    project = make_project(intents=[])
    document, receipts = apply_update(new_document("t"), {"update_id": "u1", "ops": [
        _add("h1", next_text="old next"),
        _attempt("h1", "a1", status="FAILED", result="the first method failed"),
    ]}, now_ns=1, v4lite_gate="enforce")
    assert all(row["accepted"] for row in receipts)
    concluded, receipts = apply_update(document, {"update_id": "u-conclude", "ops": [
        _attempt("h1", "a2", status="SUCCESS", result="the banner changed"),
        {"op": "set_next_experiment", "hypothesis_id": "h1",
         "observed_replace_revision": document["hypotheses"]["h1"]["replace_revision"],
         "next_discriminating_experiment": "read the second banner"},
    ]}, now_ns=2, v4lite_gate="enforce", closure_obligations=False)
    assert all(row["accepted"] for row in receipts)
    assert concluded["revision"] == document["revision"] + 1
    assert list(concluded["obligations"]) == list(document["obligations"])
    assert _open(concluded)["targets"] == _open(document)["targets"]
    set_gate(concluded, "enforce")
    store = FileLedger(tmp_path / "ledger.json", task_id="t")
    store.replace_document(concluded)
    settings = LedgerSettings(
        task="t", path=store.path, v4lite_gate="enforce", closure_obligations=False,
    )
    loop.config = loop.config.model_copy(update={
        "runtime": loop.config.runtime.model_copy(update={"hypothesis_ledger": settings}),
    })
    loop._last_ledger_document = {"proj_001": store.load()}
    assert loop._phase_has_inputs("proj_001") is False
    loop.planner_store = store

    def model(_prompt: str):
        raise AssertionError("closure planner ran")

    loop.planner_model = model
    dispatched = _arm(loop, project, lambda _project_id: store.load())
    loop.worker_unhealthy_until = {}
    loop.worker_rejected_until = {}
    loop.reason_checkpoints["proj_001"] = ReasonCheckpoint(
        fact_count=2, hint_count=0, open_intent_count=0,
    )
    assert loop._try_dispatch_project(_summary()) is True
    kinds = [row["kind"] for row in _events(log_path)]
    assert "planner_maintenance_started" not in kinds
    skipped = next(row for row in _events(log_path) if row["kind"] == "planner_maintenance_skipped")
    assert skipped["reason"] == "closure_obligations_off"
    gate = loop._phase_gate("proj_001")
    assert gate.phase == "reason"
    assert dispatched == ["planning:phase-1"]
    assert store.load()["obligations"] == concluded["obligations"]
    future = next(iter(loop.futures))
    future.set_result("success")
    loop._reap_futures()
    assert gate.phase == "worker"
    assert gate.last_watermark["unresolved_obligations"] == []
    assert gate.last_watermark["ledger_revision"] == concluded["revision"]


def test_enforce_maintenance_dispatches_and_keeps_a_rejected_op_local(tmp_path, monkeypatch):
    log_path = tmp_path / "events.jsonl"
    monkeypatch.setenv("CAIRN_REVIEW_LOG", str(log_path))
    loop = _loop()
    project = make_project(intents=[])
    document, receipts = apply_update(new_document("t"), {"update_id": "u1", "ops": [
        _add("h1", next_text="old next"),
        _attempt("h1", "a1"),
    ]}, now_ns=1)
    assert all(row["accepted"] for row in receipts)
    set_gate(document, "enforce")
    store = FileLedger(tmp_path / "ledger.json", task_id="t")
    store.replace_document(document)
    obligation = _open(store.load())
    settings = LedgerSettings(task="t", path=store.path, v4lite_gate="enforce")
    loop.config = loop.config.model_copy(update={
        "runtime": loop.config.runtime.model_copy(update={"hypothesis_ledger": settings}),
    })
    loop.planner_store = store
    seen: list[str] = []

    def model(prompt: str):
        seen.append(prompt)
        payload = {
            "update_id": "u-maintain",
            "ops": [
                _classify(obligation["closure_id"], "h1", "unaffected"),
                _classify(obligation["closure_id"], "h1/next@1", "provisional_status", attempt_id="missing"),
            ],
        }
        return f"```ledger\n{json.dumps(payload)}\n```", "sess-maintain"

    loop.planner_model = model
    dispatched = _arm(loop, project, lambda _project_id: store.load())
    loop.worker_unhealthy_until = {}
    loop.worker_rejected_until = {}
    loop.reason_checkpoints["proj_001"] = ReasonCheckpoint(
        fact_count=2, hint_count=0, open_intent_count=0,
    )
    assert loop._try_dispatch_project(_summary()) is True
    assert seen and "## Closure" in seen[0] and "Pending:" in seen[0]
    updated = store.load()
    assert updated["revision"] == document["revision"] + 1
    targets = {row["ref"]: row for row in _open(updated)["targets"]}
    assert targets["h1"]["state"] == "resolved"
    assert targets["h1/next@1"]["state"] == "pending"
    assert updated["hypotheses"]["h1"]["next_discriminating_experiment"] == "old next"
    kinds = [row["kind"] for row in _events(log_path)]
    assert "planner_maintenance_started" in kinds
    assert "planner_maintenance_completed" in kinds
    completed = next(row for row in _events(log_path) if row["kind"] == "planner_maintenance_completed")
    assert completed["session_id"] == "sess-maintain"
    assert completed["accepted"] == 1
    assert completed["rejected"] == 1
    assert completed["input_revision"] == document["revision"]
    assert completed["output_revision"] == updated["revision"]
    assert completed["error"] is None
    gate = loop._phase_gate("proj_001")
    assert gate.phase == "reason"
    assert gate.reason_input_revision == updated["revision"]
    assert dispatched == ["planning:phase-1"]
    future = next(iter(loop.futures))
    future.set_result("success")
    loop._reap_futures()
    assert gate.phase == "worker"
    mark = gate.last_watermark
    assert mark["ledger_revision"] == updated["revision"]
    assert mark["planner_input_revision"] == document["revision"]
    assert mark["unresolved_obligations"][0]["pending"] == ["h1/next@1"]


def test_enforced_next_change_reviews_then_releases_the_dependent_intent(tmp_path, monkeypatch):
    """阶段冻结后，正式维护改掉相关 Next。复核完成前不放工单，完成后只放这一张。"""
    log_path = tmp_path / "events.jsonl"
    monkeypatch.setenv("CAIRN_REVIEW_LOG", str(log_path))
    loop = _loop()
    intent = make_intent("i025")
    intent.worker = None
    intent.description = "Use option3-fgets-desync and send the recorded password construction."
    project = make_project(intents=[intent])
    _block_explore(loop)
    document, receipts = apply_update(new_document("t"), {"update_id": "u1", "ops": [
        _add("option3-fgets-desync", statement="the desync still holds", next_text="send the recorded password construction"),
        _attempt("option3-fgets-desync", "a375", status="FAILED", result="that password construction was rejected"),
    ]}, now_ns=1)
    assert all(row["accepted"] for row in receipts)
    set_gate(document, "enforce")
    store = FileLedger(tmp_path / "ledger.json", task_id="t")
    store.replace_document(document)
    obligation = _open(store.load())
    revision = store.load()["hypotheses"]["option3-fgets-desync"]["replace_revision"]
    settings = LedgerSettings(task="t", path=store.path, v4lite_gate="enforce")
    loop.config = loop.config.model_copy(update={
        "runtime": loop.config.runtime.model_copy(update={"hypothesis_ledger": settings}),
    })
    loop.planner_store = store

    def model(_prompt: str):
        payload = {
            "update_id": "u-maintain",
            "ops": [
                _classify(obligation["closure_id"], "option3-fgets-desync", "unaffected"),
                {
                    "op": "set_next_experiment",
                    "hypothesis_id": "option3-fgets-desync",
                    "observed_replace_revision": revision,
                    "next_discriminating_experiment": "discover the input bytes actually consumed",
                },
                _classify(obligation["closure_id"], "option3-fgets-desync/next@1", "replace_next"),
            ],
        }
        return f"```ledger\n{json.dumps(payload)}\n```", "sess-next"

    loop.planner_model = model
    dispatched = _arm(loop, project, lambda _project_id: store.load())
    loop.worker_unhealthy_until = {}
    loop.worker_rejected_until = {}
    loop.reason_checkpoints["proj_001"] = ReasonCheckpoint(
        fact_count=len(project.facts), hint_count=len(project.hints), open_intent_count=1,
    )
    assert loop._try_dispatch_project(_summary()) is True
    decision = loop.planning_decisions["proj_001"]["phase-1"]
    assert "next_changed" in decision["rules"]
    assert decision["review_intents"] == ["i025"]
    assert dispatched == ["planning:phase-1"]
    assert loop._review_pending("proj_001", "i025")
    assert [item.id for item in loop._claimable_explore_intents(project)] == []
    updated = store.load()
    assert updated["hypotheses"]["option3-fgets-desync"]["next_discriminating_experiment"] == "discover the input bytes actually consumed"
    future = next(iter(loop.futures))
    future.set_result("success")
    loop.futures[future].review_report = {
        "phase_id": "phase-1", "decisions": 1, "applied": ["i025"], "deferred": [],
    }
    loop._reap_futures()
    assert not loop._review_pending("proj_001", "i025")
    loop._circuit_blocked = lambda _key: None
    assert [item.id for item in loop._claimable_explore_intents(project)] == ["i025"]
    kinds = [row["kind"] for row in _events(log_path)]
    assert "review_hold" in kinds
    assert "review_hold_released" in kinds


def test_contract_invalid_retries_the_same_phase_and_does_not_open_an_empty_one(tmp_path, monkeypatch):
    log_path = tmp_path / "events.jsonl"
    monkeypatch.setenv("CAIRN_REVIEW_LOG", str(log_path))
    loop = _loop()
    project = make_project(intents=[])
    dispatched = _arm(loop, project, lambda _project_id: {"revision": 0, "hypotheses": {}})
    loop.worker_unhealthy_until = {}
    loop.worker_rejected_until = {}
    loop.reason_checkpoints["proj_001"] = ReasonCheckpoint(
        fact_count=2, hint_count=0, open_intent_count=0,
    )
    assert loop._try_dispatch_project(_summary()) is True
    assert dispatched == ["planning:phase-1"]
    _fail_reason(loop, "failed:contract_invalid")
    gate = loop._phase_gate("proj_001")
    assert gate.phase == "reason"
    assert gate.phase_id == "phase-1"
    assert loop.planning_decisions["proj_001"]["phase-1"]["contract_pending"] is True
    assert loop._try_dispatch_project(_summary()) is False
    assert dispatched == ["planning:phase-1"]
    for circuits in loop.failure_policy.circuits.values():
        for circuit in circuits.values():
            circuit.backoff_until = 0
    assert loop._try_dispatch_project(_summary()) is True
    assert dispatched == ["planning:phase-1", "planning:phase-1"]
    _fail_reason(loop, "failed:contract_invalid")
    for circuits in loop.failure_policy.circuits.values():
        for circuit in circuits.values():
            circuit.backoff_until = 0
    assert loop._try_dispatch_project(_summary()) is True
    _fail_reason(loop, "failed:contract_invalid")
    assert loop._try_dispatch_project(_summary()) is False
    assert list(loop.planning_decisions["proj_001"]) == ["phase-1"]
    assert gate.phase == "reason"
    assert project.project.status == "active"
    kinds = [row["kind"] for row in _events(log_path)]
    assert kinds.count("planning_contract_invalid") == 3
    assert "planning_contract_exhausted" in kinds
    assert "phase-2" not in json.dumps(kinds)
