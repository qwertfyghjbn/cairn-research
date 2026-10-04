"""代理单写入者审计；秘密不进入公开证据，失败关闭新请求准入。"""

import threading
import time
import json
from datetime import datetime, timezone
from pathlib import Path

from experiments.protocol.io import AppendJsonlWriter, write_artifact_bytes


class ProxyAudit:
    def __init__(self, directory: Path, *, secrets=()):
        self.directory = directory
        directory.mkdir(parents=True, exist_ok=False)
        self.secrets = tuple(encoding for value in secrets if value for encoding in
                             (value.encode(), json.dumps(value, ensure_ascii=False)[1:-1].encode()))
        self.lock = threading.Lock()
        self.sequence = 0
        self.failed = False
        self.writer = AppendJsonlWriter(directory / "requests.jsonl", on_error=self._failed)

    def _failed(self, _exc):
        self.failed = True

    def close(self):
        self.writer.close()

    def flush(self):
        self.writer.flush()

    def safe_bytes(self, payload):
        for secret in self.secrets:
            payload = payload.replace(secret, b"[REDACTED]")
        return payload

    def emit(self, kind, **payload):
        import json
        with self.lock:
            try:
                self.sequence += 1
                row = {"sequence": self.sequence, "kind": kind, "monotonic_ns": time.monotonic_ns(),
                       "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"), **payload}
                # 整个记录也脱敏，防止 provider 错误体回显凭据。
                row = json.loads(self.safe_bytes(json.dumps(row, ensure_ascii=False).encode()))
                self.writer.append(row)
            except Exception:
                self.failed = True
                raise

    def artifact(self, name, payload):
        with self.lock:
            try:
                if Path(name).name != name or not name or name in (".", "..") or "\\" in name or ":" in name:
                    raise ValueError("非法代理 artifact 名称")
                measured = write_artifact_bytes(self.directory / name, self.safe_bytes(payload))
                return {"path": name, "size_bytes": measured.size_bytes, "sha256": measured.sha256,
                        "secret_redaction": True}
            except Exception:
                self.failed = True
                raise
