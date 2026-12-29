"""台账共享文件的原子存储。

单写者模型：同一次 run 内只有 dispatcher 进程写台账（所有 watch 经由本进程
的 store 实例）。锁按文件路径注册在模块级——run 内每个 worker 任务各持有
独立 store 实例，实例级锁锁不住并发 turn 边界，必须共享同一把 per-path 锁，
否则「读-改-写」交错会静默丢更新。落盘走「临时文件 + 原子 rename」，读者
（模型、下一 session 注入）要么看到完整旧版要么看到完整新版。

损坏策略：读到不合法文档时把原文件隔离为 *.corrupt-<ns> 并从空台账重建，
重建事件写进 parser_receipts（reason=ledger_corrupt_reset），分析侧可见。
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Protocol

from cairn.dispatcher.ledger.document import (
    LedgerCorruptError,
    apply_update,
    new_document,
    record_session_summary,
    validate_document,
)

_PATH_LOCKS: dict[str, threading.Lock] = {}
_PATH_LOCKS_GUARD = threading.Lock()


def path_lock(key: str) -> threading.Lock:
    """同一路径的所有 store 实例共享一把锁（进程内串行化读-改-写）。"""
    with _PATH_LOCKS_GUARD:
        lock = _PATH_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _PATH_LOCKS[key] = lock
        return lock


def encode_document(document: dict) -> bytes:
    text = json.dumps(document, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
    return (text + "\n").encode("utf-8")


class LedgerStore(Protocol):
    path: str

    def load(self) -> dict: ...

    def submit(self, payload: object, session_id: str | None = None, *,
               v4lite_gate: str | None = None, closure_obligations: bool = True) -> tuple[dict, list[dict]]:
        """应用一个更新载荷并原子落盘；返回（提交后的文档, 回执）。"""

    def replace_document(self, document: dict) -> None:
        """原子写回运行时文档。不经过 apply_update，不增加 revision。"""

    def record_session(self, *, session_id: str, conclusion: str) -> dict: ...


class FileLedger:
    """本地文件后端（local 执行模式与测试）。"""

    def __init__(self, path: Path, *, task_id: str):
        self.path = str(path)
        self._path = Path(path)
        self._task_id = task_id
        self.last_write_bytes = 0
        self._lock = path_lock(f"file:{self._path.resolve()}")

    def load(self) -> dict:
        with self._lock:
            return self._load_locked()

    def _load_locked(self) -> dict:
        try:
            raw = self._path.read_bytes()
        except FileNotFoundError:
            document = new_document(self._task_id)
            self._write_locked(document)
            return document
        if not raw.strip():
            return new_document(self._task_id)
        try:
            document = validate_document(json.loads(raw.decode("utf-8")))
        except (ValueError, UnicodeError) as exc:
            return self._quarantine_locked(raw, exc)
        return document

    def _quarantine_locked(self, raw: bytes, cause: Exception) -> dict:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        quarantine = self._path.with_name(f"{self._path.name}.corrupt-{time.time_ns()}")
        if self._path.exists():
            os.replace(self._path, quarantine)
        document = new_document(self._task_id)
        document["parser_receipts"] = [{
            "update_id": "", "op_index": -1, "op": "ledger_reset", "accepted": True,
            "received_ns": time.time_ns(), "reason": "ledger_corrupt_reset",
            "detail": f"{type(cause).__name__}: {cause}", "quarantine": quarantine.name,
        }]
        self._write_locked(document)
        return document

    def _write_locked(self, document: dict) -> int:
        payload = encode_document(document)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self._path.with_name(f".{self._path.name}.new-{threading.get_ident()}")
        with temporary.open("wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, self._path)
        self.last_write_bytes = len(payload)
        return len(payload)

    def submit(self, payload: object, session_id: str | None = None, *,
               v4lite_gate: str | None = None, closure_obligations: bool = True) -> tuple[dict, list[dict]]:
        now_ns = time.time_ns()
        with self._lock:
            document = self._load_locked()
            next_document, receipts = apply_update(
                document, payload, now_ns=now_ns, session_id=session_id, v4lite_gate=v4lite_gate,
                closure_obligations=closure_obligations,
            )
            self._write_locked(next_document)
            return next_document, receipts

    def replace_document(self, document: dict) -> None:
        with self._lock:
            self._write_locked(validate_document(document))

    def record_session(self, *, session_id: str, conclusion: str) -> dict:
        with self._lock:
            document = self._load_locked()
            next_document = record_session_summary(document, session_id=session_id,
                                                   conclusion=conclusion, now_ns=time.time_ns())
            self._write_locked(next_document)
            return next_document


class ContainerLedger:
    """worker 容器内的工作区文件后端（container 执行模式，正式 B1 路径）。"""

    def __init__(self, manager, container_name: str, path: str, *, task_id: str):
        self.manager = manager
        self.container_name = container_name
        self.path = path
        self._task_id = task_id
        self.last_write_bytes = 0
        self._lock = path_lock(f"container:{container_name}:{path}")

    def _read_bytes(self) -> bytes:
        return self.manager.read_bytes(self.container_name, self.path)

    def load(self) -> dict:
        with self._lock:
            return self._load_locked()

    def _load_locked(self) -> dict:
        raw = self._read_bytes()
        if not raw.strip():
            document = new_document(self._task_id)
            self._write_locked(document)
            return document
        try:
            document = validate_document(json.loads(raw.decode("utf-8")))
        except (ValueError, UnicodeError) as exc:
            return self._quarantine_locked(raw, exc)
        return document

    def _quarantine_locked(self, raw: bytes, cause: Exception) -> dict:
        quarantine = f"{self.path}.corrupt-{time.time_ns()}"
        try:
            self.manager.move_file(self.container_name, self.path, quarantine)
        except Exception:
            quarantine = "(move failed; overwritten)"
        document = new_document(self._task_id)
        document["parser_receipts"] = [{
            "update_id": "", "op_index": -1, "op": "ledger_reset", "accepted": True,
            "received_ns": time.time_ns(), "reason": "ledger_corrupt_reset",
            "detail": f"{type(cause).__name__}: {cause}", "quarantine": quarantine,
        }]
        self._write_locked(document)
        return document

    def _write_locked(self, document: dict) -> int:
        payload = encode_document(document)
        self.manager.replace_file(self.container_name, self.path, payload.decode("utf-8"))
        self.last_write_bytes = len(payload)
        return len(payload)

    def submit(self, payload: object, session_id: str | None = None, *,
               v4lite_gate: str | None = None, closure_obligations: bool = True) -> tuple[dict, list[dict]]:
        now_ns = time.time_ns()
        with self._lock:
            document = self._load_locked()
            next_document, receipts = apply_update(
                document, payload, now_ns=now_ns, session_id=session_id, v4lite_gate=v4lite_gate,
                closure_obligations=closure_obligations,
            )
            self._write_locked(next_document)
            return next_document, receipts

    def replace_document(self, document: dict) -> None:
        with self._lock:
            self._write_locked(validate_document(document))

    def record_session(self, *, session_id: str, conclusion: str) -> dict:
        with self._lock:
            document = self._load_locked()
            next_document = record_session_summary(document, session_id=session_id,
                                                   conclusion=conclusion, now_ns=time.time_ns())
            self._write_locked(next_document)
            return next_document
