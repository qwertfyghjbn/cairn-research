"""运行协议的确定性字节写入工具，仅依赖 Python 标准库。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import atexit
import hashlib
import json
import math
import os
from pathlib import Path
import tempfile
import threading
import time
from typing import Any


@dataclass(frozen=True)
class FileIntegrity:
    """原始字节长度和 SHA-256，来自写入 payload 或显式文件读回。"""

    size_bytes: int
    sha256: str


def measure_file(path: Path) -> FileIntegrity:
    """读取实际落盘字节，不解码、不转换换行。"""
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            size += len(chunk)
            digest.update(chunk)
    return FileIntegrity(size, digest.hexdigest())


def encode_json_line(record: Mapping[str, Any]) -> bytes:
    """生成无 BOM 的 UTF-8 JSON 行，以单个 LF 结束。"""
    text = json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return (text + "\n").encode("utf-8")


def append_jsonl(path: Path, record: Mapping[str, Any]) -> None:
    """低频持久检查点（恢复所有权 journal）；高频日志使用 AppendJsonlWriter。"""
    payload = encode_json_line(record)
    with path.open("ab", buffering=0) as handle:
        if handle.write(payload) != len(payload):
            raise OSError("JSONL 追加未写入完整事件行")
        os.fsync(handle.fileno())


@dataclass(frozen=True)
class AppendPolicy:
    flush_events: int = 256
    flush_seconds: float = 1.0
    fsync_events: int = 4096
    fsync_seconds: float = 5.0
    buffer_bytes: int = 64 * 1024

    def __post_init__(self):
        if (min(self.flush_events, self.fsync_events, self.buffer_bytes) <= 0
                or min(self.flush_seconds, self.fsync_seconds) <= 0
                or not all(math.isfinite(value) for value in (self.flush_seconds, self.fsync_seconds))):
            raise ValueError("append policy 参数必须为正数")

    @classmethod
    def from_environment(cls):
        return cls(flush_events=int(os.environ.get("CAIRN_FLUSH_EVENTS", "256")),
                   flush_seconds=float(os.environ.get("CAIRN_FLUSH_SECONDS", "1")),
                   fsync_events=int(os.environ.get("CAIRN_FSYNC_EVENTS", "4096")),
                   fsync_seconds=float(os.environ.get("CAIRN_FSYNC_SECONDS", "5")))


class AppendJsonlWriter:
    """进程内单文件长期 writer。锁保持整行和顺序；后台定时处理闲置缓冲。"""
    def __init__(self, path: Path, policy: AppendPolicy | None = None, *, exclusive=True, on_error=None):
        self.policy = policy or AppendPolicy.from_environment()
        self.path, self.on_error = path, on_error
        self._handle = path.open("xb" if exclusive else "ab", buffering=self.policy.buffer_bytes)
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._closed = False
        self._error = None
        self._dirty = self._unsynced = 0
        self._last_flush = self._last_sync = time.monotonic()
        self._digest = hashlib.sha256()
        self.count = self.size_bytes = self.flush_count = self.fsync_count = 0
        self._thread = threading.Thread(target=self._periodic, name="cairn-append-flush", daemon=True)
        self._thread.start()
        atexit.register(self._exit_close)

    def _exit_close(self):
        try:
            self.close()
        except OSError:
            pass  # 调用方正常收尾须显式 close 并处理异常。

    def _check(self):
        if self._error:
            raise OSError("append writer 已失败") from self._error
        if self._closed:
            raise ValueError("append writer 已关闭")

    def _failed(self, exc):
        self._error = exc
        if self.on_error:
            self.on_error(exc)

    def append(self, record: Mapping[str, Any]):
        self._append_payload(encode_json_line(record))

    def _append_payload(self, payload: bytes):
        with self._lock:
            self._check()
            try:
                if self._handle.write(payload) != len(payload):
                    raise OSError("JSONL 追加未写入完整事件行")
                self._digest.update(payload)
                self.count += 1
                self.size_bytes += len(payload)
                self._dirty += 1
                self._unsynced += 1
                if self._unsynced >= self.policy.fsync_events:
                    self._flush(sync=True)
                elif self._dirty >= self.policy.flush_events:
                    self._flush(sync=False)
            except OSError as exc:
                self._failed(exc)
                raise

    def _flush(self, *, sync):
        self._handle.flush()
        self.flush_count += 1
        self._dirty = 0
        self._last_flush = time.monotonic()
        if sync:
            os.fsync(self._handle.fileno())
            self.fsync_count += 1
            self._unsynced = 0
            self._last_sync = self._last_flush

    def flush(self, *, sync=False):
        with self._lock:
            self._check()
            try:
                self._flush(sync=sync)
            except OSError as exc:
                self._failed(exc)
                raise

    def _periodic(self):
        interval = min(self.policy.flush_seconds, self.policy.fsync_seconds)
        while not self._stop.wait(interval):
            with self._lock:
                if self._error or self._closed:
                    return
                now = time.monotonic()
                try:
                    if self._unsynced and now - self._last_sync >= self.policy.fsync_seconds:
                        self._flush(sync=True)
                    elif self._dirty and now - self._last_flush >= self.policy.flush_seconds:
                        self._flush(sync=False)
                except OSError as exc:
                    self._failed(exc)
                    return

    @property
    def closed(self):
        return self._closed

    @property
    def sha256(self):
        with self._lock:
            return self._digest.hexdigest()

    def close(self):
        self._stop.set()
        self._thread.join()
        with self._lock:
            if self._closed:
                if self._error:
                    raise OSError("append writer 已失败") from self._error
                return
            try:
                self._flush(sync=True)
                if self._error:
                    raise OSError("append writer 已失败") from self._error
            except OSError as exc:
                self._failed(exc)
                raise
            finally:
                self._handle.close()
                self._closed = True
                atexit.unregister(self._exit_close)

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()


class AppendBytesWriter(AppendJsonlWriter):
    """同一会话的原始证据片段，复用长期 writer 的 flush/checkpoint 生命周期。"""
    def append(self, payload: bytes):
        self._append_payload(payload)


def read_artifact_bytes(run_dir: Path, record: Mapping[str, Any]) -> bytes:
    """离线读取独立 artifact 或聚合流中的精确 byte extent。"""
    relative = Path(record["relative_path"])
    target = (run_dir / relative).resolve()
    if not target.is_relative_to(run_dir.resolve() / "artifacts"):
        raise ValueError("artifact 路径越界")
    with target.open("rb") as handle:
        if "offset" not in record:
            return handle.read()
        handle.seek(record["offset"])
        payload = handle.read(record["length"])
        if len(payload) != record["length"]:
            raise OSError("artifact extent 不完整")
        return payload


def write_json_atomic(path: Path, value: Any) -> None:
    """写入 UTF-8/LF 临时文件，fsync 后原子替换；不得用于改写已发布 run。"""
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
    payload = (text + "\n").encode("utf-8")
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    temporary_path = Path(temporary)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, path)
    finally:
        temporary_path.unlink(missing_ok=True)


def write_artifact_bytes(path: Path, payload: bytes) -> FileIntegrity:
    """新建 artifact，写入时计算 hash；保留原始字节，拒绝覆盖与不完整写入。"""
    with path.open("xb") as handle:
        if handle.write(payload) != len(payload):
            raise OSError("artifact 未写入完整字节")
        handle.flush()
        os.fsync(handle.fileno())
    return FileIntegrity(size_bytes=len(payload), sha256=hashlib.sha256(payload).hexdigest())
