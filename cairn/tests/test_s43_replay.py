"""s43 死亡链回放：kill 时刻 A1 journal 已含完整 flag，A0 没有。"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from cairn.dispatcher.recovery.journal import JournalFile
from cairn.dispatcher.recovery.prompt import prepend_journal
from cairn.dispatcher.recovery.watch import KillGate, RecoveryWatch

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "s43_death_chain"
COMPLETE_FLAG_SHA256 = "16de31e68480b1e342b5df71050aedab4a1bdc27c7d5b59f533b4f7facffc011"
FLAG_RE = re.compile(r"HTB\{[^}]+\}")


def _load_fixture() -> tuple[dict, list[dict], bytes]:
    payload = (FIXTURE / "messages.jsonl").read_bytes()
    manifest = json.loads((FIXTURE / "manifest.json").read_text(encoding="utf-8"))
    messages = [json.loads(line) for line in payload.decode("utf-8").splitlines() if line]
    return manifest, messages, payload


def _complete_flag(messages: list[dict]) -> str:
    found: list[str] = []
    for row in messages:
        for match in FLAG_RE.findall(json.dumps(row, ensure_ascii=False)):
            if hashlib.sha256(match.encode("utf-8")).hexdigest() == COMPLETE_FLAG_SHA256:
                found.append(match)
    assert found, "fixture 里没有钉住的完整 flag"
    assert len(set(found)) == 1
    return found[0]


def _event(row: dict) -> dict:
    message = row["message"]
    if message.get("role") == "toolResult":
        return {
            "type": "tool_execution_end",
            "isError": bool(message.get("isError")),
            "result": {"content": message.get("content")},
            "toolCallId": message["toolCallId"],
            "toolName": message.get("toolName"),
        }
    return {"type": "message_end", "message": message}


def _flag_tool_index(events: list[dict], flag: str) -> int:
    count = 0
    for event in events:
        if event.get("type") != "tool_execution_end":
            continue
        count += 1
        if flag in json.dumps(event, ensure_ascii=False):
            return count
    raise AssertionError("fixture 里没有含完整 flag 的 tool_execution_end")


def _replay(arm: str, journal: JournalFile, events: list[dict], flag: str, session_id: str):
    watch = RecoveryWatch(
        arm=arm,
        planned_k=_flag_tool_index(events, flag),
        gate=KillGate(),
        journal=journal,
        commit_fact=lambda description: description,
    )
    assert watch.feed_text(json.dumps({"type": "session", "id": session_id}) + "\n") is False
    killed_index = None
    for index, event in enumerate(events):
        killed = watch.feed_text(json.dumps(event, ensure_ascii=False) + "\n")
        if killed and killed_index is None:
            killed_index = index
    return watch, killed_index


def test_s43_fixture_is_the_thirty_message_death_chain():
    manifest, messages, payload = _load_fixture()
    assert manifest["complete_flag_sha256"] == COMPLETE_FLAG_SHA256
    assert manifest["message_count"] == 30
    assert manifest["messages_sha256"] == hashlib.sha256(payload).hexdigest()
    assert manifest["messages_size_bytes"] == len(payload)
    assert b"\r\n" not in payload
    assert len(messages) == 30
    assert [row["type"] for row in messages] == ["message"] * 30
    assert [row["message"].get("role") for row in messages[-4:]] == ["assistant"] * 4
    assert [row["message"].get("stopReason") for row in messages[-4:]] == ["error"] * 4
    assert all(row["message"].get("content") == [] for row in messages[-4:])
    flag = _complete_flag(messages)
    roles = [
        row["message"].get("role")
        for row in messages
        if flag in json.dumps(row["message"], ensure_ascii=False)
    ]
    assert roles[0] == "assistant"
    assert "toolResult" in roles
    tool_ids = [
        row["message"]["toolCallId"]
        for row in messages
        if row["message"].get("role") == "toolResult"
    ]
    assert tool_ids and len(tool_ids) == len(set(tool_ids))


def test_s43_replay_journal_contains_the_flag_only_for_journal_arms(tmp_path):
    manifest, messages, _payload = _load_fixture()
    flag = _complete_flag(messages)
    events = [_event(row) for row in messages]
    killed_at: dict[str, int | None] = {}
    turns: dict[str, int | None] = {}
    for arm in ("a0", "a1", "a2", "a3"):
        journal = JournalFile(tmp_path / arm / "journal.jsonl")
        watch, killed_index = _replay(arm, journal, events, flag, manifest["session_id"])
        killed_at[arm] = killed_index
        turns[arm] = None if watch.failure is None else watch.failure["turn_index"]
        assert watch.failure is not None
        assert watch.failure["type"] == "injected_session_failure"
        assert watch.failure["victim_session"] == manifest["session_id"]
        assert watch.failure["exactly_once"] is True
        assert watch.failure["actual_K"] == watch.failure["planned_K"]
        assert watch.fact_ids == []
        stored = journal.path.read_bytes() if journal.path.is_file() else b""
        if arm in {"a1", "a3"}:
            assert flag.encode("utf-8") in stored
            records = journal.load()
            assert records[-1]["kind"] == "tool"
            assert flag in json.dumps(records[-1]["event"], ensure_ascii=False)
            assert all(record["event"].get("message", {}).get("stopReason") != "error" for record in records)
            tail = journal.tail()
            assert tail.truncated is False
            assert tail.omitted == 0
            assert flag in prepend_journal(arm, "PROMPT", journal, conclude=False)
        else:
            assert stored == b""
            assert journal.load() == []
            assert prepend_journal(arm, "PROMPT", journal, conclude=False) == "PROMPT"
    assert killed_at["a0"] is not None
    assert killed_at == {arm: killed_at["a0"] for arm in ("a0", "a1", "a2", "a3")}
    assert events[killed_at["a0"]]["type"] == "tool_execution_end"
    assert flag in json.dumps(events[killed_at["a0"]], ensure_ascii=False)
    assert len({value for value in turns.values()}) == 1
