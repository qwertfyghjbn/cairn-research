"""台账共享文件的原子存储。

单一写者模型：同一次 run 内只有 dispatcher 进程写台账（watch 全部经由
dispatcher 内的 store），进程内并发由锁串行化。落盘走「临时文件 + 原子
rename」，读者（模型、下一 session 注入）要么看到完整旧版要么看到完整新版。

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


def encode_document(document: dict) -> bytes:
    text = json.dumps(document, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
    return (text + "\n").encode("utf-8")


class LedgerStore(Protocol):
    path: str

    def load(self) -> dict: ...

    def submit(self, payload: object) -> tuple[dict, list[dict]]:
        """应用一个更新载荷并原子落盘；返回（提交后的文档, 回执）。"""

    def record_session(self, *, session_id: str, conclusion: str) -> dict: ...


class FileLedger:
    """本地文件后端（local 执行模式与测试）。"""

    def __init__(self, path: Path, *, task_id: str):
        self.path = str(path)
        self._path = Path(path)
        self._task_id = task_id
        self.last_write_bytes = 0
        self._lock = threading.Lock()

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

    def submit(self, payload: object) -> tuple[dict, list[dict]]:
        now_ns = time.time_ns()
        with self._lock:
            document = self._load_locked()
            next_document, receipts = apply_update(document, payload, now_ns=now_ns)
            self._write_locked(next_document)
            return next_document, receipts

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
        self._lock = threading.Lock()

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

    def submit(self, payload: object) -> tuple[dict, list[dict]]:
        now_ns = time.time_ns()
        with self._lock:
            document = self._load_locked()
            next_document, receipts = apply_update(document, payload, now_ns=now_ns)
            self._write_locked(next_document)
            return next_document, receipts

    def record_session(self, *, session_id: str, conclusion: str) -> dict:
        with self._lock:
            document = self._load_locked()
            next_document = record_session_summary(document, session_id=session_id,
                                                   conclusion=conclusion, now_ns=time.time_ns())
            self._write_locked(next_document)
            return next_document
