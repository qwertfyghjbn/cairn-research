from cairn.dispatcher.models import ReasonCheckpoint
from cairn.dispatcher.scheduler.ledger_shadow import observe_ledger
from cairn.dispatcher.scheduler.loop import DispatcherLoop

from conftest import make_config, make_intent, make_project


def _hypothesis(status="OPEN", nxt="look here", attempts=None, updated_ns=10):
    return {
        "status": status,
        "next_discriminating_experiment": nxt,
        "updated_ns": updated_ns,
        "attempts": attempts or {},
        "supporting_evidence": [],
        "contradicting_evidence": [],
    }


def _document(*rows):
    return {"hypotheses": {hypothesis_id: row for hypothesis_id, row in rows}}


def test_first_sight_does_not_emit_historical_terminal_attempts():
    document = _document(
        ("h-live", _hypothesis(attempts={
            "a1": {"status": "FAILED", "updated_ns": 4},
            "a2": {"status": "RUNNING", "updated_ns": 5},
        })),
        ("h-old", _hypothesis(status="REFUTED", nxt="old", updated_ns=3)),
    )
    seen = observe_ledger(None, document, open_intents=["i001"], observed_ns=100)
    assert seen["candidate_count"] == 0
    again = observe_ledger(seen["baseline"], document, open_intents=["i001"], observed_ns=200)
    assert again["candidate_count"] == 0


def test_shadow_keeps_status_next_and_terminal_attempt_and_drops_noise():
    before = _document(
        ("h-live", _hypothesis(nxt="port 8000", attempts={
            "a-run": {"status": "RUNNING", "updated_ns": 10},
        })),
        ("h-other", _hypothesis(nxt="leave this")),
    )
    noise = _document(
        ("h-live", _hypothesis(
            nxt="port 8000",
            attempts={"a-run": {"status": "RUNNING", "updated_ns": 11}},
            updated_ns=11,
        )),
        ("h-other", _hypothesis(nxt="leave this", updated_ns=11)),
        ("h-new", _hypothesis(nxt="brand new open hypothesis", updated_ns=12)),
    )
    noise["hypotheses"]["h-live"]["supporting_evidence"] = ["one more note"]
    baseline = observe_ledger(None, before, open_intents=["i001"], observed_ns=50)["baseline"]
    noisy = observe_ledger(baseline, noise, open_intents=["i001"], observed_ns=80)
    assert noisy["candidate_count"] == 0

    signal = _document(
        ("h-live", _hypothesis(
            status="REFUTED",
            nxt="compare port 80",
            attempts={
                "a-run": {"status": "FAILED", "updated_ns": 90},
                "a-new": {"status": "SUCCESS", "updated_ns": 91},
            },
            updated_ns=92,
        )),
        ("h-other", _hypothesis(nxt="leave this", updated_ns=10)),
    )
    found = observe_ledger(noisy["baseline"], signal, open_intents=["i001", "i002"], observed_ns=100)
    kinds = {(row["kind"], row["hypothesis_id"], row["attempt_id"]) for row in found["candidates"]}
    assert kinds == {
        ("status", "h-live", None),
        ("next", "h-live", None),
        ("attempt", "h-live", "a-run"),
        ("attempt", "h-live", "a-new"),
    }
    status = next(row for row in found["candidates"] if row["kind"] == "status")
    assert status["before"] == "OPEN" and status["after"] == "REFUTED"
    assert status["delay_ns"] == 8
    assert status["open_intents"] == ["i001", "i002"]
    assert found["candidate_count"] == 4


def test_scheduler_records_shadow_without_dispatching_reason():
    from cairn.dispatcher.scheduler.failure_policy import FailurePolicy

    loop = DispatcherLoop.__new__(DispatcherLoop)
    loop.reason_checkpoints = {}
    loop.runtime_project_ids = set()
    loop.failure_policy = FailurePolicy()
    loop._log_state = {}
    loop.futures = {}
    loop.hard_budget_exhausted_projects = set()
    loop._cleanup_pending = set()
    loop.config = make_config()
    loop.ledger_shadow_records = []
    loop._ledger_shadow_seen = {}
    project = make_project(intents=[make_intent()])
    project.intents[0].worker = None
    loop.reason_checkpoints["proj_001"] = ReasonCheckpoint(
        fact_count=len(project.facts),
        hint_count=len(project.hints),
        open_intent_count=1,
    )
    documents = [
        _document(("h-live", _hypothesis())),
        _document(("h-live", _hypothesis(status="REFUTED", updated_ns=40))),
    ]
    loop.ledger_shadow_reader = lambda _project_id: documents.pop(0)
    loop.container_manager = type("Containers", (), {"container_name": lambda _self, project_id: project_id})()
    loop.client = type(
        "Client",
        (),
        {
            "get_project": lambda _self, _project_id: project,
            "export_project": lambda _self, _project_id: "graph",
        },
    )()
    dispatched: list[tuple[str, str]] = []
    loop._dispatch_reason = lambda _project, _graph, trigger: dispatched.append(("reason", trigger)) or True
    loop._dispatch_explore = lambda *_args: dispatched.append(("explore", "")) or True

    assert loop._try_dispatch_project(_summary())
    assert loop._try_dispatch_project(_summary())
    assert dispatched == [("explore", ""), ("explore", "")]
    assert loop._reason_trigger(project) is None
    assert len(loop.ledger_shadow_records) == 1
    assert loop.ledger_shadow_records[0]["candidate_count"] == 1
    assert loop.ledger_shadow_records[0]["candidates"][0]["kind"] == "status"
    assert loop.ledger_shadow_records[0]["open_intents"] == ["i001"]


def _summary():
    from cairn.server.models import ProjectSummary
    return ProjectSummary(
        id="proj_001",
        title="proj_001",
        status="active",
        bootstrap_enabled=True,
        created_at="2026-01-01T00:00:00Z",
        fact_count=2,
        intent_count=1,
        working_intent_count=0,
        unclaimed_intent_count=1,
        hint_count=1,
    )
