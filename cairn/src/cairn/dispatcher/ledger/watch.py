"""turn 边界台账 watch：喂 stdout 事件流，在 assistant 消息结束时提交 ledger 块。

与 RecoveryWatch 同一挂接协议（feed_text / failure），因此 run_worker_process
无需区分。区别：台账路径永不主动杀 session——解析/落盘异常只计数并记录
（stats.store_failures），由分析与 manifest 侧决定 run 有效性。
"""

from __future__ import annotations

import json
import logging
import threading

from cairn.dispatcher.ledger.updates import iter_ledger_payloads, submit_text

LOG = logging.getLogger(__name__)
SESSION_SUMMARY_CHARS = 2000


class LedgerWatch:
    def __init__(self, store, settings=None):
        self.store = store
        self.settings = settings  # 共享观测通道（dispatcher 进程内单例 settings）
        self.failure = None  # 协议占位：台账永不注入 session 失败
        self._lock = threading.Lock()
        self._buffer = ""
        self._session_id = None
        self._last_assistant = ""
        self._pushed: dict[str, int] = {}
        self.stats = {
            "assistant_turns": 0,
            "blocks_submitted": 0,
            "ops_accepted": 0,
            "ops_rejected": 0,
            "session_summaries": 0,
            "ledger_bytes_last": 0,
            "ledger_bytes_max": 0,
            "store_failures": 0,
        }

    def feed_text(self, text: str) -> bool:
        if not isinstance(text, str):
            return False
        with self._lock:
            self._buffer += text
            while "\n" in self._buffer:
                line, self._buffer = self._buffer.split("\n", 1)
                self._observe_line(line)
        return False

    def _observe_line(self, line: str) -> None:
        stripped = line.strip()
        if not stripped:
            return
        try:
            event = json.loads(stripped)
        except ValueError:
            return
        if not isinstance(event, dict):
            return
        if event.get("type") == "session" and isinstance(event.get("id"), str):
            self._session_id = event["id"]
            return
        if event.get("type") == "message_end":
            message = event.get("message")
            if isinstance(message, dict) and message.get("role") == "assistant":
                self._on_assistant_turn(_message_text(message))
            return
        if event.get("type") == "agent_end":
            self._on_agent_end(event)

    def _on_assistant_turn(self, text: str) -> None:
        self.stats["assistant_turns"] += 1
        self._last_assistant = text[-SESSION_SUMMARY_CHARS:]
        blocks = sum(1 for _ in iter_ledger_payloads(text))
        self.stats["blocks_submitted"] += blocks
        try:
            receipts = submit_text(self.store, text)
        except Exception:
            # 提交链路（容器写、JSON 编码）失败：计数记录，不杀 session。
            self.stats["store_failures"] += 1
            LOG.exception("ledger submit failed session=%s", self._session_id)
            self._note_settings()
            return
        accepted = sum(1 for r in receipts if r.get("accepted") and r.get("op_index", -1) >= 0)
        rejected = sum(1 for r in receipts if not r.get("accepted"))
        self.stats["ops_accepted"] += accepted
        self.stats["ops_rejected"] += rejected
        self._note_ledger_size()
        self._note_settings()

    def _on_agent_end(self, event: dict) -> None:
        # 结论摘要：优先 agent_end 消息里的最后一条 assistant 文本，兜底本流内
        # 最近一条 assistant 文本；截断上限与注入侧一致。
        text = agent_end_last_assistant_text(event) or self._last_assistant
        if not text.strip():
            return
        try:
            self.store.record_session(session_id=self._session_id or "(unknown)", conclusion=text[:SESSION_SUMMARY_CHARS])
        except Exception:
            self.stats["store_failures"] += 1
            LOG.exception("ledger session summary failed session=%s", self._session_id)
            self._note_settings()
            return
        self.stats["session_summaries"] += 1
        self._note_ledger_size()
        self._note_settings()

    def _note_settings(self) -> None:
        if self.settings is None:
            return
        # 推送自上次以来的增量：settings 端纯累加即可正确聚合多 watch 实例。
        current = {key: value for key, value in self.stats.items() if isinstance(value, (int, float))}
        delta = {key: value - self._pushed.get(key, 0) for key, value in current.items()
                 if value > self._pushed.get(key, 0)}
        if not delta:
            return
        self._pushed = dict(current)
        delta["session_id"] = self._session_id
        try:
            self.settings.note_watch_delta(delta)
        except Exception:
            LOG.exception("ledger observation relay failed")

    def _note_ledger_size(self) -> None:
        size = getattr(self.store, "last_write_bytes", 0)
        if size > 0:
            self.stats["ledger_bytes_last"] = size
            self.stats["ledger_bytes_max"] = max(self.stats["ledger_bytes_max"], size)


def _message_text(message: dict) -> str:
    content = message.get("content")
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        # agent_end 事件顶层带 messages 列表时由调用方处理；这里只处理单消息。
        return ""
    parts: list[str] = []
    for item in content:
        if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str):
            parts.append(item["text"])
    return "\n".join(parts)


def agent_end_last_assistant_text(event: dict) -> str:
    """agent_end 事件携带 messages 列表时取最后一条 assistant 文本。"""
    messages = event.get("messages")
    if not isinstance(messages, list):
        return ""
    for message in reversed(messages):
        if isinstance(message, dict) and message.get("role") == "assistant":
            return _message_text(message)
    return ""
