"""在 assistant/tool 边界记账。Kill 只发生在 toolResult 落盘后的下一个合法边界。"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Callable

from cairn.dispatcher.recovery.arms import INJECTED_SESSION_FAILURE, capabilities
from cairn.dispatcher.recovery.fact_commit import parse_fact_commits
from cairn.dispatcher.recovery.journal import JournalStore


@dataclass
class KillGate:
    fired: bool = False

    def claim(self) -> bool:
        if self.fired:
            return False
        self.fired = True
        return True


@dataclass
class RecoveryWatch:
    arm: str
    kill_at: float
    clock: Callable[[], float]
    gate: KillGate
    journal: JournalStore | None = None
    commit_fact: Callable[[str], str] | None = None
    failure: dict | None = None
    fact_ids: list[str] = field(default_factory=list)
    rejected_commits: list[str] = field(default_factory=list)
    session_id: str | None = None
    _buffer: str = ""
    _turn: int = 0
    _seen_tools: set[str] = field(default_factory=set)

    def feed_text(self, text: str) -> bool:
        if self.failure is not None:
            return False
        self._buffer += text
        killed = False
        while "\n" in self._buffer:
            line, self._buffer = self._buffer.split("\n", 1)
            if self._observe_line(line):
                killed = True
        return killed

    def _observe_line(self, line: str) -> bool:
        stripped = line.strip()
        if not stripped:
            return False
        try:
            event = json.loads(stripped)
        except json.JSONDecodeError:
            return False
        if not isinstance(event, dict):
            return False
        if event.get("type") == "session" and isinstance(event.get("id"), str):
            self.session_id = event["id"]
        kind = _boundary_kind(event)
        if kind is None:
            return False
        if kind == "tool" and not _remember_tool(self._seen_tools, event):
            return False
        caps = capabilities(self.arm)
        self._turn += 1
        record = {"event": event, "kind": kind, "session_id": self.session_id, "turn": self._turn}
        if caps.journal and self.journal is not None:
            self.journal.append(record)
        if kind == "assistant" and caps.fact_commit and self.commit_fact is not None:
            self._commit_from_assistant(event)
        if kind == "tool" and caps.kill and self.clock() >= self.kill_at and self.gate.claim():
            self.failure = self._failure_record()
            return True
        return False

    def _commit_from_assistant(self, event: dict) -> None:
        accepted, rejected = parse_fact_commits(_assistant_text(event))
        self.rejected_commits.extend(item.reason for item in rejected)
        for item in accepted:
            try:
                self.fact_ids.append(self.commit_fact(item.description))
            except Exception:
                self.rejected_commits.append("commit_failed")

    def _failure_record(self) -> dict:
        tail = self.journal.tail() if self.journal is not None else None
        journal = None
        if tail is not None:
            journal = {
                "limit": tail.limit,
                "omitted": tail.omitted,
                "total": tail.total,
                "truncated": tail.truncated,
            }
        return {
            "actual_seconds": self.clock(),
            "fact_ids": list(self.fact_ids),
            "journal": journal,
            "planned_seconds": self.kill_at,
            "session_id": self.session_id,
            "turn_index": self._turn,
            "type": INJECTED_SESSION_FAILURE,
        }


def _boundary_kind(event: dict) -> str | None:
    event_type = event.get("type")
    if event_type == "tool_execution_end":
        return "tool"
    message = event.get("message")
    if not isinstance(message, dict):
        return None
    role = message.get("role")
    if event_type == "message_end" and role == "assistant":
        return "assistant"
    if event_type == "message_end" and role == "tool":
        return "tool"
    return None


def _remember_tool(seen: set[str], event: dict) -> bool:
    identity = event.get("toolCallId") or event.get("tool_call_id")
    if not isinstance(identity, str) or not identity:
        return True
    if identity in seen:
        return False
    seen.add(identity)
    return True


def _assistant_text(event: dict) -> str:
    message = event.get("message")
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for item in content:
        if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str):
            parts.append(item["text"])
    return "\n".join(parts)
