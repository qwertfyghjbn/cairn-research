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
         "status": "INFEASIBLE", "failure_reason": "search space far too large"},
        {"op": "update_hypothesis", "hypothesis_id": "h1", "status": "REFUTED"},
    ]}, now_ns=3)
    assert all(r["accepted"] for r in receipts[:2])
    assert not receipts[2]["accepted"]
    assert receipts[2]["reason"] == "refuted_requires_contradicting_evidence"
    assert doc["hypotheses"]["h1"]["status"] == "OPEN"


def test_refuted_requires_contradicting_evidence_and_supported_requires_supporting():
    doc = _add(_doc())
    doc, receipts = apply_update(doc, {"update_id": "u1", "ops": [
        {"op": "update_hypothesis", "hypothesis_id": "h1", "status": "SUPPORTED"},
        {"op": "update_hypothesis", "hypothesis_id": "h1", "status": "SUPPORTED",
         "supporting_evidence": ["output matches the predicted pattern"]},
    ]}, now_ns=2)
    assert not receipts[0]["accepted"]
    assert receipts[1]["accepted"]
    doc, receipts = apply_update(doc, {"update_id": "u2", "ops": [
        {"op": "update_hypothesis", "hypothesis_id": "h1", "status": "REFUTED",
         "contradicting_evidence": ["second sample breaks the pattern"]}]}, now_ns=3)
    assert receipts[0]["accepted"]
    assert doc["hypotheses"]["h1"]["status"] == "REFUTED"


def test_infeasible_requires_reason_but_failed_does_not():
    doc = _attempt(_add(_doc()))
    doc, receipts = apply_update(doc, {"update_id": "u1", "ops": [
        {"op": "update_attempt", "hypothesis_id": "h1", "attempt_id": "h1-a1",
         "status": "INFEASIBLE"}]}, now_ns=3)
    assert not receipts[0]["accepted"] and receipts[0]["reason"] == "missing_failure_reason"

    doc2 = _attempt(_add(_doc()), attempt_id="h1-b1")
    doc2, receipts = apply_update(doc2, {"update_id": "u2", "ops": [
        {"op": "update_attempt", "hypothesis_id": "h1", "attempt_id": "h1-b1",
         "status": "FAILED"}]}, now_ns=3)
    assert receipts[0]["accepted"]
    assert doc2["hypotheses"]["h1"]["attempts"]["h1-b1"]["failure_reason"] is None


def test_attempt_terminal_states_are_historical_retry_registers_new_attempt():
    doc = _attempt(_add(_doc()))
    doc, receipts = apply_update(doc, {"update_id": "u1", "ops": [
        {"op": "update_attempt", "hypothesis_id": "h1", "attempt_id": "h1-a1",
         "status": "FAILED", "failure_reason": "tool crashed"}]}, now_ns=3)
    assert receipts[0]["accepted"]
    doc, receipts = apply_update(doc, {"update_id": "u2", "ops": [
        {"op": "update_attempt", "hypothesis_id": "h1", "attempt_id": "h1-a1",
         "status": "RUNNING"}]}, now_ns=4)
    assert not receipts[0]["accepted"]
    doc, receipts = apply_update(doc, {"update_id": "u3", "ops": [
        {"op": "register_attempt", "hypothesis_id": "h1", "attempt_id": "h1-a2",
         "method": "same method, fresh try", "status": "RUNNING"}]}, now_ns=5)
    assert receipts[0]["accepted"]


# ---------- 2. 更新自由度：重开与部分更新 ----------

def test_refuted_hypothesis_reopens_with_evidence():
    doc = _add(_doc())
    doc, _ = apply_update(doc, {"update_id": "u1", "ops": [
        {"op": "update_hypothesis", "hypothesis_id": "h1", "status": "REFUTED",
         "contradicting_evidence": ["sample 2 breaks the pattern"]}]}, now_ns=2)
    doc, receipts = apply_update(doc, {"update_id": "u2", "ops": [
        {"op": "update_hypothesis", "hypothesis_id": "h1", "status": "OPEN",
         "supporting_evidence": ["earlier sample was misread"]}]}, now_ns=3)
    assert receipts[0]["accepted"]
    assert doc["hypotheses"]["h1"]["status"] == "OPEN"


def test_reopen_without_evidence_in_same_op_rejected():
    doc = _add(_doc())
    doc, _ = apply_update(doc, {"update_id": "u1", "ops": [
        {"op": "update_hypothesis", "hypothesis_id": "h1", "status": "REFUTED",
         "contradicting_evidence": ["sample 2 breaks the pattern"]}]}, now_ns=2)
    doc, receipts = apply_update(doc, {"update_id": "u2", "ops": [
        {"op": "update_hypothesis", "hypothesis_id": "h1", "status": "OPEN"}]}, now_ns=3)
    assert not receipts[0]["accepted"] and receipts[0]["reason"] == "reopen_requires_evidence"


def test_supported_demotes_to_open_and_refuted_flips_to_supported_with_evidence():
    doc = _add(_doc())
    doc, _ = apply_update(doc, {"update_id": "u1", "ops": [
        {"op": "update_hypothesis", "hypothesis_id": "h1", "status": "SUPPORTED",
         "supporting_evidence": ["pattern holds on 3 samples"]}]}, now_ns=2)
    doc, receipts = apply_update(doc, {"update_id": "u2", "ops": [
        {"op": "update_hypothesis", "hypothesis_id": "h1", "status": "OPEN",
         "contradicting_evidence": ["sample 10 deviates"]}]}, now_ns=3)
    assert receipts[0]["accepted"]
    doc, receipts = apply_update(doc, {"update_id": "u3", "ops": [
        {"op": "update_hypothesis", "hypothesis_id": "h1", "status": "SUPPORTED",
         "supporting_evidence": ["deviation explained by measurement noise"]}]}, now_ns=4)
    assert receipts[0]["accepted"]
    assert doc["hypotheses"]["h1"]["status"] == "SUPPORTED"


def test_deferred_round_trip_is_free():
    doc = _add(_doc())
    doc, receipts = apply_update(doc, {"update_id": "u1", "ops": [
        {"op": "update_hypothesis", "hypothesis_id": "h1", "status": "DEFERRED"},
        {"op": "update_hypothesis", "hypothesis_id": "h1", "status": "OPEN"},
    ]}, now_ns=2)
    assert all(r["accepted"] for r in receipts)


def test_evidence_append_on_judged_hypothesis_and_attempts_allowed_without_status_change():
    doc = _add(_doc())
    doc, _ = apply_update(doc, {"update_id": "u1", "ops": [
        {"op": "update_hypothesis", "hypothesis_id": "h1", "status": "REFUTED",
         "contradicting_evidence": ["sample 2 breaks the pattern"]}]}, now_ns=2)
    doc, receipts = apply_update(doc, {"update_id": "u2", "ops": [
        {"op": "update_hypothesis", "hypothesis_id": "h1",
         "contradicting_evidence": ["another conflicting observation"]},
        {"op": "register_attempt", "hypothesis_id": "h1", "attempt_id": "h1-a1",
         "method": "double-check the refuting sample"},
        {"op": "set_next_experiment", "hypothesis_id": "h1",
         "next_discriminating_experiment": "rerun the failing sample"},
    ]}, now_ns=3)
    assert all(r["accepted"] for r in receipts)
    assert doc["hypotheses"]["h1"]["status"] == "REFUTED"


def test_partial_updates_without_status_are_legal():
    doc = _add(_doc())
    doc, receipts = apply_update(doc, {"update_id": "u1", "ops": [
        {"op": "update_hypothesis", "hypothesis_id": "h1",
         "supporting_evidence": ["one observation"]},
        {"op": "set_next_experiment", "hypothesis_id": "h1",
         "next_discriminating_experiment": "collect a second sample"},
    ]}, now_ns=2)
    assert all(r["accepted"] for r in receipts)
    hypothesis = doc["hypotheses"]["h1"]
    assert hypothesis["status"] == "OPEN"
    assert hypothesis["next_discriminating_experiment"] == "collect a second sample"


def test_per_op_verdicts_isolate_rejected_ops_in_one_payload():
    doc = _add(_doc())
    doc, receipts = apply_update(doc, {"update_id": "u1", "ops": [
        {"op": "update_hypothesis", "hypothesis_id": "h1", "status": "REFUTED"},
        {"op": "set_next_experiment", "hypothesis_id": "h1",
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
        watch.feed_text(json.dumps({"type": "agent_end", "messages": [
            {"role": "assistant", "content": "final summary of the session"}]}) + chr(10))
        doc = store.load()
        assert doc["hypotheses"]["h1"]["status"] == "OPEN"
        assert doc["sessions"][-1]["conclusion"] == "final summary of the session"
        assert watch.stats["ops_accepted"] == 1
        assert watch.stats["session_summaries"] == 1
        assert watch.stats["ledger_bytes_max"] > 0


def test_render_section_shows_reopen_history_and_empty_state():
    empty = render_ledger_section(_doc(), path="/p")
    assert "No hypotheses recorded yet" in empty
    doc = _add(_doc())
    doc, _ = apply_update(doc, {"update_id": "u1", "ops": [
        {"op": "update_hypothesis", "hypothesis_id": "h1", "status": "REFUTED",
         "contradicting_evidence": ["x"]}]}, now_ns=2)
    doc, _ = apply_update(doc, {"update_id": "u2", "ops": [
        {"op": "update_hypothesis", "hypothesis_id": "h1", "status": "OPEN",
         "supporting_evidence": ["misread"]}]}, now_ns=3)
    section = render_ledger_section(doc, path="/p")
    assert "### h1 [OPEN]" in section
    assert "misread" in section
