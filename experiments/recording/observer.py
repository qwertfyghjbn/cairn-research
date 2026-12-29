"""外部入口的透明侧录；侧录失败不改变原有返回值和异常语义。"""

import json
from pathlib import Path
import sys
import threading
import time
import uuid

from experiments.protocol.io import AppendJsonlWriter
from experiments.recording.writer import utc_now


class TraceSink:
    def __init__(self, path: Path, *, secrets=()):
        self.path = path
        self.lock = threading.Lock()
        self.secrets = secrets
        self.writer = AppendJsonlWriter(path, on_error=self.failed)

    def failed(self, exc):
        print(f"EXPERIMENT_TRACE_FAILURE: {type(exc).__name__}", file=sys.stderr, flush=True)
        try:
            self.path.with_suffix(".failed").touch()
        except OSError:
            pass

    def close(self):
        try:
            self.writer.close()
        except OSError as exc:
            self.failed(exc)

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()

    def emit(self, kind: str, **payload):
        try:
            with self.lock:
                raw = json.dumps({"kind": kind, "timestamp": utc_now(),
                                  "monotonic_ns": time.monotonic_ns(), **payload}, ensure_ascii=False)
                for value in self.secrets:
                    raw = raw.replace(json.dumps(value, ensure_ascii=False)[1:-1], "[REDACTED]")
                self.writer.append(json.loads(raw))
        except Exception as exc:
            # 业务继续执行；中央 supervisor 会将采集失败标记为 protocol_failure。
            self.failed(exc)


def observed_client(base, sink: TraceSink):
    original = base._request_json

    def request(method, path, json):
        result = original(method, path, json)
        sink.emit("api", method=method, path=path, request=json,
                  status_code=result.status_code, response=result.data)
        return result

    base._request_json = request
    return base


class ObservedProcess:
    def __init__(self, process, command, env, sink):
        self.process, self.sink = process, sink
        self.invocation = uuid.uuid4().hex
        self.worker_id = env.get("EXPERIMENT_WORKER_ID", "unknown-worker")
        self.prompt = command[-1]
        self.worker_type = "pi" if "PI_MODEL" in env else "mock"
        try:
            # Reason Prompt 后可能附加 Intent Review 文本。阶段仍在前导 JSON 对象里，
            # 只解析这一段，不能把整段 Prompt 当作单个 JSON 文档。
            payload, _end = json.JSONDecoder().raw_decode(self.prompt.lstrip())
            self.phase = payload["phase"]
        except (ValueError, KeyError, TypeError):
            self.phase = "unattributed"
            if self.worker_type == "mock":
                sink.emit("capture_error", message="未能解析 prompt phase")
        self.started_ns = None

    def start(self):
        self.process.start()
        self.started_ns = time.monotonic_ns()
        self.sink.emit("worker_started", invocation=self.invocation, worker_id=self.worker_id,
                       phase=self.phase, prompt=self.prompt, worker_type=self.worker_type)

    def communicate(self, timeout):
        result = self.process.communicate(timeout)
        self.sink.emit("worker_stopped", invocation=self.invocation, worker_id=self.worker_id,
                       phase=self.phase, stdout=result.stdout, stderr=result.stderr, worker_type=self.worker_type,
                       returncode=result.returncode, timed_out=result.timed_out,
                       cancelled=result.cancelled, cancel_reason=result.cancel_reason,
                       duration_ms=(time.monotonic_ns() - self.started_ns) // 1_000_000)
        return result

    def kill(self):
        return self.process.kill()

    def cancel(self, reason):
        return self.process.cancel(reason)


class ObservedBackend:
    def __init__(self, backend, sink):
        self.backend, self.sink = backend, sink

    def __getattr__(self, name):
        return getattr(self.backend, name)

    def build_exec_process(self, container_name, env, command, **kwargs):
        process = self.backend.build_exec_process(container_name, env, command, **kwargs)
        return ObservedProcess(process, command, env, self.sink)

    def write_text_file(self, container_name, path, content):
        if getattr(self.backend, "experiment_container", False):
            result = self.backend.write_text_file(container_name, path, content)
            self.sink.emit("graph_file", path=path, created_directory=False, location="container", content=content)
            return result
        created_directory = not Path(path).parent.exists()
        result = self.backend.write_text_file(container_name, path, content)
        self.sink.emit("graph_file", path=path, created_directory=created_directory)
        return result
