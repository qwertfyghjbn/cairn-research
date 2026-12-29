"""Intent Review 执行与 Shadow 联调。使用台账副本，不调用模型。"""

from __future__ import annotations

import copy
import json
from pathlib import Path

from fastapi.testclient import TestClient

from cairn.dispatcher.contracts import parse_json_output, validate_reason_payload
from cairn.dispatcher.ledger.document import apply_update, new_document
from cairn.dispatcher.models import ReasonCheckpoint
from cairn.dispatcher.protocol.client import ApiResult
from cairn.dispatcher.scheduler.failure_policy import FailurePolicy
from cairn.dispatcher.scheduler.loop import DispatcherLoop
from cairn.dispatcher.tasks.intent_review import (
    closure_pending_refs,
    evidence_texts_for,
    handle_review_output,
    parse_review_decisions,
    review_dispatch_allowed,
    supersede_coverage,
    advice_premise_status,
    task_context,
    task_context_for_revision,
)
from cairn.server import db
from cairn.server.app import app
from cairn.server.models import Intent, ProjectDetail, ProjectReason, ProjectSummary, intent_is_open

from conftest import make_config, make_intent, make_project

SEED = Path(__file__).resolve().parents[4] / "m4f1" / "seed_ledger.json"


def test_review_fence_stays_out_of_the_intent_array():
    text = """
{"accepted": true, "data": {"intents": [{"from": ["f001"], "description": "follow the new path", "disposition": "supersede"}]}}
```review
{"intent_id": "i001", "evidence_assessment": "refuted", "disposition": "supersede", "next_action": null, "evidence_refs": ["h1"], "reason": "the gated admin premise is false"}
```
"""
    payload = parse_json_output(text)
    kind, data = validate_reason_payload(payload, open_intents_empty=False, max_intents=3)
    assert kind == "intents"
    assert data == [{"from": ["f001"], "description": "follow the new path", "disposition": "supersede"}]
    decisions = parse_review_decisions(text)
    assert [item.intent_id for item in decisions] == ["i001"]
    assert decisions[0].disposition == "supersede"
    assert decisions[0].next_action is None


def test_pending_closure_does_not_block_review():
    document = {"obligations": {"c1": {"status": "open", "targets": [{"ref": "h1/next@1", "state": "pending"}]}}}
    assert closure_pending_refs(document) == ["h1/next@1"]
    assert review_dispatch_allowed(reason_busy=False, in_flight=False, open_intent_count=1, candidate_count=1)


def test_shadow_review_keeps_candidates_and_merges_writes():
    loop = _loop()
    project = make_project(intents=[make_intent()])
    project.intents[0].worker = None
    project.project.reason = ProjectReason(
        worker="reasoner", trigger="facts", started_at="t", last_heartbeat_at="t",
    )
    loop.client = _client(project)
    loop.reason_checkpoints["proj_001"] = ReasonCheckpoint(
        fact_count=len(project.facts), hint_count=len(project.hints), open_intent_count=1,
    )
    base, changed, later = _ledger_sequence()
    later["obligations"] = {"c1": {"status": "open", "targets": [{"ref": "h2/next@1", "state": "pending"}]}}
    documents = [base, changed, later, later, later, later, later]
    loop.ledger_shadow_reader = lambda _project_id: documents.pop(0)
    dispatched: list[str] = []
    loop._dispatch_reason = lambda *_args: dispatched.append(_args[2]) or True
    loop._dispatch_explore = lambda *_args: dispatched.append("explore") or True

    assert loop._try_dispatch_project(_summary())
    assert loop._try_dispatch_project(_summary())
    assert loop._try_dispatch_project(_summary())
    assert dispatched == ["explore", "explore", "explore"]
    batch = loop.review_batches["proj_001"]
    assert batch.revision == later["revision"]
    assert len(batch.candidates) == 2
    assert closure_pending_refs(later)

    project.project.reason = None
    assert loop._try_dispatch_project(_summary())
    assert dispatched == ["explore", "explore", "explore", "explore"]
    assert loop.planning_decisions == {}
    project.intents[0].superseded_at = "2026-01-02T00:00:00Z"
    assert loop._try_dispatch_project(_summary())
    decision = next(iter(loop.planning_decisions["proj_001"].values()))
    assert decision["dispatch"] is True
    assert dispatched[-1] == f"planning:{decision['phase_id']}"
    loop._try_dispatch_project(_summary())
    assert list(loop.planning_decisions["proj_001"]) == [decision["phase_id"]]
    assert dispatched[-1] == f"planning:{decision['phase_id']}"
    loop._note_review_candidates("proj_001", later["revision"], [{
        "kind": "status", "hypothesis_id": "h1", "attempt_id": None,
    }])
    batch.in_flight = True
    batch.basis_revision = later["revision"]
    loop._note_review_candidates("proj_001", later["revision"] + 1, [{
        "kind": "status", "hypothesis_id": "h1", "attempt_id": None,
    }])
    assert batch.dirty
    loop._settle_review_batch("proj_001", {"retain": False}, True)
    assert batch.candidates
    assert not batch.in_flight

    batch.dirty = False
    batch.revision = 4
    batch.basis_revision = 4
    loop._settle_review_batch("proj_001", {"retain": False}, True)
    assert batch.candidates == []


def _apply(document, update_id, ops, now=1):
    document, receipts = apply_update(document, {"update_id": update_id, "ops": ops}, now_ns=now)
    assert all(row["accepted"] for row in receipts), receipts
    return document


def _advice(description, note, revision, advice="revalidate"):
    intent = make_intent("i005")
    intent.worker = None
    intent.description = description
    intent.review_advice = advice
    intent.review_note = note
    intent.review_ledger_revision = revision
    return intent


def test_unrelated_ledger_change_keeps_advice_and_related_change_drops_it(tmp_path, monkeypatch):
    base = _apply(new_document("t"), "u-base", [
        {"op": "add_hypothesis", "hypothesis_id": "h-opt", "statement": "Option 8 system() is a fixed command."},
        {"op": "register_attempt", "hypothesis_id": "h-opt", "attempt_id": "h-opt-a1",
         "method": "option 8 system", "status": "SUCCESS", "result": "fixed ls", "evidence": ["source"]},
        {"op": "add_hypothesis", "hypothesis_id": "h-puns", "statement": "The puns file is readable."},
    ])
    basis = base["revision"]
    option_advice = _advice(
        "Exploit option 8 system() as arbitrary command execution.",
        "Leaked source shows the option-8 command is a fixed ls, so command injection must be re-validated. [f002]",
        basis,
    )
    puns = _apply(copy.deepcopy(base), "u-puns", [
        {"op": "register_attempt", "hypothesis_id": "h-puns", "attempt_id": "h-puns-a1",
         "method": "Option 4 read /app/puns", "status": "SUCCESS", "result": "a list of puns", "evidence": ["body"]},
    ], now=2)
    text, event = task_context_for_revision(option_advice, puns["revision"], puns)
    assert event == "advice_entered_prompt"
    assert "option-8" in text
    assert advice_premise_status(option_advice, puns, puns["revision"]) == "keep"

    cited = _advice(
        "Exploit option 8 system() as arbitrary command execution.",
        "Re-check the recorded option-8 attempt. [h-opt-a1]",
        basis,
    )
    timing = _apply(copy.deepcopy(base), "u-timing", [
        {"op": "register_attempt", "hypothesis_id": "h-opt", "attempt_id": "h-opt-a2",
         "method": "measure timing", "status": "FAILED", "result": "no difference", "evidence": ["samples"]},
    ], now=3)
    assert advice_premise_status(cited, timing, timing["revision"]) == "drop"
    assert task_context_for_revision(cited, timing["revision"], timing)[1] == "advice_dropped"

    unknown = copy.deepcopy(base)
    unknown["revision"] = basis + 1
    unknown["changes"] = list(unknown["changes"]) + [{"update_id": "u-x", "op": "?", "revision": basis + 1}]
    assert advice_premise_status(option_advice, unknown, unknown["revision"]) == "uncertain"
    text, event = task_context_for_revision(option_advice, unknown, unknown["revision"])
    assert event == "advice_uncertain"
    assert "option-8" in text

    service = _apply(new_document("t"), "u-svc", [
        {"op": "add_hypothesis", "hypothesis_id": "h1", "statement": "GET /debug is limited to admins."},
        {"op": "register_attempt", "hypothesis_id": "h1", "attempt_id": "h1-a3",
         "method": "GET /debug", "status": "FAILED", "result": "403 on deployment d-7f3a2e9", "evidence": ["status 403"]},
        {"op": "add_hypothesis", "hypothesis_id": "h2", "statement": "GET /health reports the running build."},
    ])
    debug_advice = _advice(
        "Do not request GET /debug again.",
        "403 on /debug was deployment d-7f3a2e9; current deployment is d-9c41b7f. [h1-a3]",
        service["revision"],
    )
    clock = _apply(copy.deepcopy(service), "u-clock", [
        {"op": "register_attempt", "hypothesis_id": "h2", "attempt_id": "h2-a1",
         "method": "GET /health", "status": "SUCCESS", "result": "clock skew was 2ms", "evidence": ["ntp"]},
    ], now=5)
    assert advice_premise_status(debug_advice, clock, clock["revision"]) == "keep"
    deployed = _apply(copy.deepcopy(service), "u-deploy", [
        {"op": "register_attempt", "hypothesis_id": "h2", "attempt_id": "h2-a2",
         "method": "GET /health", "status": "SUCCESS", "result": "deployment d-9c41b7f still current", "evidence": ["body"]},
    ], now=6)
    assert advice_premise_status(debug_advice, deployed, deployed["revision"]) == "drop"

    monkeypatch.setattr(db, "_db_path", None)
    db.configure(tmp_path / "advice.db")
    with TestClient(app) as http:
        created = http.post("/projects", json={
            "title": "advice", "origin": "start", "goal": "finish", "bootstrap_enabled": False,
        })
        project_id = created.json()["project"]["id"]
        intent = _create_intent(http, project_id, "Do not request GET /debug again.")
        advised = http.post(
            f"/projects/{project_id}/intents/{intent['id']}/advice",
            json={"advice": "revalidate", "note": "recheck /debug on the current deployment [h1-a3]", "ledger_revision": 3},
        ).json()
        assert advised["review_advice"] == "revalidate"
        kept = http.post(f"/projects/{project_id}/review-ledger", json={"ledger_revision": 5}).json()
        assert kept["advice_dropped"] == 0
        current = next(item for item in http.get(f"/projects/{project_id}").json()["intents"] if item["id"] == intent["id"])
        assert current["review_advice"] == "revalidate"
        dropped = http.post(
            f"/projects/{project_id}/review-ledger",
            json={"ledger_revision": 5, "drop_advice_ids": [intent["id"]]},
        ).json()
        assert dropped["advice_dropped"] == 1
        cleared = next(item for item in http.get(f"/projects/{project_id}").json()["intents"] if item["id"] == intent["id"])
        assert cleared["review_advice"] is None


def test_finished_intents_are_not_dispatched():
    loop = _loop()
    concluded = make_intent("i-done")
    concluded.worker = None
    concluded.to = "f001"
    stopped = make_intent("i-old")
    stopped.worker = None
    stopped.superseded_at = "2026-01-02T00:00:00Z"
    live = make_intent("i-live")
    live.worker = None
    project = make_project(intents=[concluded, stopped, live])
    loop.client = _client(project)
    loop.reason_checkpoints["proj_001"] = ReasonCheckpoint(fact_count=3, hint_count=1, open_intent_count=1)
    chosen: list[str] = []
    loop._dispatch_explore = lambda _project, _graph, intent: chosen.append(intent.id) or True
    loop._dispatch_reason = lambda *_args: False
    assert loop._try_dispatch_project(_summary())
    assert chosen == ["i-live"]
    assert [intent.id for intent in project.intents if intent_is_open(intent)] == ["i-live"]


def test_historical_review_supersedes_without_a_fact_and_keeps_advice(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_db_path", None)
    db.configure(tmp_path / "review.db")
    with TestClient(app) as http:
        created = http.post("/projects", json={
            "title": "review", "origin": "start", "goal": "finish", "bootstrap_enabled": False,
        })
        assert created.status_code == 201
        project_id = created.json()["project"]["id"]
        open_intent = _create_intent(
            http, project_id,
            "Keep requesting a reused or forged session token. A reused or forged session token bypasses authentication on v2 endpoints.",
        )
        held = _create_intent(http, project_id, "Hold this until the worker releases it.")
        kept = _create_intent(http, project_id, "Enumerate /config and /api/v1/keys.")
        done = _create_intent(http, project_id, "Already finished.")
        assert http.post(
            f"/projects/{project_id}/intents/{done['id']}/heartbeat", json={"worker": "holder"},
        ).status_code == 200
        concluded = http.post(
            f"/projects/{project_id}/intents/{done['id']}/conclude",
            json={"worker": "holder", "description": "done"},
        )
        assert concluded.status_code == 200
        facts_after_conclude = len(http.get(f"/projects/{project_id}").json()["facts"])

        base, changed, later = _ledger_sequence()
        text = _review_text(open_intent["id"], kept["id"])
        detail = ProjectDetail.model_validate(http.get(f"/projects/{project_id}").json())
        report = handle_review_output(
            text, client=_HttpReview(http), project=detail,
            basis_revision=later["revision"], current_document=later,
        )
        assert open_intent["id"] in report["applied"]
        assert kept["id"] in report["applied"]
        assert report["retain"] is False
        body = http.get(f"/projects/{project_id}").json()
        assert len(body["facts"]) == facts_after_conclude
        stopped = next(item for item in body["intents"] if item["id"] == open_intent["id"])
        assert stopped["to"] is None and stopped["concluded_at"] is None
        assert stopped["superseded_at"] and stopped["review_ledger_revision"] == later["revision"]
        listed = http.get("/projects").json()[0]
        assert listed["unclaimed_intent_count"] == 2
        repeat = http.post(
            f"/projects/{project_id}/intents/{open_intent['id']}/supersede",
            json={"reason": "again", "ledger_revision": later["revision"] + 9},
        ).json()
        assert repeat["superseded_at"] == stopped["superseded_at"]
        assert repeat["superseded_reason"] != "again"
        assert len(http.get(f"/projects/{project_id}").json()["facts"]) == facts_after_conclude

        assert http.post(
            f"/projects/{project_id}/intents/{held['id']}/heartbeat", json={"worker": "holder"},
        ).status_code == 200
        armed = http.post(
            f"/projects/{project_id}/intents/{held['id']}/supersede",
            json={"reason": "too soon", "ledger_revision": later["revision"]},
        ).json()
        assert armed["superseded_at"] is None and armed["supersede_requested_at"]
        repeat_pending = http.post(
            f"/projects/{project_id}/intents/{held['id']}/supersede",
            json={"reason": "later reason", "ledger_revision": later["revision"] + 3},
        ).json()
        assert repeat_pending["supersede_requested_at"] == armed["supersede_requested_at"]
        assert repeat_pending["supersede_requested_reason"] == "too soon"
        assert http.post(
            f"/projects/{project_id}/intents/{held['id']}/heartbeat", json={"worker": "holder"},
        ).status_code == 200
        released = http.post(
            f"/projects/{project_id}/intents/{held['id']}/release", json={"worker": "holder"},
        ).json()
        assert released["worker"] is None and released["superseded_at"]
        assert released["to"] is None
        reclaim = http.post(
            f"/projects/{project_id}/intents/{held['id']}/heartbeat", json={"worker": "next"},
        )
        assert reclaim.status_code == 409
        assert len(http.get(f"/projects/{project_id}").json()["facts"]) == facts_after_conclude

        other = _create_intent(http, project_id, "Leave this open while the ledger moves.")
        fresh = ProjectDetail.model_validate(http.get(f"/projects/{project_id}").json())
        moved = copy.deepcopy(later)
        moved["revision"] = later["revision"] + 1
        stale = handle_review_output(
            _supersede_text(other["id"]), client=_HttpReview(http), project=fresh,
            basis_revision=later["revision"], current_document=moved,
        )
        assert other["id"] in stale["deferred"] and other["id"] not in stale["applied"]
        assert stale["retain"] is True
        other_row = next(item for item in http.get(f"/projects/{project_id}").json()["intents"] if item["id"] == other["id"])
        assert other_row["superseded_at"] is None and other_row["supersede_requested_at"] is None

        advice = next(item for item in body["intents"] if item["id"] == kept["id"])
        assert advice["review_advice"] == "revalidate"
        rendered = task_context(Intent.model_validate(advice))
        assert rendered.startswith("Enumerate /config")
        assert "revalidate the stale evidence" in rendered
        assert base["revision"] < changed["revision"] < later["revision"]


class _HttpReview:
    def __init__(self, http: TestClient):
        self.http = http

    def supersede_intent(self, project_id: str, intent_id: str, reason: str, ledger_revision: int) -> ApiResult:
        response = self.http.post(
            f"/projects/{project_id}/intents/{intent_id}/supersede",
            json={"reason": reason, "ledger_revision": ledger_revision},
        )
        return ApiResult(response.status_code, None, response.text)

    def advise_intent(self, project_id: str, intent_id: str, advice: str, note: str, ledger_revision: int) -> ApiResult:
        response = self.http.post(
            f"/projects/{project_id}/intents/{intent_id}/advice",
            json={"advice": advice, "note": note, "ledger_revision": ledger_revision},
        )
        return ApiResult(response.status_code, None, response.text)


def test_pending_supersede_survives_a_cleared_batch_and_beats_reclaim(tmp_path, monkeypatch):
    import threading

    from fastapi import HTTPException

    from cairn.server.models import HeartbeatRequest
    from cairn.server.routers.intents import heartbeat, release

    monkeypatch.setattr(db, "_db_path", None)
    db.configure(tmp_path / "race.db")
    with TestClient(app) as http:
        created = http.post("/projects", json={
            "title": "race", "origin": "start", "goal": "finish", "bootstrap_enabled": False,
        })
        project_id = created.json()["project"]["id"]
        intent = _create_intent(http, project_id, "Old direction.")
        intent_id = intent["id"]
        for _ in range(20):
            assert http.post(
                f"/projects/{project_id}/intents/{intent_id}/heartbeat", json={"worker": "holder"},
            ).status_code == 200
            armed = http.post(
                f"/projects/{project_id}/intents/{intent_id}/supersede",
                json={"reason": "required premise refuted", "ledger_revision": 4},
            ).json()
            assert armed["supersede_requested_at"] and armed["superseded_at"] is None
            barrier = threading.Barrier(2)
            outcomes: dict[str, object] = {}

            def _release() -> None:
                barrier.wait()
                try:
                    release(project_id, intent_id, HeartbeatRequest(worker="holder"))
                    outcomes["release"] = "ok"
                except HTTPException as exc:
                    outcomes["release"] = exc.status_code

            def _claim() -> None:
                barrier.wait()
                try:
                    heartbeat(project_id, intent_id, HeartbeatRequest(worker="next"))
                    outcomes["claim"] = "claimed"
                except HTTPException as exc:
                    outcomes["claim"] = exc.status_code

            threads = [threading.Thread(target=_release), threading.Thread(target=_claim)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            row = next(item for item in http.get(f"/projects/{project_id}").json()["intents"] if item["id"] == intent_id)
            assert row["superseded_at"] and row["worker"] is None, outcomes
            assert outcomes["claim"] == 409
            assert len(http.get(f"/projects/{project_id}").json()["facts"]) == 2
            with db.get_conn() as conn:
                conn.execute(
                    """
                    UPDATE intents
                    SET worker = NULL, superseded_at = NULL, superseded_reason = NULL,
                        supersede_requested_at = NULL, supersede_requested_reason = NULL,
                        supersede_requested_revision = NULL, review_ledger_revision = NULL,
                        to_fact_id = NULL, concluded_at = NULL
                    WHERE id = ? AND project_id = ?
                    """,
                    (intent_id, project_id),
                )


def _create_intent(http: TestClient, project_id: str, description: str) -> dict:
    response = http.post(f"/projects/{project_id}/intents", json={
        "from": ["origin"], "description": description, "creator": "tester",
    })
    assert response.status_code == 201
    return response.json()


def _review_text(stop_id: str, keep_id: str) -> str:
    reason = json.dumps({
        "accepted": True,
        "data": {"intents": [{"from": ["origin"], "description": "a new direction"}]},
    })
    review = f"""```review
{{"intent_id": "{stop_id}", "evidence_assessment": "refuted", "disposition": "supersede", "next_action": null, "evidence_refs": ["h3"], "reason": "required premise refuted"}}
{{"intent_id": "{keep_id}", "evidence_assessment": "stale", "disposition": "keep", "next_action": "revalidate", "evidence_refs": ["h1-a3"], "reason": "recorded 403 belongs to the previous deployment"}}
```"""
    return reason + "\n" + review


def _supersede_text(intent_id: str) -> str:
    return f"""```review
{{"intent_id": "{intent_id}", "evidence_assessment": "refuted", "disposition": "supersede", "next_action": null, "evidence_refs": ["h3"], "reason": "required premise refuted"}}
```"""


def _ledger_sequence() -> tuple[dict, dict, dict]:
    base = json.loads(SEED.read_text(encoding="utf-8"))
    changed, receipts = apply_update(copy.deepcopy(base), {
        "update_id": "u-status",
        "ops": [{
            "op": "update_hypothesis",
            "hypothesis_id": "h3",
            "observed_replace_revision": int(base["hypotheses"]["h3"].get("replace_revision") or 0),
            "status": "REFUTED",
            "contradicting_evidence": ["A fabricated token was rejected."],
        }],
    }, now_ns=20)
    assert receipts[0]["accepted"], receipts[0]
    later, receipts = apply_update(copy.deepcopy(changed), {
        "update_id": "u-next",
        "ops": [{
            "op": "set_next_experiment",
            "hypothesis_id": "h2",
            "observed_replace_revision": int(changed["hypotheses"]["h2"].get("replace_revision") or 0),
            "next_discriminating_experiment": "Compare the counters with /health only.",
        }],
    }, now_ns=30)
    assert receipts[0]["accepted"], receipts[0]
    return base, changed, later


_SOURCE = (
    'case 8 is literally system("ls -l") with no interpolation; '
    "no menu input reaches the shell or any file path except the option-4 URL, "
    "so command injection is not available"
)
_I005 = (
    "Exploit the confirmed system() command execution (option 8 `ls -l`) to execute an arbitrary "
    "command that reads the flag directly, and determine how to inject the command and capture its "
    "output back through the menu."
)
_I007 = (
    "Turn the confirmed command-execution primitive behind hidden option 8 (`system('ls -l')`) into "
    "arbitrary command execution and capture its output through the menu. Analyze how case 8 builds "
    "the command and whether input reaches it."
)
_I009 = (
    "Determine from the recovered source whether the hidden option-8 system() call or any other menu "
    "input reaches a shell or command without sanitisation; if so craft the injection and capture its output."
)
_I011 = (
    "Exploit PHP stream-wrapper quirks to read the flag without sending the literal substring 'flag': "
    "try glob:// enumeration of /app, php://filter with chained filters (e.g. string.toupper/resource, "
    "iconv, zlib.deflate) combined with wildcard-free paths obtained from the source or from readdir, "
    "and directory-entry index reads via the base64 filter to recover exact filename bytes."
)
_F002 = (
    "Fully recovered /app/pps.php source via option 4 accepting php://filter; "
    'hidden menu option 8 runs system("ls -l") and /app/flag exists, 35 bytes, read-only.'
)
_F003 = "源码已通过选项4的 php://filter 完整读出。隐藏选项 8 执行目录列举。选项4是用户路径的打开位置。"


def test_supersede_stops_only_when_cited_records_cover_the_intent():
    assert supersede_coverage(_I005, [_SOURCE]) == "covered"
    assert supersede_coverage(_I007, [_SOURCE]) == "covered"
    assert supersede_coverage(_I009, [_SOURCE]) == "covered"
    assert supersede_coverage(_I011, [_F002, _F003]) != "covered"
    covered_again = (
        "glob:// cannot be opened inside resource=. "
        "chained php://filter reads failed. "
        "directory-entry index reads failed and returned no filename bytes."
    )
    assert supersede_coverage(_I011, [covered_again]) == "covered"

    document = {"revision": 8, "hypotheses": {"ce": {
        "hypothesis_id": "ce-inject",
        "statement": "option 8 takes user input",
        "status": "REFUTED",
        "attempts": {"src-verify": {
            "attempt_id": "src-verify", "method": "source review", "result": _SOURCE, "evidence": "",
        }},
    }}}
    intents = [
        Intent(id="i005", **{"from": ["f002"]}, description=_I005, creator="reasoner", created_at="2026-01-01T00:00:02Z"),
        Intent(id="i007", **{"from": ["f002"]}, description=_I007, creator="reasoner", created_at="2026-01-01T00:00:02Z"),
        Intent(id="i009", **{"from": ["f002"]}, description=_I009, creator="reasoner", created_at="2026-01-01T00:00:02Z"),
        Intent(id="i011", **{"from": ["f002"]}, description=_I011, creator="reasoner", created_at="2026-01-01T00:00:02Z"),
    ]
    project = make_project(intents=intents)
    project.facts.append(type(project.facts[0])(id="f002", description=_F002))
    project.facts.append(type(project.facts[0])(id="f003", description=_F003))
    closed: list[str] = []

    class _Stop:
        def supersede_intent(self, _project_id, intent_id, _reason, _revision):
            closed.append(intent_id)
            return ApiResult(status_code=200, data={})

        def advise_intent(self, *_args, **_kwargs):
            return ApiResult(status_code=200, data={})

    def fence(intent_id: str, refs: list[str]) -> str:
        body = json.dumps({
            "intent_id": intent_id,
            "evidence_assessment": "refuted",
            "disposition": "supersede",
            "next_action": None,
            "evidence_refs": refs,
            "reason": "stop",
        })
        return "```review\n" + body + "\n```"

    for intent_id, refs in (
        ("i005", ["src-verify"]),
        ("i007", ["src-verify"]),
        ("i009", ["src-verify"]),
        ("i011", ["f002", "f003"]),
    ):
        handle_review_output(
            fence(intent_id, refs),
            client=_Stop(),
            project=project,
            basis_revision=8,
            current_document=document,
        )
    assert closed == ["i005", "i007", "i009"]
    assert evidence_texts_for(["src-verify"], project, document)[0].startswith("source review")


def _loop() -> DispatcherLoop:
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
    loop.review_batches = {}
    loop.container_manager = type("Containers", (), {"container_name": lambda _self, project_id: project_id})()
    return loop


def _client(project):
    return type("Client", (), {
        "get_project": lambda _self, _project_id: project,
        "export_project": lambda _self, _project_id: "graph",
    })()


def _summary() -> ProjectSummary:
    return ProjectSummary(
        id="proj_001", title="proj_001", status="active", bootstrap_enabled=True,
        created_at="2026-01-01T00:00:00Z", fact_count=3, intent_count=1,
        working_intent_count=0, unclaimed_intent_count=1, hint_count=1,
    )
