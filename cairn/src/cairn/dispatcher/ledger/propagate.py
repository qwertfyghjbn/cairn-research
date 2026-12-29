"""运行中的增量传播。

Pi session 的工具循环在 worker 进程内部，stdin 关闭，Cairn 不能把文本插进
已经发出的模型请求或工具结果。因此这里不改 session driver。

已运行的 Worker 在下一次安全边界取得轻量通知：测试与 watch 的 message_end
都调用 boundary。通知只含 revision 与变更索引，不含整份台账。详情由
ledger_read_changes 按需读取。通知是参考信息，不改写工具结果，也不要求
Worker 改变路线。
"""

from __future__ import annotations

import threading

_HUBS: dict[str, "LedgerHub"] = {}
_HUBS_GUARD = threading.Lock()

# pi 扩展 steer 通知的固定前缀；watch 用它从 queue_update 事件里识别
# "真正进入下一次模型请求"的台账通知，与 Cairn 侧内部 notices 区分口径。
NOTICE_MARKER = "[ledger notice, reference only]"

# 只读扩展的接线常量（driver argv、watch 安装与扩展 TS 共用同一约定）。
PI_EXTENSION_ENV = "CAIRN_PI_EXTENSION"
LEDGER_PATH_ENV_VAR = "CAIRN_LEDGER_PATH"
LEDGER_READ_CHANGES_TOOL = "ledger_read_changes"


def hub_for(store) -> "LedgerHub":
    """同一台账路径共享已见版本，避免每个 store 实例各记一套游标。"""
    with _HUBS_GUARD:
        hub = _HUBS.get(store.path)
        if hub is None:
            hub = LedgerHub(store)
            _HUBS[store.path] = hub
        return hub


class LedgerHub:
    def __init__(self, store):
        self.store = store
        self.path = store.path
        self._seen: dict[str, int] = {}
        self._lock = threading.Lock()

    def apply(self, store, payload, *, worker_id: str | None = None,
              session_id: str | None = None, v4lite_gate: str | None = None,
              closure_obligations: bool = True) -> dict:
        try:
            if session_id:
                document, receipts = store.submit(
                    payload, session_id=session_id, v4lite_gate=v4lite_gate,
                    closure_obligations=closure_obligations,
                )
            else:
                document, receipts = store.submit(
                    payload, v4lite_gate=v4lite_gate, closure_obligations=closure_obligations,
                )
        except Exception as exc:
            return {"ok": False, "reason": "store_failure", "detail": type(exc).__name__,
                    "accepted": 0, "rejected": 0, "receipts": []}
        accepted = any(row.get("accepted") and int(row.get("op_index", -1)) >= 0 for row in receipts)
        rejected = any(not row.get("accepted") for row in receipts)
        # 整包都收下才把写作者标成已见。有一条被拒时游标停在原处，
        # 下一次 ledger_read_changes 仍能读到别人刚写过的 revision。
        if worker_id is not None and accepted and not rejected:
            self.note_writer(worker_id, int(document.get("revision") or 0))
        return _summary(receipts)

    def note_writer(self, worker_id: str, revision: int) -> None:
        with self._lock:
            self._seen[worker_id] = max(self._seen.get(worker_id, 0), revision)

    def acknowledge(self, worker_id: str, revision: int) -> None:
        """全量注入之后把该 Worker 标成已见，避免把刚注入的版本再通知一次。"""
        self.note_writer(worker_id, revision)

    def boundary(self, worker_id: str) -> dict | None:
        """下一次安全边界：没有新版本时返回 None，不产生重复通知。"""
        document = self.store.load()
        revision = int(document.get("revision") or 0)
        with self._lock:
            seen = self._seen.get(worker_id, 0)
            if revision <= seen:
                return None
            notice = _notice(document, seen, revision)
            self._seen[worker_id] = revision
        return notice

    def read_changes(self, worker_id: str, since: int | None = None) -> dict:
        document = self.store.load()
        revision = int(document.get("revision") or 0)
        with self._lock:
            cursor = self._seen.get(worker_id, 0) if since is None else since
            notice = _notice(document, cursor, revision)
            if since is None:
                self._seen[worker_id] = revision
        identifiers = []
        for change in notice["changes"]:
            hypothesis_id = change.get("hypothesis_id")
            if isinstance(hypothesis_id, str) and hypothesis_id not in identifiers:
                identifiers.append(hypothesis_id)
        hypotheses = document.get("hypotheses") or {}
        notice["hypotheses"] = {key: hypotheses[key] for key in identifiers if key in hypotheses}
        return notice


def _rejected(store, reason: str) -> dict:
    document = store.load()
    return {
        "ok": False,
        "accepted": 0,
        "rejected": 1,
        "reason": reason,
        "revision": document.get("revision"),
        "receipts": [{"op": "ledger_update", "accepted": False, "reason": reason, "op_index": -1}],
    }


def replace_under_gate(store, document: dict, phase_epoch: int | None, *,
                       role: str = "explore", base_revision: int | None = None) -> str | None:
    """整篇替换与围栏提交共用角色门。Reason 只读；维护写入必须基于冻结快照。"""
    if role == "reason":
        return "role_denied"
    gate = getattr(hub_for(store), "gate", None)
    if gate is None:
        if role == "planner":
            return "role_denied"
        store.replace_document(document)
        return None
    reason = gate.admit_write(phase_epoch, role=role, base_revision=base_revision)
    if reason:
        return reason
    try:
        if role == "planner" and store.load().get("revision") != base_revision:
            return "snapshot_mismatch"
        store.replace_document(document)
    finally:
        gate.finish_write()
    return None


def ledger_update(store, payload, *, worker_id: str | None = None,
                  session_id: str | None = None, phase_epoch: int | None = None,
                  role: str = "explore", base_revision: int | None = None,
                  v4lite_gate: str | None = None, closure_obligations: bool = True) -> dict:
    """与围栏提交同一套 store.submit。拒绝写入回执，不抛给探索循环。

    epoch 只在 Explore 的 Worker 和 Drain 阶段核对。Reason 没有台账写权限。
    Planner 只在维护阶段提交，并且当前版本必须仍是冻结快照。
    """
    if role == "reason":
        return _rejected(store, "role_denied")
    hub = hub_for(store)
    gate = getattr(hub, "gate", None)
    if role == "planner" and gate is None:
        return _rejected(store, "role_denied")
    if gate is None:
        return hub.apply(
            store, payload, worker_id=worker_id, session_id=session_id, v4lite_gate=v4lite_gate,
            closure_obligations=closure_obligations,
        )
    reason = gate.admit_write(phase_epoch, role=role, base_revision=base_revision)
    if reason:
        return _rejected(store, reason)
    try:
        if role == "planner" and store.load().get("revision") != base_revision:
            return _rejected(store, "snapshot_mismatch")
        return hub.apply(
            store, payload, worker_id=worker_id, session_id=session_id, v4lite_gate=v4lite_gate,
            closure_obligations=closure_obligations,
        )
    finally:
        gate.finish_write()


def bind_phase(store, gate) -> None:
    hub_for(store).gate = gate


def ledger_read_changes(store, worker_id: str, since: int | None = None) -> dict:
    return hub_for(store).read_changes(worker_id, since)


def _summary(receipts: list[dict]) -> dict:
    accepted = [row for row in receipts if row.get("accepted") and row.get("op_index", -1) >= 0]
    rejected = [row for row in receipts if not row.get("accepted")]
    return {
        "ok": bool(accepted) and not rejected,
        "accepted": len(accepted),
        "rejected": len(rejected),
        "receipts": [_compact(row) for row in receipts],
    }


def _compact(row: dict) -> dict:
    compact = {"op": row.get("op"), "accepted": row.get("accepted"), "op_index": row.get("op_index")}
    for key in ("hypothesis_id", "attempt_id", "ref", "id"):
        if isinstance(row.get(key), str):
            compact[key] = row[key]
    if row.get("reason"):
        compact["reason"] = row["reason"]
    if row.get("detail"):
        compact["detail"] = row["detail"]
    return compact


def _notice(document: dict, seen: int, revision: int) -> dict:
    retained = list(document.get("changes") or [])
    changes = [dict(row) for row in retained if int(row.get("revision") or 0) > seen]
    notice = {
        "kind": "ledger_notice",
        "reference_only": True,
        # Cairn 进程里的 boundary 只是检测到增量。Pi session 的 stdin 已关闭，
        # 这里不能把文本送进模型；模型可见只发生在扩展 steer 或下一次 session 注入。
        "model_visibility": "not_model_visible",
        "revision": revision,
        "since": seen,
        "changes": changes,
    }
    oldest = min((int(row.get("revision") or 0) for row in retained), default=0)
    if revision > seen and (not changes or seen + 1 < oldest):
        notice["truncated"] = True
    return notice
