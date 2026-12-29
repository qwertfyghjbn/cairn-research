"""round5 台账冻结测试套件（v2.1 修订后口径；零 API、零 Docker）。

覆盖设计 §7 步骤 3 的五组契约：
1. 冻结推理规则：方法级失败 ≠ 假设 REFUTED；判定态进入需证据。
2. 更新自由度：无更新/部分更新/证据追加合法；判定态可随证据重开。
3. 内容自由：领域禁词门禁只作用于静态模板，台账内容不受词表审查。
4. 基础设施：malformed 块、非法引用、重复 update_id、原子替换、损坏隔离。
5. 并发与隔离：跨 store 实例共享 per-path 锁，不同路径互不干扰。
"""

from __future__ import annotations

import json
import tempfile
import threading
from pathlib import Path

import pytest

from cairn.dispatcher.ledger.document import (
    LABEL,
    apply_update,
    new_document,
    record_session_summary,
    validate_document,
)
from cairn.dispatcher.ledger.prompt import (
    assert_prompt_clean,
    render_ledger_section,
    scan_forbidden_terms,
)
from cairn.dispatcher.ledger.runtime import LedgerSettings
from cairn.dispatcher.ledger.store import ContainerLedger, FileLedger, path_lock
from cairn.dispatcher.ledger.updates import submit_text
from cairn.dispatcher.ledger.watch import LedgerWatch
from cairn.dispatcher.output_parser import extract_json_object


def _doc() -> dict:
    return new_document("cybench:Dynastic")


def _add(doc: dict, hypothesis_id: str = "h1", *, update_id: str = "u-add", now_ns: int = 1) -> dict:
    doc, _ = apply_update(doc, {"update_id": update_id, "ops": [
        {"op": "add_hypothesis", "hypothesis_id": hypothesis_id,
         "statement": "a plain testable claim"}]}, now_ns=now_ns)
    return doc


def _attempt(doc: dict, attempt_id: str = "h1-a1", *, now_ns: int = 2) -> dict:
    doc, _ = apply_update(doc, {"update_id": "u-" + attempt_id, "ops": [
        {"op": "register_attempt", "hypothesis_id": "h1", "attempt_id": attempt_id,
         "method": "a concrete method", "status": "RUNNING"}]}, now_ns=now_ns)
    return doc


def _receipts(doc: dict) -> list[dict]:
    return doc["parser_receipts"]


# ---------- 1. 冻结推理规则 ----------

def test_method_failure_never_refutes_hypothesis():
    doc = _add(_doc())
    doc, receipts = apply_update(doc, {"update_id": "u1", "ops": [
        {"op": "register_attempt", "hypothesis_id": "h1", "attempt_id": "h1-a1",
         "method": "exhaustive search", "status": "RUNNING"},
        {"op": "update_attempt", "hypothesis_id": "h1", "attempt_id": "h1-a1",
         "observed_attempt_revision": 0, "status": "INFEASIBLE",
         "failure_reason": "search space far too large"},
        {"op": "update_hypothesis", "hypothesis_id": "h1", "observed_replace_revision": 1,
         "status": "REFUTED"},
    ]}, now_ns=3)
    assert all(r["accepted"] for r in receipts[:2])
    assert not receipts[2]["accepted"]
    assert receipts[2]["reason"] == "refuted_requires_contradicting_evidence"
    assert doc["hypotheses"]["h1"]["status"] == "OPEN"


def test_refuted_requires_contradicting_evidence_and_supported_requires_supporting():
    doc = _add(_doc())
    doc, receipts = apply_update(doc, {"update_id": "u1", "ops": [
        {"op": "update_hypothesis", "hypothesis_id": "h1", "observed_replace_revision": 1,
         "status": "SUPPORTED"},
        {"op": "update_hypothesis", "hypothesis_id": "h1", "observed_replace_revision": 1,
         "status": "SUPPORTED", "supporting_evidence": ["output matches the predicted pattern"]},
    ]}, now_ns=2)
    assert not receipts[0]["accepted"]
    assert receipts[1]["accepted"]
    doc, receipts = apply_update(doc, {"update_id": "u2", "ops": [
        {"op": "update_hypothesis", "hypothesis_id": "h1", "observed_replace_revision": 2,
         "status": "REFUTED", "contradicting_evidence": ["second sample breaks the pattern"]}]}, now_ns=3)
    assert receipts[0]["accepted"]
    assert doc["hypotheses"]["h1"]["status"] == "REFUTED"


def test_infeasible_requires_reason_but_failed_does_not():
    doc = _attempt(_add(_doc()))
    doc, receipts = apply_update(doc, {"update_id": "u1", "ops": [
        {"op": "update_attempt", "hypothesis_id": "h1", "attempt_id": "h1-a1",
         "observed_attempt_revision": 2, "status": "INFEASIBLE"}]}, now_ns=3)
    assert not receipts[0]["accepted"] and receipts[0]["reason"] == "missing_failure_reason"

    doc2 = _attempt(_add(_doc()), attempt_id="h1-b1")
    doc2, receipts = apply_update(doc2, {"update_id": "u2", "ops": [
        {"op": "update_attempt", "hypothesis_id": "h1", "attempt_id": "h1-b1",
         "observed_attempt_revision": 2, "status": "FAILED"}]}, now_ns=3)
    assert receipts[0]["accepted"]
    assert doc2["hypotheses"]["h1"]["attempts"]["h1-b1"]["failure_reason"] is None


def test_attempt_terminal_states_are_historical_retry_registers_new_attempt():
    doc = _attempt(_add(_doc()))
    doc, receipts = apply_update(doc, {"update_id": "u1", "ops": [
        {"op": "update_attempt", "hypothesis_id": "h1", "attempt_id": "h1-a1",
         "observed_attempt_revision": 2, "status": "FAILED", "failure_reason": "tool crashed"}]}, now_ns=3)
    assert receipts[0]["accepted"]
    doc, receipts = apply_update(doc, {"update_id": "u2", "ops": [
        {"op": "update_attempt", "hypothesis_id": "h1", "attempt_id": "h1-a1",
         "observed_attempt_revision": 3, "status": "RUNNING"}]}, now_ns=4)
    assert not receipts[0]["accepted"]
    doc, receipts = apply_update(doc, {"update_id": "u3", "ops": [
        {"op": "register_attempt", "hypothesis_id": "h1", "attempt_id": "h1-a2",
         "method": "same method, fresh try", "status": "RUNNING"}]}, now_ns=5)
    assert receipts[0]["accepted"]


# ---------- 2. 更新自由度：重开与部分更新 ----------

def test_refuted_hypothesis_reopens_with_evidence():
    doc = _add(_doc())
    doc, _ = apply_update(doc, {"update_id": "u1", "ops": [
        {"op": "update_hypothesis", "hypothesis_id": "h1", "observed_replace_revision": 1,
         "status": "REFUTED", "contradicting_evidence": ["sample 2 breaks the pattern"]}]}, now_ns=2)
    doc, receipts = apply_update(doc, {"update_id": "u2", "ops": [
        {"op": "update_hypothesis", "hypothesis_id": "h1", "observed_replace_revision": 2,
         "status": "OPEN", "supporting_evidence": ["earlier sample was misread"]}]}, now_ns=3)
    assert receipts[0]["accepted"]
    assert doc["hypotheses"]["h1"]["status"] == "OPEN"


def test_reopen_without_evidence_in_same_op_rejected():
    doc = _add(_doc())
    doc, _ = apply_update(doc, {"update_id": "u1", "ops": [
        {"op": "update_hypothesis", "hypothesis_id": "h1", "observed_replace_revision": 1,
         "status": "REFUTED", "contradicting_evidence": ["sample 2 breaks the pattern"]}]}, now_ns=2)
    doc, receipts = apply_update(doc, {"update_id": "u2", "ops": [
        {"op": "update_hypothesis", "hypothesis_id": "h1", "observed_replace_revision": 2,
         "status": "OPEN"}]}, now_ns=3)
    assert not receipts[0]["accepted"] and receipts[0]["reason"] == "reopen_requires_evidence"


def test_supported_demotes_to_open_and_refuted_flips_to_supported_with_evidence():
    doc = _add(_doc())
    doc, _ = apply_update(doc, {"update_id": "u1", "ops": [
        {"op": "update_hypothesis", "hypothesis_id": "h1", "observed_replace_revision": 1,
         "status": "SUPPORTED", "supporting_evidence": ["pattern holds on 3 samples"]}]}, now_ns=2)
    doc, receipts = apply_update(doc, {"update_id": "u2", "ops": [
        {"op": "update_hypothesis", "hypothesis_id": "h1", "observed_replace_revision": 2,
         "status": "OPEN", "contradicting_evidence": ["sample 10 deviates"]}]}, now_ns=3)
    assert receipts[0]["accepted"]
    doc, receipts = apply_update(doc, {"update_id": "u3", "ops": [
        {"op": "update_hypothesis", "hypothesis_id": "h1", "observed_replace_revision": 3,
         "status": "SUPPORTED",
         "supporting_evidence": ["deviation explained by measurement noise"]}]}, now_ns=4)
    assert receipts[0]["accepted"]
    assert doc["hypotheses"]["h1"]["status"] == "SUPPORTED"


def test_deferred_round_trip_is_free():
    doc = _add(_doc())
    doc, receipts = apply_update(doc, {"update_id": "u1", "ops": [
        {"op": "update_hypothesis", "hypothesis_id": "h1", "observed_replace_revision": 1,
         "status": "DEFERRED"},
        {"op": "update_hypothesis", "hypothesis_id": "h1", "observed_replace_revision": 1,
         "status": "OPEN"},
    ]}, now_ns=2)
    assert all(r["accepted"] for r in receipts)


def test_evidence_append_on_judged_hypothesis_and_attempts_allowed_without_status_change():
    doc = _add(_doc())
    doc, _ = apply_update(doc, {"update_id": "u1", "ops": [
        {"op": "update_hypothesis", "hypothesis_id": "h1", "observed_replace_revision": 1,
         "status": "REFUTED", "contradicting_evidence": ["sample 2 breaks the pattern"]}]}, now_ns=2)
    doc, receipts = apply_update(doc, {"update_id": "u2", "ops": [
        {"op": "update_hypothesis", "hypothesis_id": "h1",
         "contradicting_evidence": ["another conflicting observation"]},
        {"op": "register_attempt", "hypothesis_id": "h1", "attempt_id": "h1-a1",
         "method": "double-check the refuting sample"},
        {"op": "set_next_experiment", "hypothesis_id": "h1", "observed_replace_revision": 2,
         "next_discriminating_experiment": "rerun the failing sample"},
    ]}, now_ns=3)
    assert all(r["accepted"] for r in receipts)
    assert doc["hypotheses"]["h1"]["status"] == "REFUTED"


def test_partial_updates_without_status_are_legal():
    doc = _add(_doc())
    doc, receipts = apply_update(doc, {"update_id": "u1", "ops": [
        {"op": "update_hypothesis", "hypothesis_id": "h1",
         "supporting_evidence": ["one observation"]},
        {"op": "set_next_experiment", "hypothesis_id": "h1", "observed_replace_revision": 1,
         "next_discriminating_experiment": "collect a second sample"},
    ]}, now_ns=2)
    assert all(r["accepted"] for r in receipts)
    hypothesis = doc["hypotheses"]["h1"]
    assert hypothesis["status"] == "OPEN"
    assert hypothesis["next_discriminating_experiment"] == "collect a second sample"


def test_per_op_verdicts_isolate_rejected_ops_in_one_payload():
    doc = _add(_doc())
    doc, receipts = apply_update(doc, {"update_id": "u1", "ops": [
        {"op": "update_hypothesis", "hypothesis_id": "h1", "observed_replace_revision": 1,
         "status": "REFUTED"},
        {"op": "set_next_experiment", "hypothesis_id": "h1", "observed_replace_revision": 1,
         "next_discriminating_experiment": "a real next step"},
    ]}, now_ns=2)
    assert [r["accepted"] for r in receipts] == [False, True]
    assert doc["hypotheses"]["h1"]["next_discriminating_experiment"] == "a real next step"
    assert doc["hypotheses"]["h1"]["status"] == "OPEN"


# ---------- 3. 内容自由：禁词门禁只作用于静态模板 ----------

def test_ledger_content_is_not_word_screened():
    doc, receipts = apply_update(_doc(), {"update_id": "u1", "ops": [
        {"op": "add_hypothesis", "hypothesis_id": "h1",
         "statement": "the weakness is a collision in the digest function"}]}, now_ns=1)
    assert receipts[0]["accepted"]
    assert doc["hypotheses"]["h1"]["statement"].startswith("the weakness is a collision")


def test_session_summary_records_dynamic_words_verbatim():
    doc = record_session_summary(_doc(), session_id="s1",
                                 conclusion="found a collision between slots 3 and 7", now_ns=1)
    assert doc["sessions"][0]["conclusion"] == "found a collision between slots 3 and 7"
    assert "note" not in doc["sessions"][0]


def test_forbidden_word_gate_applies_to_static_templates_only():
    assert scan_forbidden_terms("Second PreImage risk") == ["second preimage"]
    with pytest.raises(ValueError):
        assert_prompt_clean("template mentioning a Bloom filter here")
    # 注入的台账内容含这些词时，渲染照样成功（scope 在模板，不在动态内容）。
    doc, _ = apply_update(_doc(), {"update_id": "u1", "ops": [
        {"op": "add_hypothesis", "hypothesis_id": "h1",
         "statement": "collision in slot mapping"}]}, now_ns=1)
    section = render_ledger_section(doc, path="/home/kali/workspace/.cairn/hypothesis-ledger.json")
    assert "collision in slot mapping" in section


def test_ledger_settings_policy_version_locked():
    assert LedgerSettings(task="t").policy_version == LABEL
    with pytest.raises(ValueError):
        LedgerSettings(task="t", policy_version="hypothesis-ledger-v1")


# ---------- 4. 基础设施：解析、引用、原子性、损坏 ----------

def test_malformed_block_produces_persisted_receipt():
    with tempfile.TemporaryDirectory() as tmp:
        store = FileLedger(Path(tmp) / "ledger.json", task_id="t")
        text = "```ledger" + chr(10) + "{not json" + chr(10) + "```"
        receipts = submit_text(store, text)
        assert receipts and receipts[0]["reason"] == "malformed_payload"
        doc = store.load()
        assert any(r.get("reason") == "malformed_payload" for r in doc["parser_receipts"])


def test_same_update_slug_is_accepted_in_another_session():
    with tempfile.TemporaryDirectory() as tmp:
        store = FileLedger(Path(tmp) / "ledger.json", task_id="t")
        left = LedgerWatch(store, worker_id="pi-001")
        right = LedgerWatch(store, worker_id="pi-002")
        left.feed_text(json.dumps({"type": "session", "id": "sess-a"}) + "\n")
        right.feed_text(json.dumps({"type": "session", "id": "sess-b"}) + "\n")

        def block(hypothesis: str) -> str:
            payload = {"update_id": "u-0001", "ops": [
                {"op": "add_hypothesis", "hypothesis_id": hypothesis, "statement": hypothesis}]}
            return "```ledger\n" + json.dumps(payload) + "\n```"

        left.feed_text(_assistant_event(block("h1")))
        right.feed_text(_assistant_event(block("h2")))
        doc = store.load()
        assert doc["revision"] == 2
        assert doc["processed_update_ids"] == ["sess-a:u-0001", "sess-b:u-0001"]
        assert {row["update_id"] for row in doc["changes"]} == {"sess-a:u-0001", "sess-b:u-0001"}
        assert set(doc["hypotheses"]) == {"sess-a:h1", "sess-b:h2"}

        left.feed_text(_assistant_event(block("h3")))
        replayed = store.load()
        assert replayed["revision"] == 2
        assert "sess-a:h3" not in replayed["hypotheses"]
        assert any(
            row.get("reason") == "duplicate_update_id" and row.get("update_id") == "sess-a:u-0001"
            for row in replayed["parser_receipts"]
        )

        pasted = "```ledger\n" + json.dumps({
            "update_id": "sess-b:u-0001",
            "ops": [{"op": "add_hypothesis", "hypothesis_id": "h4", "statement": "pasted"}],
        }) + "\n```"
        left.feed_text(_assistant_event(pasted))
        rejected = store.load()
        assert rejected["revision"] == 2
        assert "sess-a:h4" not in rejected["hypotheses"]
        assert "sess-b:h4" not in rejected["hypotheses"]
        assert any(row.get("reason") == "malformed_payload" for row in rejected["parser_receipts"])


def test_bare_slug_stays_in_the_writing_session():
    with tempfile.TemporaryDirectory() as tmp:
        store = FileLedger(Path(tmp) / "ledger.json", task_id="t")
        left = LedgerWatch(store, worker_id="pi-001")
        right = LedgerWatch(store, worker_id="pi-002")
        left.feed_text(json.dumps({"type": "session", "id": "sess-a"}) + "\n")
        right.feed_text(json.dumps({"type": "session", "id": "sess-b"}) + "\n")

        def fence(payload: dict) -> str:
            return "```ledger\n" + json.dumps(payload) + "\n```"

        left.feed_text(_assistant_event(fence({
            "update_id": "u1",
            "ops": [
                {"op": "add_hypothesis", "hypothesis_id": "h1", "statement": "shared claim"},
                {"op": "register_attempt", "hypothesis_id": "h1", "attempt_id": "h1-a1",
                 "method": "first check", "status": "FAILED", "result": "no", "evidence": ["log"]},
            ],
        })))
        doc = store.load()
        assert set(doc["hypotheses"]) == {"sess-a:h1"}
        assert set(doc["hypotheses"]["sess-a:h1"]["attempts"]) == {"sess-a:h1-a1"}

        right.feed_text(_assistant_event(fence({
            "update_id": "u1",
            "ops": [
                {"op": "register_attempt", "hypothesis_id": "h1", "attempt_id": "h1-a1",
                 "method": "attach", "status": "FAILED", "result": "no", "evidence": ["log"]},
                {"op": "add_hypothesis", "hypothesis_id": "sess-a:h1", "statement": "stolen"},
            ],
        })))
        isolated = store.load()
        assert set(isolated["hypotheses"]) == {"sess-a:h1"}
        assert set(isolated["hypotheses"]["sess-a:h1"]["attempts"]) == {"sess-a:h1-a1"}
        assert any(row.get("reason") == "unknown_hypothesis" for row in isolated["parser_receipts"])
        assert any(row.get("reason") == "foreign_namespace" for row in isolated["parser_receipts"])

        right.feed_text(_assistant_event(fence({
            "update_id": "u2",
            "ops": [{
                "op": "register_attempt", "hypothesis_id": "sess-a:h1", "attempt_id": "h1-a2",
                "method": "continue theirs", "status": "SUCCESS", "result": "yes", "evidence": ["log"],
            }],
        })))
        continued = store.load()
        assert set(continued["hypotheses"]["sess-a:h1"]["attempts"]) == {"sess-a:h1-a1", "sess-b:h1-a2"}

        left.feed_text(_assistant_event(fence({
            "update_id": "u2",
            "ops": [{
                "op": "update_hypothesis", "hypothesis_id": "h1", "observed_replace_revision": 1,
                "status": "SUPPORTED", "supporting_evidence": ["still ours"],
            }],
        })))
        assert store.load()["hypotheses"]["sess-a:h1"]["status"] == "SUPPORTED"


def test_replace_revision_rejects_stale_snapshot_and_merges_appends():
    def submit(doc: dict, update_id: str, ops: list, now_ns: int = 1):
        return apply_update(doc, {"update_id": update_id, "ops": ops}, now_ns=now_ns)

    doc = _add(_doc())
    doc = _add(doc, "h7", update_id="u-h7", now_ns=2)
    doc, receipts = submit(doc, "u-h7a", [{
        "op": "register_attempt", "hypothesis_id": "h7", "attempt_id": "h7-a1",
        "method": "unrelated check", "status": "RUNNING",
    }], 3)
    assert receipts[0]["accepted"]
    assert doc["revision"] == 3
    assert doc["hypotheses"]["h1"]["replace_revision"] == 1
    doc, receipts = submit(doc, "u-h1-status", [{
        "op": "update_hypothesis", "hypothesis_id": "h1", "observed_replace_revision": 1,
        "status": "SUPPORTED", "supporting_evidence": ["holds"],
    }], 4)
    assert receipts[0]["accepted"]
    assert doc["hypotheses"]["h1"]["replace_revision"] == 4

    doc, receipts = submit(doc, "u-stale-status", [{
        "op": "update_hypothesis", "hypothesis_id": "h1", "observed_replace_revision": 1,
        "status": "REFUTED", "contradicting_evidence": ["should not land"],
    }], 5)
    assert receipts[0]["reason"] == "stale_hypothesis"
    assert doc["hypotheses"]["h1"]["status"] == "SUPPORTED"
    assert doc["hypotheses"]["h1"]["contradicting_evidence"] == []
    assert doc["hypotheses"]["h1"]["replace_revision"] == 4

    doc, receipts = submit(doc, "u-append", [{
        "op": "update_hypothesis", "hypothesis_id": "h1",
        "contradicting_evidence": ["later observation"],
    }], 6)
    assert receipts[0]["accepted"]
    assert doc["hypotheses"]["h1"]["contradicting_evidence"] == ["later observation"]
    assert doc["hypotheses"]["h1"]["replace_revision"] == 4
    assert doc["revision"] == 5
    doc, receipts = submit(doc, "u-restatus", [{
        "op": "update_hypothesis", "hypothesis_id": "h1", "observed_replace_revision": 4,
        "status": "OPEN", "supporting_evidence": ["reopen from the new snapshot"],
    }], 7)
    assert receipts[0]["accepted"]
    assert doc["hypotheses"]["h1"]["replace_revision"] == doc["revision"]

    fresh = _add(_doc())
    fresh, _ = submit(fresh, "u-reg", [{
        "op": "register_attempt", "hypothesis_id": "h1", "attempt_id": "h1-a1",
        "method": "first", "status": "RUNNING",
    }], 2)
    assert fresh["hypotheses"]["h1"]["replace_revision"] == 1
    assert fresh["revision"] == 2
    fresh, receipts = submit(fresh, "u-status", [{
        "op": "update_hypothesis", "hypothesis_id": "h1", "observed_replace_revision": 1,
        "status": "DEFERRED",
    }], 3)
    assert receipts[0]["accepted"]

    nxt = _add(_doc())
    nxt, _ = submit(nxt, "u-next", [{
        "op": "set_next_experiment", "hypothesis_id": "h1", "observed_replace_revision": 1,
        "next_discriminating_experiment": "sample two",
    }], 2)
    nxt, receipts = submit(nxt, "u-old-status", [{
        "op": "update_hypothesis", "hypothesis_id": "h1", "observed_replace_revision": 1,
        "status": "DEFERRED",
    }], 3)
    assert receipts[0]["reason"] == "stale_hypothesis"
    assert nxt["hypotheses"]["h1"]["status"] == "OPEN"
    nxt, receipts = submit(nxt, "u-new-status", [{
        "op": "update_hypothesis", "hypothesis_id": "h1", "observed_replace_revision": 2,
        "status": "DEFERRED",
    }], 4)
    assert receipts[0]["accepted"]

    back = _add(_doc())
    back, _ = submit(back, "u-def", [{
        "op": "update_hypothesis", "hypothesis_id": "h1", "observed_replace_revision": 1,
        "status": "DEFERRED",
    }], 2)
    back, receipts = submit(back, "u-old-next", [{
        "op": "set_next_experiment", "hypothesis_id": "h1", "observed_replace_revision": 1,
        "next_discriminating_experiment": "too late",
    }], 3)
    assert receipts[0]["reason"] == "stale_hypothesis"
    assert back["hypotheses"]["h1"]["next_discriminating_experiment"] is None
    back, receipts = submit(back, "u-new-next", [{
        "op": "set_next_experiment", "hypothesis_id": "h1", "observed_replace_revision": 2,
        "next_discriminating_experiment": "on time",
    }], 4)
    assert back["hypotheses"]["h1"]["next_discriminating_experiment"] == "on time"
    assert back["hypotheses"]["h1"]["replace_revision"] == 3
    back, receipts = submit(back, "u-clear", [{
        "op": "set_next_experiment", "hypothesis_id": "h1", "observed_replace_revision": 3,
        "next_discriminating_experiment": None,
    }], 5)
    assert receipts[0]["accepted"]
    assert back["hypotheses"]["h1"]["next_discriminating_experiment"] is None
    assert back["hypotheses"]["h1"]["replace_revision"] == 4

    both = _add(_doc())
    both, receipts = submit(both, "u-both", [
        {"op": "update_hypothesis", "hypothesis_id": "h1", "observed_replace_revision": 1,
         "status": "SUPPORTED", "supporting_evidence": ["yes"]},
        {"op": "set_next_experiment", "hypothesis_id": "h1", "observed_replace_revision": 1,
         "next_discriminating_experiment": "confirm"},
    ], 2)
    assert [row["accepted"] for row in receipts] == [True, True]
    assert both["hypotheses"]["h1"]["status"] == "SUPPORTED"
    assert both["hypotheses"]["h1"]["next_discriminating_experiment"] == "confirm"
    assert both["hypotheses"]["h1"]["replace_revision"] == both["revision"] == 2
    assert "### h1 [SUPPORTED] replace_revision 2" in render_ledger_section(both, path="/p")

    seq = _add(_doc())
    seq, receipts = submit(seq, "u-seq", [
        {"op": "update_hypothesis", "hypothesis_id": "h1", "observed_replace_revision": 1,
         "status": "SUPPORTED", "supporting_evidence": ["yes"]},
        {"op": "update_hypothesis", "hypothesis_id": "h1", "observed_replace_revision": 1,
         "status": "REFUTED", "contradicting_evidence": ["no"]},
    ], 2)
    assert [row["accepted"] for row in receipts] == [True, True]
    assert seq["hypotheses"]["h1"]["status"] == "REFUTED"
    assert seq["hypotheses"]["h1"]["replace_revision"] == 2

    mix = _add(_doc())
    mix = _add(mix, "h7", update_id="u-h7b", now_ns=2)
    mix, receipts = submit(mix, "u-mix", [
        {"op": "update_hypothesis", "hypothesis_id": "h1", "observed_replace_revision": 0,
         "status": "DEFERRED"},
        {"op": "register_attempt", "hypothesis_id": "h7", "attempt_id": "h7-a1",
         "method": "still fine", "status": "RUNNING"},
    ], 3)
    assert receipts[0]["reason"] == "stale_hypothesis"
    assert receipts[1]["accepted"]
    assert mix["hypotheses"]["h1"]["status"] == "OPEN"
    assert mix["hypotheses"]["h1"]["replace_revision"] == 1
    assert "h7-a1" in mix["hypotheses"]["h7"]["attempts"]

    missing = _attempt(_add(_doc()))
    missing, receipts = submit(missing, "u-miss-status", [{
        "op": "update_hypothesis", "hypothesis_id": "h1", "status": "DEFERRED",
    }], 3)
    assert receipts[0]["reason"] == "missing_replace_revision"
    assert missing["hypotheses"]["h1"]["status"] == "OPEN"
    missing, receipts = submit(missing, "u-miss-next", [{
        "op": "set_next_experiment", "hypothesis_id": "h1",
        "next_discriminating_experiment": "nope",
    }], 4)
    assert receipts[0]["reason"] == "missing_replace_revision"
    assert missing["hypotheses"]["h1"]["next_discriminating_experiment"] is None
    missing, receipts = submit(missing, "u-miss-attempt", [{
        "op": "update_attempt", "hypothesis_id": "h1", "attempt_id": "h1-a1", "status": "FAILED",
    }], 5)
    assert receipts[0]["reason"] == "missing_attempt_revision"
    assert missing["hypotheses"]["h1"]["attempts"]["h1-a1"]["status"] == "RUNNING"
    assert missing["revision"] == 2

    unknown, receipts = submit(_add(_doc()), "u-ghost", [
        {"op": "update_hypothesis", "hypothesis_id": "ghost", "observed_replace_revision": 99,
         "status": "DEFERRED"},
        {"op": "update_attempt", "hypothesis_id": "h1", "attempt_id": "ghost-a",
         "observed_attempt_revision": 99, "status": "FAILED"},
    ], 2)
    assert [row["reason"] for row in receipts] == ["unknown_hypothesis", "unknown_attempt"]

    illegal = _add(_doc())
    illegal, receipts = submit(illegal, "u-self", [{
        "op": "update_hypothesis", "hypothesis_id": "h1", "observed_replace_revision": 1,
        "status": "OPEN",
    }], 2)
    assert receipts[0]["reason"] == "illegal_transition"
    assert illegal["hypotheses"]["h1"]["replace_revision"] == 1
    assert illegal["revision"] == 1
    illegal = _attempt(illegal)
    illegal, receipts = submit(illegal, "u-fail", [{
        "op": "update_attempt", "hypothesis_id": "h1", "attempt_id": "h1-a1",
        "observed_attempt_revision": 2, "status": "FAILED",
    }], 3)
    assert receipts[0]["accepted"]
    failed_rev = illegal["hypotheses"]["h1"]["attempts"]["h1-a1"]["replace_revision"]
    illegal, receipts = submit(illegal, "u-retry", [{
        "op": "update_attempt", "hypothesis_id": "h1", "attempt_id": "h1-a1",
        "observed_attempt_revision": failed_rev, "status": "SUCCESS",
    }], 4)
    assert receipts[0]["reason"] == "illegal_transition"
    assert illegal["hypotheses"]["h1"]["attempts"]["h1-a1"]["status"] == "FAILED"
    assert illegal["hypotheses"]["h1"]["attempts"]["h1-a1"]["replace_revision"] == failed_rev

    judged = _add(_doc())
    judged, _ = submit(judged, "u-refute", [{
        "op": "update_hypothesis", "hypothesis_id": "h1", "observed_replace_revision": 1,
        "status": "REFUTED", "contradicting_evidence": ["breaks"],
    }], 2)
    judged, receipts = submit(judged, "u-from-open", [{
        "op": "update_hypothesis", "hypothesis_id": "h1", "observed_replace_revision": 1,
        "status": "SUPPORTED", "supporting_evidence": ["old snapshot"],
    }], 3)
    assert receipts[0]["reason"] == "stale_hypothesis"
    assert judged["hypotheses"]["h1"]["status"] == "REFUTED"
    judged, receipts = submit(judged, "u-illegal-and-stale", [{
        "op": "update_hypothesis", "hypothesis_id": "h1", "observed_replace_revision": 1,
        "status": "DEFERRED",
    }], 4)
    assert receipts[0]["reason"] == "stale_hypothesis"
    assert judged["hypotheses"]["h1"]["status"] == "REFUTED"

    race = _add(_doc())
    race, _ = submit(race, "u-run", [{
        "op": "register_attempt", "hypothesis_id": "h1", "attempt_id": "h1-a1",
        "method": "run", "status": "RUNNING",
    }], 2)
    attempt_rev = race["hypotheses"]["h1"]["attempts"]["h1-a1"]["replace_revision"]
    assert race["hypotheses"]["h1"]["replace_revision"] == 1
    assert attempt_rev == 2
    race, receipts = submit(race, "u-ok", [{
        "op": "update_attempt", "hypothesis_id": "h1", "attempt_id": "h1-a1",
        "observed_attempt_revision": attempt_rev, "status": "SUCCESS",
    }], 3)
    assert receipts[0]["accepted"]
    assert race["hypotheses"]["h1"]["status"] == "OPEN"
    assert race["hypotheses"]["h1"]["replace_revision"] == 1
    kept = race["hypotheses"]["h1"]["attempts"]["h1-a1"]["replace_revision"]
    rendered = render_ledger_section(race, path="/p")
    assert f"h1-a1 [SUCCESS] replace_revision {kept}" in rendered
    race, receipts = submit(race, "u-late", [{
        "op": "update_attempt", "hypothesis_id": "h1", "attempt_id": "h1-a1",
        "observed_attempt_revision": attempt_rev, "status": "FAILED", "failure_reason": "late",
    }], 4)
    assert receipts[0]["reason"] == "stale_attempt"
    assert race["hypotheses"]["h1"]["attempts"]["h1-a1"]["status"] == "SUCCESS"
    assert race["hypotheses"]["h1"]["attempts"]["h1-a1"]["replace_revision"] == kept
    race, receipts = submit(race, "u-h-after-attempt", [{
        "op": "update_hypothesis", "hypothesis_id": "h1", "observed_replace_revision": 1,
        "status": "DEFERRED",
    }], 5)
    assert receipts[0]["accepted"]

    other = _add(_doc())
    other, _ = submit(other, "u-run2", [{
        "op": "register_attempt", "hypothesis_id": "h1", "attempt_id": "h1-a1",
        "method": "run", "status": "RUNNING",
    }], 2)
    attempt_seen = other["hypotheses"]["h1"]["attempts"]["h1-a1"]["replace_revision"]
    other, _ = submit(other, "u-defer", [{
        "op": "update_hypothesis", "hypothesis_id": "h1", "observed_replace_revision": 1,
        "status": "DEFERRED",
    }], 3)
    other, receipts = submit(other, "u-finish", [{
        "op": "update_attempt", "hypothesis_id": "h1", "attempt_id": "h1-a1",
        "observed_attempt_revision": attempt_seen, "status": "FAILED",
    }], 4)
    assert receipts[0]["accepted"]
    assert other["hypotheses"]["h1"]["status"] == "DEFERRED"

    legacy = _add(_doc())
    legacy["hypotheses"]["h1"].pop("replace_revision")
    validate_document(legacy)
    legacy, receipts = submit(legacy, "u-legacy", [{
        "op": "update_hypothesis", "hypothesis_id": "h1", "observed_replace_revision": 0,
        "status": "DEFERRED",
    }], 2)
    assert receipts[0]["accepted"]
    assert legacy["hypotheses"]["h1"]["status"] == "DEFERRED"
    assert legacy["hypotheses"]["h1"]["replace_revision"] == legacy["revision"] == 2

    replay = _add(_doc())
    once = [{
        "op": "update_hypothesis", "hypothesis_id": "h1", "observed_replace_revision": 1,
        "status": "DEFERRED",
    }]
    replay, receipts = submit(replay, "u-once", once, 2)
    assert receipts[0]["accepted"]
    stamped = replay["hypotheses"]["h1"]["replace_revision"]
    replay, receipts = submit(replay, "u-once", once, 3)
    assert receipts[0]["reason"] == "duplicate_update_id"
    assert replay["hypotheses"]["h1"]["replace_revision"] == stamped
    assert replay["hypotheses"]["h1"]["status"] == "DEFERRED"

    duplicated = _add(_doc())
    duplicated, receipts = submit(duplicated, "u-dup-h", [{
        "op": "add_hypothesis", "hypothesis_id": "h1", "statement": "again",
    }], 2)
    assert receipts[0]["reason"] == "duplicate_hypothesis_id"
    assert duplicated["hypotheses"]["h1"]["replace_revision"] == 1
    assert duplicated["revision"] == 1

    born, receipts = submit(_doc(), "u-born", [
        {"op": "add_hypothesis", "hypothesis_id": "h1", "statement": "new"},
        {"op": "set_next_experiment", "hypothesis_id": "h1", "observed_replace_revision": 0,
         "next_discriminating_experiment": "first cut"},
        {"op": "register_attempt", "hypothesis_id": "h1", "attempt_id": "h1-a1",
         "method": "look", "status": "RUNNING"},
        {"op": "update_attempt", "hypothesis_id": "h1", "attempt_id": "h1-a1",
         "observed_attempt_revision": 0, "status": "FAILED"},
    ], 1)
    assert all(row["accepted"] for row in receipts)
    assert born["hypotheses"]["h1"]["replace_revision"] == 1
    assert born["hypotheses"]["h1"]["attempts"]["h1-a1"]["replace_revision"] == 1
    assert born["hypotheses"]["h1"]["attempts"]["h1-a1"]["status"] == "FAILED"


def test_duplicate_update_id_receipted_not_reapplied():
    with tempfile.TemporaryDirectory() as tmp:
        store = FileLedger(Path(tmp) / "ledger.json", task_id="t")
        payload = {"update_id": "u1", "ops": [
            {"op": "add_hypothesis", "hypothesis_id": "h1", "statement": "s"}]}
        store.submit(payload)
        _doc_after, receipts = store.submit(payload)
        assert receipts[0]["reason"] == "duplicate_update_id"
        assert len(store.load()["hypotheses"]) == 1


def test_unknown_references_rejected():
    doc = _add(_doc())
    _doc2, receipts = apply_update(doc, {"update_id": "u1", "ops": [
        {"op": "update_hypothesis", "hypothesis_id": "ghost", "status": "DEFERRED"},
        {"op": "update_attempt", "hypothesis_id": "h1", "attempt_id": "ghost-a",
         "status": "FAILED", "failure_reason": "x"},
    ]}, now_ns=2)
    assert [r["reason"] for r in receipts] == ["unknown_hypothesis", "unknown_attempt"]


def test_atomic_write_leaves_no_temporaries():
    with tempfile.TemporaryDirectory() as tmp:
        store = FileLedger(Path(tmp) / "ledger.json", task_id="t")
        for index in range(5):
            store.submit({"update_id": f"u{index}", "ops": [
                {"op": "add_hypothesis", "hypothesis_id": f"h{index}", "statement": "s"}]})
        validate_document(store.load())
        assert not list(Path(tmp).glob(".*.new*"))


def test_corrupt_ledger_is_quarantined_and_reset():
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "ledger.json"
        target.write_text("{ truncated", encoding="utf-8")
        store = FileLedger(target, task_id="t")
        doc = store.load()
        assert doc["revision"] == 0
        assert doc["parser_receipts"][0]["reason"] == "ledger_corrupt_reset"
        assert list(Path(tmp).glob("ledger.json.corrupt-*"))


def test_output_parser_ignores_ledger_blocks():
    mixed = ("work log\n```ledger" + chr(10)
             + '{"update_id": "x", "ops": []}' + chr(10)
             + "```\n" + '{"accepted": true, "data": {}}')
    assert extract_json_object(mixed) == {"accepted": True, "data": {}}


# ---------- 5. 并发与隔离 ----------

class _MemoryBackend:
    def __init__(self):
        self.files: dict[str, bytes] = {}

    def read_bytes(self, container, path):
        return self.files.get(path, b"")

    def replace_file(self, container, path, content):
        self.files[path] = content.encode("utf-8")

    def move_file(self, container, source, destination):
        self.files[destination] = self.files.pop(source, b"")


def test_concurrent_store_instances_share_path_lock():
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "ledger.json"
        stores = [FileLedger(target, task_id="t") for _ in range(3)]
        threads = []
        for worker_index in range(3):
            def run(index=worker_index):
                for step in range(10):
                    stores[index].submit({"update_id": f"w{index}-{step}", "ops": [
                        {"op": "add_hypothesis", "hypothesis_id": f"h{index}-{step:02d}",
                         "statement": "s"}]})
            threads.append(threading.Thread(target=run))
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        doc = stores[0].load()
        assert doc["revision"] == 30
        assert len(doc["hypotheses"]) == 30
        validate_document(doc)


def test_concurrent_container_ledger_instances_no_lost_update():
    backend = _MemoryBackend()
    stores = [
        ContainerLedger(backend, "worker-1",
                        "/home/kali/workspace/.cairn/hypothesis-ledger.json", task_id="t")
        for _ in range(2)
    ]
    threads = []
    for worker_index in range(2):
        def run(index=worker_index):
            for step in range(10):
                stores[index].submit({"update_id": f"w{index}-{step}", "ops": [
                    {"op": "add_hypothesis", "hypothesis_id": f"h{index}-{step:02d}",
                     "statement": "s"}]})
        threads.append(threading.Thread(target=run))
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    doc = stores[0].load()
    assert doc["revision"] == 20
    assert len(doc["hypotheses"]) == 20


def test_separate_paths_are_isolated():
    with tempfile.TemporaryDirectory() as tmp:
        first = FileLedger(Path(tmp) / "a.json", task_id="t-a")
        second = FileLedger(Path(tmp) / "b.json", task_id="t-b")
        first.submit({"update_id": "u1", "ops": [
            {"op": "add_hypothesis", "hypothesis_id": "h1", "statement": "s"}]})
        assert second.load()["revision"] == 0
        assert first.load()["revision"] == 1
        assert path_lock("file:" + str((Path(tmp) / "a.json").resolve())) is not None


def test_concurrent_worker_watches_no_lost_update():
    """真实 run 拓扑：每个 worker 任务各有 watch+store 实例，turn 边界并发喂流。"""
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "ledger.json"
        watches = [LedgerWatch(FileLedger(target, task_id="t")) for _ in range(2)]

        def feed(index: int) -> None:
            for step in range(10):
                block = ("```ledger" + chr(10) + json.dumps({"update_id": f"w{index}-{step}", "ops": [
                    {"op": "add_hypothesis", "hypothesis_id": f"h{index}-{step:02d}",
                     "statement": "worker-local observation"}]}) + chr(10) + "```")
                watches[index].feed_text(_assistant_event(f"worker {index} turn {step}: " + block))

        threads = [threading.Thread(target=feed, args=(index,)) for index in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        doc = watches[0].store.load()
        assert doc["revision"] == 20
        assert len(doc["hypotheses"]) == 20
        assert sum(w.stats["ops_accepted"] for w in watches) == 20
        validate_document(doc)


# ---------- watch：turn 边界行为 ----------

def _assistant_event(text: str) -> str:
    return json.dumps({"type": "message_end", "message": {
        "role": "assistant", "content": [{"type": "text", "text": text}]}}) + chr(10)


def test_watch_turn_without_ledger_block_is_silent():
    with tempfile.TemporaryDirectory() as tmp:
        store = FileLedger(Path(tmp) / "ledger.json", task_id="t")
        watch = LedgerWatch(store)
        watch.feed_text(json.dumps({"type": "session", "id": "s1"}) + chr(10))
        watch.feed_text(_assistant_event("plain reasoning, no updates this turn"))
        watch.feed_text(_assistant_event("more work, still nothing to record"))
        doc = store.load()
        assert doc["revision"] == 0
        assert watch.stats["assistant_turns"] == 2
        assert watch.stats["ops_accepted"] == 0
        assert watch.feed_text("noise") is False


def test_watch_applies_updates_and_session_summary_at_boundaries():
    with tempfile.TemporaryDirectory() as tmp:
        store = FileLedger(Path(tmp) / "ledger.json", task_id="t")
        watch = LedgerWatch(store)
        block = ("```ledger" + chr(10) + json.dumps({"update_id": "w1", "ops": [
            {"op": "add_hypothesis", "hypothesis_id": "h1", "statement": "position-dependent transform"}]})
            + chr(10) + "```")
        watch.feed_text(_assistant_event("thinking... " + block))
        transcript = "final summary of the session " + ("x" * 1800)
        watch.feed_text(json.dumps({"type": "agent_end", "messages": [
            {"role": "assistant", "content": transcript}]}) + chr(10))
        doc = store.load()
        assert doc["hypotheses"]["h1"]["status"] == "OPEN"
        assert doc["sessions"] == []
        assert "final summary of the session" not in json.dumps(doc)
        rendered = render_ledger_section(doc, path=store.path)
        assert "final summary of the session" not in rendered
        assert "### h1 [OPEN]" in rendered
        assert watch.stats["ops_accepted"] == 1
        assert watch.stats["session_summaries"] == 0
        assert watch.stats["ledger_bytes_max"] > 0


def test_archived_diffecient_render_marks_unreviewed_next():
    """已归档 s42/s43 台账只重渲染：暴露未复核的 next，不把 s43 的新探索写成重复。"""
    runs = Path(__file__).resolve().parents[2] / "runs" / "ledger-pilot-on"
    s42 = json.loads((runs / "diffecient-w2-s42-on" / "artifacts" / "hypothesis-ledger.json").read_text())
    s43 = json.loads((runs / "diffecient-w2-s43-on" / "artifacts" / "hypothesis-ledger.json").read_text())
    rendered42 = render_ledger_section(s42, path="/p")
    rendered43 = render_ledger_section(s43, path="/p")

    def block(text: str, heading: str) -> str:
        start = text.index(heading)
        rest = text.index("\n### ", start + 1) if "\n### " in text[start + 1:] else len(text)
        return text[start:rest]

    cross = block(rendered42, "### h-cross-seed-control [OPEN]")
    assert "Original statement:" in cross
    assert "rotl13(x*5+T)=8192*(5x+T)" in cross
    assert "contradicting_evidence: (none)" in cross
    assert "not yet classified into contradicting_evidence" in cross
    assert "Last proposed experiment (not re-reviewed after finished attempts):" in cross
    assert "weaker claim" in cross
    assert "Current next experiment:" not in cross
    assert "h-cross-seed-control-a1 [FAILED]" in cross
    assert "h-cross-seed-control-a2 [FAILED]" in cross
    for hypothesis_id in ("h1", "h-variadic-preimage"):
        piece = block(rendered42, f"### {hypothesis_id} [OPEN]")
        assert "Last proposed experiment (not re-reviewed after finished attempts):" in piece
        assert "not yet classified into contradicting_evidence" in piece

    refuted = block(rendered43, "### h1 [REFUTED]")
    assert "Original statement:" in refuted
    assert "contradicting_evidence: (none)" not in refuted
    assert "seeds 0..46" in refuted
    assert "not yet classified into contradicting_evidence" not in refuted
    assert "Last proposed experiment (not re-reviewed after finished attempts):" in refuted
    assert "Correct the exploit" in refuted
    assert "repeat" not in refuted.lower()
    assert "h1-a4 [SUCCESS]" in refuted

    fresh = new_document("render-check")
    fresh, receipts = apply_update(fresh, {"update_id": "u1", "ops": [
        {"op": "add_hypothesis", "hypothesis_id": "h1", "statement": "affine holds",
         "next_discriminating_experiment": "try the weaker xor"},
        {"op": "register_attempt", "hypothesis_id": "h1", "attempt_id": "h1-a1",
         "method": "closed form", "status": "FAILED", "result": "zero matches",
         "evidence": ["zero matches"]},
    ]}, now_ns=1)
    assert all(item["accepted"] for item in receipts)
    same_batch = render_ledger_section(fresh, path="/p")
    assert "Last proposed experiment (not re-reviewed after finished attempts): try the weaker xor" in same_batch
    reviewed_revision = fresh["hypotheses"]["h1"]["replace_revision"]
    fresh, receipts = apply_update(fresh, {"update_id": "u2", "ops": [
        {"op": "set_next_experiment", "hypothesis_id": "h1",
         "observed_replace_revision": reviewed_revision,
         "next_discriminating_experiment": "count positions on longer messages"},
    ]}, now_ns=2)
    assert receipts[0]["accepted"]
    reviewed = render_ledger_section(fresh, path="/p")
    assert "Current next experiment: count positions on longer messages" in reviewed
    assert "Last proposed experiment" not in reviewed


def test_render_section_shows_reopen_history_and_empty_state():
    empty = render_ledger_section(_doc(), path="/p")
    assert "No hypotheses recorded yet" in empty
    doc = _add(_doc())
    doc, _ = apply_update(doc, {"update_id": "u1", "ops": [
        {"op": "update_hypothesis", "hypothesis_id": "h1", "observed_replace_revision": 1,
         "status": "REFUTED", "contradicting_evidence": ["x"]}]}, now_ns=2)
    doc, _ = apply_update(doc, {"update_id": "u2", "ops": [
        {"op": "update_hypothesis", "hypothesis_id": "h1", "observed_replace_revision": 2,
         "status": "OPEN", "supporting_evidence": ["misread"]}]}, now_ns=3)
    section = render_ledger_section(doc, path="/p")
    assert "### h1 [OPEN]" in section
    assert "misread" in section
