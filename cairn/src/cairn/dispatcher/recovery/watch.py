"""在 assistant/tool 边界记账。Kill 发生在第 K 个合法 tool_execution_end。"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable

from cairn.dispatcher.recovery.arms import INJECTED_SESSION_FAILURE, capabilities
from cairn.dispatcher.recovery.fact_commit import parse_fact_commits, parse_fact_commits_v2
from cairn.dispatcher.recovery.journal import JournalStore


@dataclass
class KillGate:
    """整次 run 共用。工具计数跨 session 累加，claim 最多成功一次。"""

    fired: bool = False
    tool_count: int = 0
    claims: int = 0
    receipt: dict | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def note_tool(self, planned_k: int) -> tuple[int, bool]:
        with self._lock:
            self.tool_count += 1
            count = self.tool_count
            if self.fired or count != planned_k:
                return count, False
            self.fired = True
            self.claims += 1
            return count, True

    def claim(self) -> bool:
        with self._lock:
            if self.fired:
                return False
            self.fired = True
            self.claims += 1
            return True


@dataclass
class RecoveryWatch:
    arm: str
    planned_k: int
    gate: KillGate
    journal: JournalStore | None = None
    commit_fact: Callable | None = None
    fact_commit_version: str = "v1"
    on_kill: Callable[[], None] | None = None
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
        if event.get("type") == "tool_execution_end" and not _remember_tool(self._seen_tools, event):
            return False
        caps = capabilities(self.arm)
        self._turn += 1
        record = {"event": event, "kind": kind, "session_id": self.session_id, "turn": self._turn}
        if caps.journal and self.journal is not None:
            self.journal.append(record)
        if kind == "assistant" and caps.fact_commit and self.commit_fact is not None:
            self._commit_from_assistant(event)
        if event.get("type") == "tool_execution_end" and caps.kill:
            count, claimed = self.gate.note_tool(self.planned_k)
            if claimed:
                self.failure = self._failure_record(count, event)
                self.gate.receipt = self.failure
                if self.on_kill is not None:
                    self.on_kill()
                return True
        return False

    def _commit_from_assistant(self, event: dict) -> None:
        text = _assistant_text(event)
        if self.fact_commit_version == "v2":
            accepted_v2, rejected = parse_fact_commits_v2(text)
            self.rejected_commits.extend(item.reason for item in rejected)
            for item in accepted_v2:
                try:
                    self.fact_ids.append(self.commit_fact(item))
                except Exception:
                    self.rejected_commits.append("commit_failed")
            return
        accepted, rejected = parse_fact_commits(text)
        self.rejected_commits.extend(item.reason for item in rejected)
        for item in accepted:
            try:
                self.fact_ids.append(self.commit_fact(item.description))
            except Exception:
                self.rejected_commits.append("commit_failed")

    def _failure_record(self, actual_k: int, event: dict) -> dict:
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
            "actual_K": actual_k,
            "event_timestamp": _event_timestamp(event),
            "exactly_once": self.gate.claims == 1,
            "fact_ids": list(self.fact_ids),
            "journal": journal,
            "planned_K": self.planned_k,
            "session_id": self.session_id,
            "turn_index": self._turn,
            "type": INJECTED_SESSION_FAILURE,
            "victim_session": self.session_id,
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


def _event_timestamp(event: dict) -> str:
    stamp = event.get("timestamp")
    if isinstance(stamp, str) and stamp:
        return stamp
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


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
