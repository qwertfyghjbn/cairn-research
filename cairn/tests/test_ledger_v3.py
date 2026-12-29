"""Ledger v3：完成态一次登记、可选更新工具、运行中增量通知。零 API、零 Docker。

这些测试证明信息可以被记下并在下一次安全边界被另一名 Worker 读到。
它们不要求 Agent 采用通知，也不检查求解结果。
"""

from __future__ import annotations

import json
import tempfile
import threading
from pathlib import Path

import pytest

from cairn.dispatcher.ledger.document import LABEL, ROUND5_SCHEMA, new_document, validate_document
from cairn.dispatcher.ledger.prompt import render_ledger_section
from cairn.dispatcher.ledger.propagate import hub_for, ledger_read_changes, ledger_update
from cairn.dispatcher.ledger.runtime import LedgerSettings
from cairn.dispatcher.ledger.store import FileLedger
from cairn.dispatcher.ledger.updates import submit_text
from cairn.dispatcher.ledger.watch import LedgerWatch


def _store(tmp: str, name: str = "ledger.json") -> FileLedger:
    return FileLedger(Path(tmp) / name, task_id="t")


def _add_op(hypothesis_id: str = "h1") -> dict:
    return {"op": "add_hypothesis", "hypothesis_id": hypothesis_id, "statement": "a claim"}


def _done_op(attempt_id: str = "h1-a1", *, status: str = "SUCCESS", result: str = "observed",
             evidence: list[str] | None = None, method: str = "read the note") -> dict:
    op = {
        "op": "register_attempt",
        "hypothesis_id": "h1",
        "attempt_id": attempt_id,
        "method": method,
        "status": status,
        "result": result,
        "evidence": ["note.txt:1"] if evidence is None else evidence,
    }
    return op


def _event(message: dict) -> str:
    return json.dumps({"type": "message_end", "message": message}) + "\n"


def _text_event(text: str) -> str:
    return _event({"role": "assistant", "content": [{"type": "text", "text": text}]})


def _tool_event(payload: dict) -> str:
    return _event({"role": "assistant", "content": [
        {"type": "toolCall", "name": "ledger_update", "arguments": payload},
    ]})


def _fence(payload: dict) -> str:
    return "```ledger\n" + json.dumps(payload) + "\n```"


def _comparable(document: dict) -> dict:
    hypotheses = {}
    for key, hypothesis in document["hypotheses"].items():
        attempts = {}
        for attempt_id, attempt in hypothesis["attempts"].items():
            attempts[attempt_id] = {
                "status": attempt["status"],
                "method": attempt["method"],
                "result": attempt.get("result"),
                "evidence": attempt.get("evidence"),
                "failure_reason": attempt.get("failure_reason"),
            }
        hypotheses[key] = {"status": hypothesis["status"], "attempts": attempts}
    return {
        "schema": document["schema"],
        "revision": document["revision"],
        "hypotheses": hypotheses,
        "changes": document.get("changes"),
    }


def _running_pair(tmp: str) -> tuple[FileLedger, LedgerWatch, LedgerWatch]:
    store = _store(tmp)
    worker_a = LedgerWatch(store, worker_id="A")
    worker_b = LedgerWatch(store, worker_id="B")
    for watch in (worker_a, worker_b):
        watch.feed_text(json.dumps({"type": "session", "id": watch.worker_id}) + "\n")
        watch.feed_text(_text_event("still exploring"))
    assert worker_a.notices == []
    assert worker_b.notices == []
    return store, worker_a, worker_b


def test_completed_attempt_registers_once_and_rejects_duplicates_and_bad_refs():
    doc = new_document("t")
    payload = {"update_id": "u-done", "ops": [_add_op(), _done_op()]}
    from cairn.dispatcher.ledger.document import apply_update

    doc, receipts = apply_update(doc, payload, now_ns=1)
    assert [row["accepted"] for row in receipts] == [True, True]
    attempt = doc["hypotheses"]["h1"]["attempts"]["h1-a1"]
    assert attempt["status"] == "SUCCESS"
    assert attempt["result"] == "observed"
    assert attempt["evidence"] == ["note.txt:1"]
    assert doc["hypotheses"]["h1"]["status"] == "OPEN"
    assert doc["changes"][-1]["revision"] == 1

    doc, rejected = apply_update(doc, {"update_id": "u-dup-id", "ops": [_done_op()]}, now_ns=2)
    assert rejected[0]["reason"] == "duplicate_attempt_id"
    assert doc["hypotheses"]["h1"]["attempts"]["h1-a1"]["result"] == "observed"

    doc, same = apply_update(doc, {"update_id": "u-dup-body", "ops": [
        _done_op("h1-a2")]}, now_ns=3)
    assert same[0]["reason"] == "duplicate_attempt"
    assert "h1-a2" not in doc["hypotheses"]["h1"]["attempts"]

    doc, other = apply_update(doc, {"update_id": "u-other", "ops": [
        _done_op("h1-a3", result="different outcome")]}, now_ns=4)
    assert other[0]["accepted"]
    assert set(doc["hypotheses"]["h1"]["attempts"]) == {"h1-a1", "h1-a3"}

    doc, missing = apply_update(doc, {"update_id": "u-no-evidence", "ops": [{
        "op": "register_attempt", "hypothesis_id": "h1", "attempt_id": "h1-a4",
        "method": "read the note", "status": "FAILED", "result": "no output",
    }]}, now_ns=5)
    assert missing[0]["reason"] == "missing_evidence"

    doc, infeasible = apply_update(doc, {"update_id": "u-infeasible", "ops": [
        _done_op("h1-a5", status="INFEASIBLE", result="not applicable")]}, now_ns=6)
    assert infeasible[0]["reason"] == "missing_failure_reason"

    doc, bad_reason = apply_update(doc, {"update_id": "u-success-reason", "ops": [{
        **_done_op("h1-a6"), "failure_reason": "should not be here",
    }]}, now_ns=7)
    assert bad_reason[0]["reason"] == "failure_reason_not_allowed"

    doc, unknown = apply_update(doc, {"update_id": "u-unknown", "ops": [{
        **_done_op("h1-a7"), "hypothesis_id": "missing",
    }]}, now_ns=8)
    assert unknown[0]["reason"] == "unknown_hypothesis"

    doc, overwrite = apply_update(doc, {"update_id": "u-overwrite", "ops": [{
        "op": "update_attempt", "hypothesis_id": "h1", "attempt_id": "h1-a1",
        "observed_attempt_revision": 1, "status": "FAILED", "failure_reason": "changed my mind",
    }]}, now_ns=9)
    assert overwrite[0]["reason"] == "illegal_transition"
    assert doc["hypotheses"]["h1"]["attempts"]["h1-a1"]["status"] == "SUCCESS"
    validate_document(doc)


def test_stepwise_attempt_path_still_reaches_success():
    from cairn.dispatcher.ledger.document import apply_update

    doc, receipts = apply_update(new_document("t"), {"update_id": "u1", "ops": [
        _add_op(),
        {"op": "register_attempt", "hypothesis_id": "h1", "attempt_id": "h1-a1",
         "method": "read the note", "status": "UNTRIED"},
        {"op": "update_attempt", "hypothesis_id": "h1", "attempt_id": "h1-a1",
         "observed_attempt_revision": 0, "status": "RUNNING"},
        {"op": "update_attempt", "hypothesis_id": "h1", "attempt_id": "h1-a1",
         "observed_attempt_revision": 0, "status": "SUCCESS"},
    ]}, now_ns=1)
    assert all(row["accepted"] for row in receipts)
    assert doc["hypotheses"]["h1"]["attempts"]["h1-a1"]["status"] == "SUCCESS"


def test_ledger_update_matches_fence_and_returns_a_failure_receipt():
    with tempfile.TemporaryDirectory() as tmp:
        fenced = _store(tmp, "fence.json")
        tooled = _store(tmp, "tool.json")
        payload = {"update_id": "u1", "ops": [_add_op(), _done_op()]}
        fence_receipts = submit_text(fenced, _fence(payload))
        tool_receipt = ledger_update(tooled, payload, worker_id="A")
        assert all(row["accepted"] for row in fence_receipts)
        assert tool_receipt["ok"] is True
        assert tool_receipt["accepted"] == 2
        assert tool_receipt["rejected"] == 0
        assert _comparable(fenced.load()) == _comparable(tooled.load())

        rejected = ledger_update(tooled, {"update_id": "u2", "ops": [{
            "op": "register_attempt", "hypothesis_id": "missing", "attempt_id": "x",
            "method": "read the note", "status": "SUCCESS", "result": "no",
            "evidence": ["note.txt:1"],
        }]}, worker_id="A")
        assert rejected["ok"] is False
        assert rejected["receipts"][0]["reason"] == "unknown_hypothesis"
        assert tooled.load()["hypotheses"]["h1"]["attempts"]["h1-a1"]["status"] == "SUCCESS"

        partial = ledger_update(tooled, {"update_id": "u3", "ops": [
            _add_op("h2"),
            {"op": "update_attempt", "hypothesis_id": "h2", "attempt_id": "nope", "status": "SUCCESS"},
        ]})
        assert partial["ok"] is False
        assert partial["accepted"] == 1
        assert partial["rejected"] == 1
        assert "h2" in tooled.load()["hypotheses"]

        class Broken:
            path = str(Path(tmp) / "broken")

            def load(self):
                return {"revision": 0, "changes": []}

            def submit(self, _payload, session_id=None, *, v4lite_gate=None, closure_obligations=True):
                raise OSError("disk")

        failure = ledger_update(Broken(), payload)
        assert failure == {"ok": False, "reason": "store_failure", "detail": "OSError",
                           "accepted": 0, "rejected": 0, "receipts": []}

        watch = LedgerWatch(Broken(), worker_id="A")
        watch.feed_text(_tool_event(payload))
        assert watch.failure is None
        assert watch.stats["store_failures"] == 1
        assert watch.stats["assistant_turns"] == 1


def test_running_worker_sees_unseen_revision_at_next_boundary():
    with tempfile.TemporaryDirectory() as tmp:
        store, worker_a, worker_b = _running_pair(tmp)
        payload = {"update_id": "u1", "ops": [_add_op(), _done_op()]}
        worker_a.feed_text(_tool_event(payload))
        assert worker_a.notices == []
        assert worker_a.failure is None

        worker_b.feed_text(_text_event("next model turn"))
        assert len(worker_b.notices) == 1
        notice = worker_b.notices[0]
        assert notice["kind"] == "ledger_notice"
        assert notice["reference_only"] is True
        assert notice["since"] == 0
        assert notice["revision"] == 1
        assert {row["op"] for row in notice["changes"]} == {"add_hypothesis", "register_attempt"}
        assert "hypotheses" not in notice
        details = ledger_read_changes(store, "B", since=notice["since"])
        assert set(details["hypotheses"]) == {"A:h1"}
        assert details["hypotheses"]["A:h1"]["attempts"]["A:h1-a1"]["status"] == "SUCCESS"
        assert worker_b.notices[0] == notice

        worker_b.feed_text(_text_event("nothing new"))
        assert len(worker_b.notices) == 1

        worker_a.feed_text(_text_event(_fence({
            "update_id": "u2",
            "ops": [{
                "op": "update_hypothesis",
                "hypothesis_id": "h1",
                "observed_replace_revision": 1,
                "status": "REFUTED",
                "contradicting_evidence": ["the note says otherwise"],
            }],
        })))
        worker_b.feed_text(_text_event("after the revision"))
        revised = worker_b.notices[1]
        assert revised["since"] == 1
        assert revised["revision"] == 2
        assert revised["changes"][0]["status"] == "REFUTED"
        assert all(row["revision"] > 1 for row in revised["changes"])

        worker_a.feed_text(_text_event(_fence({
            "update_id": "u3",
            "ops": [{
                "op": "update_hypothesis",
                "hypothesis_id": "h1",
                "observed_replace_revision": 2,
                "status": "OPEN",
                "supporting_evidence": ["a later note reopens it"],
            }],
        })))
        worker_b.feed_text(_text_event("after reopen"))
        assert worker_b.notices[2]["changes"][0]["status"] == "OPEN"
        assert store.load()["hypotheses"]["A:h1"]["status"] == "OPEN"


def test_quiet_single_worker_and_unread_ledger_add_no_repeated_notice():
    with tempfile.TemporaryDirectory() as tmp:
        store = _store(tmp)
        alone = LedgerWatch(store, worker_id="A")
        alone.feed_text(_text_event("no hypotheses yet"))
        alone.feed_text(_text_event("still none"))
        assert alone.notices == []
        assert store.load()["revision"] == 0
        assert store.load()["hypotheses"] == {}

        alone.feed_text(_tool_event({"update_id": "u1", "ops": [_add_op()]}))
        alone.feed_text(_text_event("continue alone"))
        assert alone.notices == []

        unread = _store(tmp, "unread.json")
        receipt = ledger_update(unread, {"update_id": "u1", "ops": [_add_op()]})
        assert receipt["ok"] is True
        assert unread.load()["revision"] == 1

        full = render_ledger_section(store.load(), path=store.path)
        notice = {"kind": "ledger_notice", "changes": store.load()["changes"]}
        assert len(json.dumps(notice)) < len(full)


def test_concurrent_writes_do_not_drop_updates_or_cross_runs():
    with tempfile.TemporaryDirectory() as tmp:
        shared = _store(tmp, "shared.json")
        other = _store(tmp, "other.json")

        def write(index: int) -> None:
            for step in range(8):
                ledger_update(shared, {"update_id": f"w{index}-{step}", "ops": [
                    _add_op(f"h{index}-{step}"),
                ]}, worker_id=f"W{index}")

        threads = [threading.Thread(target=write, args=(index,)) for index in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        document = shared.load()
        assert document["revision"] == 16
        assert len(document["hypotheses"]) == 16
        validate_document(document)

        ledger_update(other, {"update_id": "u-other", "ops": [_add_op("foreign")]}, worker_id="Z")
        watcher = LedgerWatch(shared, worker_id="reader")
        watcher.feed_text(_text_event("read the shared run"))
        identifiers = {row.get("hypothesis_id") for notice in watcher.notices for row in notice["changes"]}
        assert "foreign" not in identifiers
        assert "foreign" not in shared.load()["hypotheses"]
        assert set(other.load()["hypotheses"]) == {"foreign"}


def test_internal_notices_and_model_visible_propagation_counted_separately():
    """watch.notices 是 Cairn 侧边界增量；steer 与工具拉取才是模型可见口径。"""
    with tempfile.TemporaryDirectory() as tmp:
        store = _store(tmp)
        watch = LedgerWatch(store, worker_id="B")
        watch.feed_text(json.dumps({"type": "session", "id": "s1"}) + "\n")

        # Cairn 侧：别人写了一版 → B 的下一回合边界出现内部通知。
        ledger_update(store, {"update_id": "u1", "ops": [_add_op()]}, worker_id="A")
        watch.feed_text(_text_event("B 的回合"))
        assert len(watch.notices) == 1
        assert watch.stats["model_visible_steers"] == 0
        assert watch.stats["ledger_tool_pulls"] == 0

        # 模型可见口径一：pi 扩展把通知 steer 进下一次模型请求；在事件流上
        # 表现为 role=custom 的 message_end（customType=ledger_notice）。
        watch.feed_text(_event({"role": "custom", "customType": "ledger_notice",
                                "content": "[ledger notice, reference only] revision 1 ..."}))
        watch.feed_text(_event({"role": "custom", "customType": "other_extension",
                                "content": "[ledger notice, reference only] not ours"}))
        assert watch.stats["model_visible_steers"] == 1
        assert len(watch.notices) == 1

        # 模型可见口径二：模型主动拉取 ledger_read_changes。
        watch.feed_text(json.dumps({
            "type": "tool_execution_end",
            "toolCallId": "t1",
            "toolName": "ledger_read_changes",
            "result": {},
            "isError": False,
        }) + "\n")
        watch.feed_text(json.dumps({
            "type": "tool_execution_end",
            "toolCallId": "t2",
            "toolName": "bash",
            "result": {},
            "isError": False,
        }) + "\n")
        assert watch.stats["ledger_tool_pulls"] == 1


def test_driver_adds_extension_only_when_env_flag_set():
    from cairn.dispatcher.workers.adapters.pi import PiDriver
    from cairn.dispatcher.config import WorkerConfig

    def _worker(env: dict) -> WorkerConfig:
        return WorkerConfig(name="pi-001", type="pi", task_types=["explore"],
                            max_running=1, priority=0, env=env)

    plain = _worker({"PI_MODEL": "m", "PI_BASE_URL": "http://x", "PI_PROVIDER_API": "openai-completions",
                     "PI_API_KEY": "k"})
    enabled = _worker({**plain.env, "CAIRN_PI_EXTENSION": "/tmp/ledger-extension.ts"})
    assert PiDriver._tools_value(plain) == PiDriver.BASE_TOOLS
    assert PiDriver._extension_argv(plain) == []
    assert PiDriver.LEDGER_TOOL in PiDriver._tools_value(enabled)
    assert PiDriver._extension_argv(enabled) == ["-e", "/tmp/ledger-extension.ts"]
    argv = PiDriver()._wrap_with_models(enabled, ["-p", "hi"])
    assert "-e" in argv and "/tmp/ledger-extension.ts" in argv


def test_round5_v2_document_stays_readable_and_migrates_on_write():
    assert LedgerSettings(task="t", policy_version=ROUND5_SCHEMA).policy_version == ROUND5_SCHEMA
    assert LedgerSettings(task="t").policy_version == LABEL
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "ledger.json"
        archived = new_document("archived-task")
        archived["schema"] = ROUND5_SCHEMA
        archived.pop("changes")
        path.write_bytes(json.dumps(archived).encode("utf-8"))
        before = path.read_bytes()
        store = FileLedger(path, task_id="archived-task")
        assert store.load()["schema"] == ROUND5_SCHEMA
        assert path.read_bytes() == before
        receipt = ledger_update(store, {"update_id": "u1", "ops": [_add_op()]})
        assert receipt["ok"] is True
        migrated = store.load()
        assert migrated["schema"] == LABEL
        assert migrated["changes"][0]["op"] == "add_hypothesis"
        validate_document(migrated)


HYPOTHESIS = "seed:h1"
A_NEXT = "count the marker again"
B_NEXT = "count the other marker"


def _read_revision_one(tmp: str) -> FileLedger:
    """两边都读过 rev=1 之后，A 写成 rev=2，B 拿旧号覆盖被拒。"""
    store = _store(tmp, "protocol.json")
    seeded = ledger_update(store, {"update_id": "u-seed", "ops": [{
        "op": "add_hypothesis", "hypothesis_id": "h1", "statement": "one shared row",
    }]}, worker_id="seed", session_id="seed")
    assert seeded["ok"] is True
    assert store.load()["revision"] == 1
    assert store.load()["hypotheses"][HYPOTHESIS]["replace_revision"] == 1
    hub_for(store).acknowledge("A", 1)
    hub_for(store).acknowledge("B", 1)

    accepted = ledger_update(store, {"update_id": "u-a", "ops": [{
        "op": "set_next_experiment",
        "hypothesis_id": HYPOTHESIS,
        "observed_replace_revision": 1,
        "next_discriminating_experiment": A_NEXT,
    }]}, worker_id="A", session_id="sess-a")
    assert accepted["ok"] is True
    assert store.load()["revision"] == 2

    stale = ledger_update(store, {"update_id": "u-b-stale", "ops": [
        _b_attempt(),
        {
            "op": "set_next_experiment",
            "hypothesis_id": HYPOTHESIS,
            "observed_replace_revision": 1,
            "next_discriminating_experiment": "outdated next",
        },
    ]}, worker_id="B", session_id="sess-b")
    assert stale["ok"] is False
    assert [row["accepted"] for row in stale["receipts"]] == [True, False]
    assert stale["receipts"][1]["reason"] == "stale_hypothesis"
    row = store.load()["hypotheses"][HYPOTHESIS]
    assert row["next_discriminating_experiment"] == A_NEXT
    assert row["replace_revision"] == 2
    assert row["attempts"]["sess-b:lane-b"]["result"] == "1"
    return store


def _pulled_revision(store: FileLedger) -> dict:
    pulled = ledger_read_changes(store, "B")
    row = pulled["hypotheses"][HYPOTHESIS]
    assert row["replace_revision"] == 2
    assert row["next_discriminating_experiment"] == A_NEXT
    assert row["attempts"]["sess-b:lane-b"]["result"] == "1"
    assert any(change["revision"] == 2 and change["update_id"] == "u-a" for change in pulled["changes"])
    return pulled


def _b_attempt() -> dict:
    return {
        "op": "register_attempt",
        "hypothesis_id": HYPOTHESIS,
        "attempt_id": "lane-b",
        "method": "count once",
        "status": "FAILED",
        "result": "1",
        "evidence": ["counted 1"],
    }


def test_stale_reader_retries_with_revision_two():
    with tempfile.TemporaryDirectory() as tmp:
        store = _read_revision_one(tmp)
        _pulled_revision(store)
        retried = ledger_update(store, {"update_id": "u-b-retry", "ops": [{
            "op": "set_next_experiment",
            "hypothesis_id": HYPOTHESIS,
            "observed_replace_revision": 2,
            "next_discriminating_experiment": B_NEXT,
        }]}, worker_id="B", session_id="sess-b")
        assert retried["ok"] is True
        document = validate_document(store.load())
        row = document["hypotheses"][HYPOTHESIS]
        assert row["next_discriminating_experiment"] == B_NEXT
        assert row["attempts"]["sess-b:lane-b"]["result"] == "1"
        assert any(change["revision"] == 2 and change["update_id"] == "u-a" for change in document["changes"])
        assert "outdated next" not in json.dumps(document)


def test_stale_reader_abandons_outdated_update():
    with tempfile.TemporaryDirectory() as tmp:
        store = _read_revision_one(tmp)
        _pulled_revision(store)
        document = validate_document(store.load())
        row = document["hypotheses"][HYPOTHESIS]
        assert row["next_discriminating_experiment"] == A_NEXT
        assert row["replace_revision"] == 2
        assert row["attempts"]["sess-b:lane-b"]["result"] == "1"
        assert any(change["revision"] == 2 and change["update_id"] == "u-a" for change in document["changes"])
        assert "outdated next" not in json.dumps(document)
