"""Ledger V4-Lite：跨行闭环义务。零 API、零 Docker。

这些测试检查运行时是否把已登记的假设/Next 留在 pending，以及空回复能否收尾。
它们不调用模型。依赖边已删除（P0-3：全历史 0 条真实边），相关用例随之移除。
"""

from __future__ import annotations

from pathlib import Path

import json

from cairn.dispatcher.ledger.document import LABEL, apply_update, new_document, validate_document
from cairn.dispatcher.ledger.prompt import render_ledger_section, render_planner_section
from cairn.dispatcher.ledger.runtime import PROMPT_GROUP, LedgerMisconfigured, LedgerSettings, ledger_replacement
from cairn.dispatcher.ledger.store import FileLedger
from cairn.dispatcher.ledger.updates import iter_ledger_payloads
from cairn.dispatcher.ledger.v4lite import (
    closure_outcomes,
    finish_closure,
    metrics_summary,
    note_prompt,
    planner_view,
    prepare_turn_document,
    record_invocation,
    recovery_targets,
    set_gate,
)
from cairn.dispatcher.ledger.watch import LedgerWatch


def _apply(doc: dict, update_id: str, ops: list[dict], now: int = 1, *,
           gate: str | None = None, obligations: bool = True) -> tuple[dict, list[dict]]:
    return apply_update(
        doc, {"update_id": update_id, "ops": ops}, now_ns=now, v4lite_gate=gate,
        closure_obligations=obligations,
    )


def _add(hypothesis_id: str, statement: str = "claim", *, next_text: str | None = None,
         scope_key: str | None = None) -> dict:
    op = {"op": "add_hypothesis", "hypothesis_id": hypothesis_id, "statement": statement}
    if next_text is not None:
        op["next_discriminating_experiment"] = next_text
    if scope_key is not None:
        op["scope_key"] = scope_key
    return op


def _attempt(hypothesis_id: str, attempt_id: str, *, status: str = "SUCCESS",
             result: str = "observed") -> dict:
    return {
        "op": "register_attempt",
        "hypothesis_id": hypothesis_id,
        "attempt_id": attempt_id,
        "method": "read",
        "status": status,
        "result": result,
        "evidence": [f"{attempt_id} log"],
    }


def _open(doc: dict) -> dict:
    rows = [row for row in doc["obligations"].values() if row["status"] == "open"]
    assert len(rows) == 1
    return rows[0]


def _classify(closure_id: str, ref: str, classification: str, **extra) -> dict:
    op = {
        "op": "classify_target",
        "closure_id": closure_id,
        "ref": ref,
        "classification": classification,
    }
    op.update(extra)
    return op


def test_noop_rejected_when_obligation_pending():
    doc = new_document("t")
    doc, receipts = _apply(doc, "u1", [_add("h1", next_text="check"), _attempt("h1", "a1", status="FAILED")],
                           gate="enforce")
    assert all(row["accepted"] for row in receipts)
    closure_id = _open(doc)["closure_id"]
    result = finish_closure(doc, closure_id, "no ledger update")
    assert result["complete"] is False
    assert result["blocking"] is True
    assert result["pending"]


def test_off_gate_accepts_v3_writes_without_new_obligations():
    doc = new_document("t")
    doc, receipts = _apply(doc, "u1", [
        _add("h1", next_text="read the source"),
        _attempt("h1", "a1", status="SUCCESS"),
    ], gate="off")
    assert all(row["accepted"] for row in receipts)
    assert "v4lite" not in doc
    assert "obligations" not in doc
    doc, receipts = _apply(doc, "u2", [
        {"op": "update_hypothesis", "hypothesis_id": "h1", "status": "REFUTED",
         "contradicting_evidence": ["the method failed on the live service"],
         "observed_replace_revision": doc["hypotheses"]["h1"]["replace_revision"]},
        {"op": "set_next_experiment", "hypothesis_id": "h2",
         "next_discriminating_experiment": "compare the response length",
         "observed_replace_revision": 0},
    ], now=2, gate="off")
    assert "obligations" not in doc
    doc, receipts = _apply(doc, "u3", [
        _classify("c1", "h1", "unaffected"),
    ], now=3, gate="off")
    assert [row["accepted"] for row in receipts] == [False]
    assert [row["reason"] for row in receipts] == ["v4lite_gate_off"]
    assert "obligations" not in doc


def test_enforce_gate_still_opens_obligations_for_the_same_writes():
    doc = new_document("t")
    doc, receipts = _apply(doc, "u1", [
        _add("h1", next_text="read the source"),
        _attempt("h1", "a1", status="FAILED", result="method failed"),
    ], now=1, gate="enforce")
    assert all(row["accepted"] for row in receipts)
    assert doc["v4lite"]["gate"] == "enforce"
    obligation = _open(doc)
    assert obligation["trigger_kind"] == "attempt"
    assert any(row["state"] == "pending" for row in obligation["targets"])


def test_off_gate_leaves_existing_obligations_untouched():
    doc = new_document("t")
    doc, _ = _apply(doc, "u1", [_add("h1"), _attempt("h1", "a1")], gate="enforce")
    before = doc["obligations"]["c1"]["targets"]
    doc, receipts = _apply(doc, "u2", [_add("h2"), _attempt("h2", "a2")], now=2, gate="off")
    assert all(row["accepted"] for row in receipts)
    assert doc["obligations"]["c1"]["targets"] == before


def test_shadow_does_not_block_existing_writes():
    doc = new_document("t")
    doc, _ = _apply(doc, "u1", [_add("h1", next_text="check")], gate="shadow")
    doc, receipts = _apply(doc, "u2", [
        {"op": "set_next_experiment", "hypothesis_id": "h1",
         "next_discriminating_experiment": "next plan",
         "observed_replace_revision": doc["hypotheses"]["h1"]["replace_revision"]},
    ], now=2, gate="shadow")
    assert [row["accepted"] for row in receipts] == [True]


def test_classification_matrix_rejects_illegal_pairs():
    doc = new_document("t")
    doc, _ = _apply(doc, "u1", [_add("h1", next_text="check"), _attempt("h1", "a1", status="FAILED")],
                    gate="enforce")
    closure_id = _open(doc)["closure_id"]
    doc, receipts = _apply(doc, "u2", [
        _classify(closure_id, "h1", "replace_next"),
    ], now=2)
    assert receipts[0]["accepted"] is False
    assert receipts[0]["reason"] == "classification_target_mismatch"


def test_rejected_provisional_classify_leaves_an_independent_next_write():
    doc = new_document("t")
    doc, _ = _apply(doc, "u1", [_add("h1", next_text="check"), _attempt("h1", "a1", status="FAILED")],
                    gate="enforce")
    closure_id = _open(doc)["closure_id"]
    doc, receipts = _apply(doc, "u2", [
        _classify(closure_id, "h1", "provisional_status"),
        {"op": "set_next_experiment", "hypothesis_id": "h1",
         "next_discriminating_experiment": "new plan",
         "observed_replace_revision": doc["hypotheses"]["h1"]["replace_revision"]},
    ], now=2)
    assert receipts[0]["accepted"] is False
    assert receipts[1]["accepted"] is True
    assert doc["hypotheses"]["h1"]["next_discriminating_experiment"] == "new plan"


def test_fence_raw_newline_inside_string_parses():
    payload = (
        '{"update_id": "u1", "ops": [{"op": "add_hypothesis", "hypothesis_id": "h1", '
        '"statement": "line one\nline two"}]}'
    )
    text = "```ledger\n" + payload + "\n```"
    items = list(iter_ledger_payloads(text))
    assert items and items[0][1]["update_id"] == "u1"


def test_bare_hypothesis_ref_is_rejected_with_the_submitted_text():
    doc = new_document("t")
    doc, receipts = apply_update(doc, {"update_id": "u1", "ops": [
        {"op": "classify_target", "closure_id": "c1", "ref": "h1/next@1",
         "classification": "replace_next"},
    ]}, now_ns=1, session_id="s1")
    assert receipts[0]["accepted"] is False


def test_bare_slug_cites_a_row_created_in_this_session():
    doc = new_document("t")
    doc, receipts = apply_update(doc, {"update_id": "u-add", "ops": [
        _add("h1", next_text="step"), _add("h2", next_text="other"),
    ]}, now_ns=1, session_id="s1")
    assert all(row["accepted"] for row in receipts)
    doc, receipts = apply_update(doc, {"update_id": "u-att", "ops": [
        _attempt("h1", "a-bare"),
    ]}, now_ns=2, session_id="s1")
    assert receipts[0]["accepted"] is True
    stored = next(iter(doc["hypotheses"]["s1:h1"]["attempts"].values()))
    assert stored["attempt_id"] == "s1:a-bare"


def test_v3_document_migrates_without_experiment_id():
    archived = {
        "schema": LABEL,
        "task_id": "t",
        "created_ns": None,
        "updated_ns": None,
        "revision": 1,
        "hypotheses": {
            "h1": {
                "hypothesis_id": "h1",
                "statement": "claim",
                "status": "OPEN",
                "next_discriminating_experiment": "old next",
                "attempts": {},
                "supporting_evidence": [],
                "contradicting_evidence": [],
            }
        },
        "changes": [],
        "parser_receipts": [],
        "sessions": [],
        "processed_update_ids": [],
    }
    doc, receipts = _apply(archived, "u1", [_add("h2", next_text="x")], gate="shadow")
    assert all(row["accepted"] for row in receipts)
    assert doc["hypotheses"]["h1"]["next_revision"] == 1
    assert "dependencies" not in doc


def _seeded_store(tmp_path: Path) -> tuple[FileLedger, str]:
    store = FileLedger(Path(tmp_path) / "ledger.json", task_id="t")
    store.submit({"update_id": "u-seed", "ops": [_add("h1", next_text="step"), _add("h2")]})
    store.submit({"update_id": "u-att", "ops": [_attempt("h1", "a17")]})
    closure_id = _open(store.load())["closure_id"]
    return store, closure_id


def test_prompt_view_keeps_unrelated_attempt_out_of_detail(tmp_path: Path):
    store, _ = _seeded_store(tmp_path)
    doc = store.load()
    view = planner_view(doc)
    assert len(view["index"]) == 2
    doc, _ = _apply(doc, "u3", [_add("h3", next_text="third")], now=3, gate="enforce")
    view = planner_view(doc)
    assert view["obligation"] is not None
    assert all(block["hypothesis"] in {"h1", "h2", "h3"} for block in view["detail"])


def test_closure_outcomes_count_obligations_not_judgment_attempts(tmp_path: Path):
    store, closure_id = _seeded_store(tmp_path)
    doc = store.load()
    outcome = closure_outcomes(doc)
    assert outcome["distinct_closures"] == 1
    assert outcome["closures"][0]["outcome"] == "open"


def test_turn_does_not_judge_an_obligation_created_in_the_same_message(tmp_path: Path):
    store = FileLedger(Path(tmp_path) / "ledger.json", task_id="t")
    store.submit({"update_id": "u1", "ops": [_add("h1", next_text="step")]})
    doc, _ = _apply(store.load(), "u2", [_attempt("h1", "a1", status="FAILED")], now=2, gate="enforce")
    assert _open(doc)["targets"]


def test_gate_off_keeps_full_ledger_injection(tmp_path: Path):
    settings = LedgerSettings(task="t", path=str(Path(tmp_path) / "ledger.json"), v4lite_gate="off")
    store = FileLedger(Path(settings.path), task_id="t")
    store.submit({"update_id": "u1", "ops": [_add("h1", next_text="check")]})
    section = render_planner_section(store.load(), path=settings.path)
    assert "ledger file" in section


def test_planner_turn_classifies_pending_and_is_free_without_it():
    """有 pending 时仍是分类围栏。没有 pending 时，Next 复核与否都用 free。"""
    pending, _ = _apply(
        new_document("t"), "u1",
        [_add("h1", next_text="check"), _attempt("h1", "a1", status="FAILED")],
        gate="enforce",
    )
    classified = render_planner_section(pending, path="ledger.json")
    assert "This turn classifies every Pending ref" in classified
    assert "classify_target" in classified
    assert "set_next_experiment" in classified
    assert "No open closure" not in classified

    unreviewed, _ = _apply(new_document("t"), "u1", [_add("h1", next_text="check")], gate="off")
    unreviewed, _ = _apply(unreviewed, "u2", [_attempt("h1", "a1", status="FAILED")], now=2, gate="off")
    free_unreviewed = render_planner_section(unreviewed, path="ledger.json")
    assert "No open closure. An empty ledger reply is allowed." in free_unreviewed
    assert "This turn classifies" not in free_unreviewed
    labeled = render_ledger_section(unreviewed, path="ledger.json")
    assert "Last proposed experiment (not re-reviewed after finished attempts): check" in labeled

    reviewed, _ = _apply(new_document("t"), "u1", [_add("h1", next_text="first")], gate="off")
    reviewed, _ = _apply(reviewed, "u2", [_attempt("h1", "a1", status="SUCCESS")], now=2, gate="off")
    reviewed, receipts = _apply(reviewed, "u3", [{
        "op": "set_next_experiment",
        "hypothesis_id": "h1",
        "observed_replace_revision": reviewed["hypotheses"]["h1"]["replace_revision"],
        "next_discriminating_experiment": "second",
    }], now=3, gate="off")
    assert receipts[0]["accepted"] is True
    assert reviewed["hypotheses"]["h1"]["next_revision"] == 2
    assert reviewed["hypotheses"]["h1"]["next_history"][0]["text"] == "first"
    validate_document(reviewed)
    free_reviewed = render_planner_section(reviewed, path="ledger.json")
    assert "No open closure. An empty ledger reply is allowed." in free_reviewed
    assert "This turn classifies" not in free_reviewed
    assert "second" in free_reviewed


def test_new_attempt_then_next_update_keeps_one_recheck():
    doc = new_document("t")
    doc, _ = _apply(doc, "u1", [_add("h1", next_text="first")], gate="enforce")
    doc, _ = _apply(doc, "u2", [
        _attempt("h1", "a1", status="SUCCESS"),
        {"op": "set_next_experiment", "hypothesis_id": "h1",
         "next_discriminating_experiment": "second",
         "observed_replace_revision": doc["hypotheses"]["h1"]["replace_revision"]},
    ], now=2)
    assert doc["hypotheses"]["h1"]["next_revision"] == 2
    assert len(doc["hypotheses"]["h1"]["next_history"]) == 1


def test_repeat_closure_does_not_regenerate_the_same_obligation():
    doc = new_document("t")
    doc, _ = _apply(doc, "u1", [_add("h1", next_text="check"), _attempt("h1", "a1", status="FAILED")],
                    gate="enforce")
    first = _open(doc)["closure_id"]
    result = finish_closure(doc, first, "no ledger update")
    assert result["complete"] is False
    assert [row["closure_id"] for row in doc["obligations"].values()] == [first]


def test_archived_dependency_keys_drop_on_write_and_add_dependency_is_rejected():
    """旧台账可以带着依赖表被读入。下一次写入丢掉这些键，不把 add_dependency 当成操作。"""
    archived = new_document("t")
    archived["dependencies"] = {
        "e1": {"id": "e1", "dependent": "h2", "prerequisite": "h1", "relation": "depends_on", "active": True},
    }
    archived["forward_index"] = {"h2": ["e1"]}
    archived["reverse_index"] = {"h1": ["e1"]}
    archived["v4lite"] = {"gate": "shadow", "dependency_epoch": 4, "missing_edge_watch": ["h1"]}
    validate_document(archived)
    assert archived["dependencies"]["e1"]["dependent"] == "h2"

    doc, receipts = _apply(archived, "u1", [_add("h1", next_text="check")], gate="off")
    assert receipts[0]["accepted"] is True
    assert "dependencies" not in doc
    assert "forward_index" not in doc
    assert "reverse_index" not in doc
    assert "dependency_epoch" not in (doc.get("v4lite") or {})
    assert "missing_edge_watch" not in (doc.get("v4lite") or {})
    assert archived["dependencies"]["e1"]["prerequisite"] == "h1"

    doc, receipts = apply_update(doc, {"update_id": "u-dep", "ops": [{
        "op": "add_dependency",
        "id": "e1",
        "dependent": "h1",
        "prerequisite": "h1",
        "relation": "depends_on",
    }]}, now_ns=2, v4lite_gate="enforce")
    assert receipts[0]["accepted"] is False
    assert receipts[0]["reason"] == "unknown_op"
    assert "dependencies" not in doc
    section = render_planner_section(doc, path="ledger.json")
    assert "add_dependency" not in section
    assert "Indirect candidates" not in section


def _detail_ids(section: str) -> list[str]:
    return [line.split()[1] for line in section.splitlines() if line.startswith("### ")]


def test_ablation_shares_attempt_detail_and_leaves_old_obligations():
    """B 保持 enforce，不创建义务，也不把旧 open 义务重新送进分类。Detail 两臂相同。"""
    armed, receipts = _apply(new_document("t"), "u1", [
        _add("h-done", next_text="check"),
        _attempt("h-done", "a1", status="FAILED", result="method failed"),
    ], gate="enforce")
    assert all(row["accepted"] for row in receipts)
    assert _open(armed)["closure_id"] == "c1"

    quiet, receipts = _apply(new_document("t"), "u1", [
        _add("h-done", next_text="check"),
        _attempt("h-done", "a1", status="FAILED", result="method failed"),
        _add("h-open", next_text="later"),
    ], gate="enforce", obligations=False)
    assert all(row["accepted"] for row in receipts)
    assert quiet["obligations"] == {}
    assert quiet["v4lite"]["gate"] == "enforce"
    assert quiet["hypotheses"]["h-done"]["next_revision"] == 1
    quiet, receipts = _apply(quiet, "u-next", [{
        "op": "set_next_experiment",
        "hypothesis_id": "h-done",
        "observed_replace_revision": quiet["hypotheses"]["h-done"]["replace_revision"],
        "next_discriminating_experiment": "read the other path",
    }, {
        "op": "update_hypothesis",
        "hypothesis_id": "h-done",
        "supporting_evidence": ["the first read is kept"],
    }], now=2, gate="enforce", obligations=False)
    assert all(row["accepted"] for row in receipts)
    assert quiet["hypotheses"]["h-done"]["next_discriminating_experiment"] == "read the other path"
    assert quiet["obligations"] == {}
    focused = prepare_turn_document(
        quiet, gate="enforce", focus="h-done", obligations=False,
    )
    assert focused["obligations"] == {}

    stale = json.loads(json.dumps(armed))
    before = json.loads(json.dumps(stale["obligations"]))
    stale, receipts = _apply(stale, "u-later", [
        _attempt("h-done", "a2", status="SUCCESS", result="second read"),
        _classify(_open(stale)["closure_id"], "h-done", "unaffected"),
    ], now=2, gate="enforce", obligations=False)
    assert [row["accepted"] for row in receipts] == [True, False]
    assert receipts[1]["reason"] == "closure_obligations_off"
    assert stale["obligations"] == before
    assert "a2" in stale["hypotheses"]["h-done"]["attempts"]

    parked = _apply(new_document("t"), "u1", [
        _add("h-done", next_text="check"),
        _attempt("h-done", "a1", status="FAILED", result="method failed"),
        _add("h-open", next_text="later"),
        _attempt("h-open", "a-run", status="RUNNING"),
    ], gate="off")[0]
    parked["obligations"] = {"c9": {
        "closure_id": "c9",
        "status": "open",
        "targets": [{"ref": "h-open", "state": "pending"}],
    }}
    view = planner_view(parked)
    assert [block["hypothesis"] for block in view["detail"]] == ["h-done"]
    shown_a = render_planner_section(parked, path="ledger.json", closure_obligations=True)
    shown_b = render_planner_section(parked, path="ledger.json", closure_obligations=False)
    assert _detail_ids(shown_a) == _detail_ids(shown_b) == ["h-done"]
    assert "method failed" in shown_a and "method failed" in shown_b
    assert "This turn classifies every Pending ref" in shown_a
    assert "classify_target" in shown_a
    assert "No open closure. An empty ledger reply is allowed." in shown_b
    assert "classify_target" not in shown_b
    assert "This turn classifies" not in shown_b
    assert parked["obligations"]["c9"]["status"] == "open"


def test_ablation_watch_does_not_classify_or_judge(tmp_path: Path):
    store = FileLedger(Path(tmp_path) / "ledger.json", task_id="t")
    store.submit({"update_id": "u1", "ops": [
        _add("h1", next_text="check"),
        _attempt("h1", "a1", status="FAILED"),
    ]}, v4lite_gate="enforce", closure_obligations=True)
    before = json.loads(json.dumps(store.load()["obligations"]))
    closure_id = _open(store.load())["closure_id"]
    settings = LedgerSettings(
        task="t", path=store.path, v4lite_gate="enforce", closure_obligations=False,
    )
    watch = LedgerWatch(store, settings=settings, worker_id="w", phase_epoch=1)
    payload = {
        "update_id": "u-conclude",
        "ops": [
            _attempt("h1", "a2", status="SUCCESS", result="banner changed"),
            _classify(closure_id, "h1", "unaffected"),
        ],
    }
    watch.feed_text("\n".join([
        json.dumps({"type": "message_end", "message": {
            "role": "assistant",
            "content": [{"type": "text", "text": "```ledger\n" + json.dumps(payload) + "\n```"}],
        }}),
        "",
    ]))
    document = store.load()
    assert document["obligations"] == before
    assert "a2" in document["hypotheses"]["h1"]["attempts"]
    assert watch.stats["closure_judgment_attempts"] == 0
    assert watch.stats["closure_complete_judgments"] == 0
    assert watch.stats["closure_incomplete_judgments"] == 0
    rejected = [row for row in document["parser_receipts"] if row.get("op") == "classify_target"]
    assert rejected and rejected[-1]["reason"] == "closure_obligations_off"
