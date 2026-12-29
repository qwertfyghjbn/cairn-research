"""turn 边界台账 watch：喂 stdout 事件流，在 assistant 消息结束时提交 ledger 块。

与 RecoveryWatch 同一挂接协议（feed_text / failure），因此 run_worker_process
无需区分。区别：台账路径永不主动杀 session——解析/落盘异常只计数并记录
（stats.store_failures），由分析与 manifest 侧决定 run 有效性。
"""

from __future__ import annotations

import json
import logging
import threading
import time

from cairn.dispatcher.collaboration.phase import reason_ledger_commits
from cairn.dispatcher.ledger.propagate import hub_for, ledger_update, replace_under_gate
from cairn.dispatcher.tasks.intent_review import record_review_event
from cairn.dispatcher.ledger.updates import iter_ledger_payloads, iter_ledger_update_calls, scope_update_payload
from cairn.dispatcher.ledger.v4lite import finish_closure, record_invocation, set_gate

LOG = logging.getLogger(__name__)


class LedgerWatch:
    def __init__(self, store, settings=None, worker_id: str | None = None, *,
                 phase_epoch: int | None = None, writer_role: str = "explore"):
        self.store = store
        self.settings = settings  # 共享观测通道（dispatcher 进程内单例 settings）
        self.worker_id = worker_id
        self.phase_epoch = phase_epoch
        self.writer_role = writer_role
        self._held_payloads: list[dict] = []
        self.notices: list[dict] = []
        self.failure = None  # 协议占位：台账永不注入 session 失败
        self._lock = threading.Lock()
        self._buffer = ""
        self._session_id = None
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
            # Ledger 失败的可观测口径：malformed_block 是围栏/JSON 结构失败，
            # payload_rejections 还包含 duplicate_update_id 等载荷级拒绝。
            # 两者都不改变任务成功状态，但必须进入 manifest 的 watch_totals。
            "malformed_blocks": 0,
            "payload_rejections": 0,
            # 模型可见传播：pi 扩展经 steer 队列送进下一次模型请求的通知条数，
            # 以及模型主动调用 ledger_read_changes 的次数。与 self.notices
            # （Cairn 侧边界增量，模型不一定看见）是两个口径。
            "model_visible_steers": 0,
            "ledger_tool_pulls": 0,
            # 裁定尝试次数，不是独立义务数：同一条 closure 会被多个并发 watch
            # 在不同 session 里反复裁定，跨 session 求和会把它数成多条义务。
            # 义务结果按唯一 closure_id 统计，见 v4lite.closure_outcomes。
            "closure_judgment_attempts": 0,
            "closure_incomplete_judgments": 0,
            "closure_complete_judgments": 0,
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
            if isinstance(message, dict):
                if message.get("role") == "assistant":
                    self._on_assistant_turn(message)
                elif message.get("role") == "custom" and message.get("customType") == "ledger_notice":
                    # pi 扩展 steer 进来的台账通知：已送进下一次模型请求，
                    # 属于模型可见口径（Cairn 内部 notices 是另一个口径）。
                    self.stats["model_visible_steers"] += 1
            return
        if event.get("type") == "tool_execution_end":
            if event.get("toolName") == "ledger_read_changes":
                self.stats["ledger_tool_pulls"] += 1
            return
        if event.get("type") == "agent_end":
            self._on_agent_end(event)

    def _on_assistant_turn(self, message: dict) -> None:
        text = _message_text(message)
        self.stats["assistant_turns"] += 1
        gate = _v4_gate(self.settings)
        obligations = _closure_obligations(self.settings)
        open_before = self._open_closures() if gate != "off" and obligations else set()
        # 先取他人已经写入、本 Worker 还没见过的版本，再提交本回合自己的更新。
        self._take_notice()
        payloads = []
        for _index, payload, raw in iter_ledger_payloads(text):
            if payload is None:
                payloads.append({"update_id": "", "ops": [], "malformed_block": raw[:500]})
            else:
                payloads.append(payload)
        payloads.extend(iter_ledger_update_calls(message))
        self.stats["blocks_submitted"] += len(payloads)
        if self.writer_role == "reason":
            self._held_payloads.extend(payloads)
            return
        receipts: list[dict] = []
        try:
            for payload in payloads:
                payload = scope_update_payload(payload, self._session_id)
                summary = ledger_update(
                    self.store, payload, worker_id=self.worker_id, session_id=self._session_id,
                    phase_epoch=self.phase_epoch, role=self.writer_role, v4lite_gate=gate,
                    closure_obligations=obligations,
                )
                if summary.get("reason") in {"phase_closed", "stale_phase_epoch", "role_denied", "snapshot_mismatch"}:
                    record_review_event(
                        "ledger_write_rejected",
                        worker_id=self.worker_id,
                        session_id=self._session_id,
                        reason=summary.get("reason"),
                        phase_epoch=self.phase_epoch,
                        ledger_revision=summary.get("revision"),
                    )
                if summary.get("reason") == "store_failure":
                    self.stats["store_failures"] += 1
                    continue
                payload_receipts = _receipts_from_summary(summary)
                rejected_payload = [
                    row for row in payload_receipts
                    if row.get("op") == "payload" and not row.get("accepted")
                ]
                if rejected_payload:
                    reason = rejected_payload[0].get("reason") or "payload_rejected"
                    self.stats["payload_rejections"] += 1
                    if reason == "malformed_payload":
                        self.stats["malformed_blocks"] += 1
                    LOG.warning(
                        "ledger payload rejected session=%s worker=%s reason=%s update_id=%s",
                        self._session_id,
                        self.worker_id,
                        reason,
                        payload.get("update_id") or "(malformed)",
                    )
                    record_review_event(
                        "ledger_payload_rejected",
                        worker_id=self.worker_id,
                        session_id=self._session_id,
                        reason=reason,
                        update_id=payload.get("update_id") or "",
                    )
                receipts.extend(payload_receipts)
        except Exception:
            # 提交链路（容器写、JSON 编码）失败：计数记录，不杀 session。
            self.stats["store_failures"] += 1
            LOG.exception("ledger submit failed session=%s", self._session_id)
            self._note_settings()
            return
        accepted = sum(1 for row in receipts if row.get("accepted") and row.get("op_index", -1) >= 0)
        rejected = sum(1 for row in receipts if not row.get("accepted"))
        self.stats["ops_accepted"] += accepted
        self.stats["ops_rejected"] += rejected
        if accepted:
            revision = None
            try:
                document = self.store.load()
                if isinstance(document, dict) and isinstance(document.get("revision"), int):
                    revision = document["revision"]
            except Exception:
                revision = None
            record_review_event(
                "ledger_commit",
                session=self._session_id,
                accepted=accepted,
                ledger_revision=revision,
                phase_epoch=self.phase_epoch,
                worker_id=self.worker_id,
            )
        if gate != "off" and obligations:
            self._judge_closures(text, open_before, gate)
        self._note_ledger_size()
        self._note_settings()

    def _open_closures(self) -> set[str]:
        try:
            document = self.store.load()
        except Exception:
            LOG.exception("ledger load before closure failed session=%s", self._session_id)
            self.stats["store_failures"] += 1
            return set()
        return {
            key for key, row in (document.get("obligations") or {}).items()
            if isinstance(row, dict) and row.get("status") == "open"
        }

    def _judge_closures(self, reply: str, open_before: set[str], gate: str) -> None:
        """只裁定本回合开始前已经开放的义务。本回合刚生成的留给下一次注入。"""
        try:
            document = self.store.load()
            set_gate(document, gate)
        except Exception:
            LOG.exception("ledger reload for closure failed session=%s", self._session_id)
            self.stats["store_failures"] += 1
            return
        judged = []
        now_ns = time.time_ns()
        prompt_seq = int((document.get("v4lite") or {}).get("prompt_seq") or 0)
        for closure_id, row in list((document.get("obligations") or {}).items()):
            if closure_id not in open_before or not isinstance(row, dict) or row.get("status") != "open":
                continue
            if row.get("shown_prompt") != prompt_seq:
                continue
            pending_now = [target["ref"] for target in row.get("targets") or [] if target.get("state") == "pending"]
            already = row.get("judged_prompt") == prompt_seq
            if already and pending_now == list(row.get("judged_pending") or []):
                continue
            try:
                result = finish_closure(
                    document, closure_id, reply, now_ns=now_ns, count_retry=not already,
                )
            except Exception:
                LOG.exception("closure finish failed session=%s closure=%s", self._session_id, closure_id)
                self.stats["store_failures"] += 1
                continue
            self.stats["closure_judgment_attempts"] += 1
            if result.get("complete"):
                self.stats["closure_complete_judgments"] += 1
            else:
                self.stats["closure_incomplete_judgments"] += 1
            row["judged_prompt"] = prompt_seq
            row["judged_pending"] = list(result.get("pending") or [])
            judged.append({
                "closure_id": closure_id,
                "complete": bool(result.get("complete")),
                "blocking": bool(result.get("blocking")),
                "pending": list(result.get("pending") or []),
                "outcome": row.get("status"),
                "retry_count": int(row.get("retry_count") or 0),
                "prompt_seq": prompt_seq,
                "rejudged_same_prompt": already,
            })
            record_invocation(document, closure_id)
        if not judged:
            return
        rejected = None
        try:
            rejected = replace_under_gate(
                self.store, document, self.phase_epoch, role=self.writer_role,
            )
        except Exception:
            LOG.exception("closure judgment write failed session=%s", self._session_id)
            self.stats["store_failures"] += 1
            rejected = "exception"
        if rejected:
            record_review_event(
                "ledger_write_rejected",
                worker_id=self.worker_id,
                session_id=self._session_id,
                reason=rejected,
                phase_epoch=self.phase_epoch,
                path="replace_document",
            )
        self._note_judgments(judged, rejected)

    def _note_judgments(self, judged: list[dict], rejected: str | None) -> None:
        """裁定记录只走 append-only 观测通道。

        文档里的 judged_prompt / last_judgment 会被另一个 watch 基于旧快照的整篇
        replace_document 覆盖，写被拒时更是整批丢失；观测通道不受影响，所以
        历史裁定次数和独立义务数可以分开核对。
        """
        if self.settings is None:
            return
        for row in judged:
            try:
                self.settings.note_closure_judgment({
                    **row, "session_id": self._session_id,
                    "worker_id": self.worker_id, "write_rejected": rejected,
                })
            except Exception:
                LOG.exception("closure judgment relay failed closure=%s", row.get("closure_id"))

    def settle_reason_writes(self, *, contract_valid: bool) -> dict:
        """规划结果出来之后才决定 Reason 有没有台账写入。无效契约整批丢弃。"""
        held = list(self._held_payloads)
        self._held_payloads = []
        chosen = reason_ledger_commits(held, contract_valid=contract_valid, allow_ledger=False)
        applied = 0
        for payload in chosen:
            summary = ledger_update(
                self.store, payload, worker_id=self.worker_id, session_id=self._session_id,
                phase_epoch=self.phase_epoch, role=self.writer_role,
                v4lite_gate=_v4_gate(self.settings),
                closure_obligations=_closure_obligations(self.settings),
            )
            applied += int(summary.get("accepted") or 0)
        if held and not chosen:
            record_review_event(
                "ledger_write_withheld",
                worker_id=self.worker_id,
                session_id=self._session_id,
                reason="contract_invalid" if not contract_valid else "role_readonly",
                held=len(held),
                applied=applied,
            )
        return {"held": len(held), "applied": applied, "discarded": len(held) - len(chosen)}

    def _take_notice(self) -> None:
        if self.worker_id is None:
            return
        try:
            notice = hub_for(self.store).boundary(self.worker_id)
        except Exception:
            # 通知只是可选的增量：读失败时不推进 boundary，下一回合自然重试。
            # 不吞掉整回合，否则同一条消息里的台账围栏也不会被提交。
            LOG.exception("ledger notice read failed session=%s", self._session_id)
            self.stats["store_failures"] += 1
            return
        if notice is not None:
            self.notices.append(notice)

    def _on_agent_end(self, _event: dict) -> None:
        """session 结束不复制 assistant 原文。结构化更新已在 message_end 提交。"""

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


def _v4_gate(settings) -> str:
    gate = getattr(settings, "v4lite_gate", "off") if settings is not None else "off"
    return gate if gate in ("shadow", "enforce") else "off"


def _closure_obligations(settings) -> bool:
    if settings is None:
        return True
    return bool(getattr(settings, "closure_obligations", True))


def _receipts_from_summary(summary: dict) -> list[dict]:
    receipts = summary.get("receipts")
    if not isinstance(receipts, list):
        return []
    rows = []
    for item in receipts:
        if not isinstance(item, dict):
            continue
        rows.append({"accepted": item.get("accepted"), "op": item.get("op"),
                     "op_index": item.get("op_index", 0), "reason": item.get("reason")})
    return rows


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
