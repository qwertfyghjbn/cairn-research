"""单写入者 run-v2 写入器；所有字节操作复用协议工具。"""

from collections import Counter
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
import time

from experiments.protocol.io import AppendBytesWriter, AppendJsonlWriter, FileIntegrity, write_artifact_bytes, write_json_atomic
import hashlib


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


class RunWriter:
    def __init__(self, directory: Path, run_id: str, task_id: str, *, append_policy=None):
        self.directory, self.run_id, self.task_id = directory, run_id, task_id
        self.origin_ns = time.monotonic_ns()
        self.events: list[dict] = []
        self.artifacts: list[dict] = []
        self.write_ns = 0
        self.write_cpu_ns = 0
        self.schema_version = "2.0"
        self.streams = {}
        self.closed = False
        (directory / "artifacts").mkdir()
        self.event_writer = AppendJsonlWriter(directory / "events.jsonl", append_policy)
        self.index_writer = AppendJsonlWriter(directory / "artifacts" / "index.jsonl", append_policy)

    def close(self):
        if self.closed:
            return
        errors = []
        for output in (*self.streams.values(), self.index_writer, self.event_writer):
            try:
                output.close()
            except OSError as exc:
                errors.append(exc)
        if errors:
            raise errors[0]
        if self.streams:
            write_json_atomic(self.directory / "artifacts/streams.json", {
                "schema_version": self.schema_version, "run_id": self.run_id, "state": "closed",
                "streams": [{"relative_path": path, "size_bytes": stream.size_bytes,
                             "sha256": stream.sha256, "chunk_count": stream.count}
                            for path, stream in self.streams.items()]})
        write_json_atomic(self.directory / "writer-finalized.json", {
            "schema_version": self.schema_version, "run_id": self.run_id, "closed": True,
            "events": self.event_writer.count, "events_sha256": self.event_writer.sha256,
            "artifacts": self.index_writer.count,
            "physical_artifacts": len({row["relative_path"] for row in self.artifacts}),
            "flush_policy": vars(self.event_writer.policy),
            "event_fsync_count": self.event_writer.fsync_count,
            "index_fsync_count": self.index_writer.fsync_count})
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()

    def emit(self, kind: str, payload: dict, *, worker_id=None, parent=None,
             facts=(), intents=(), artifacts=(), timestamp=None, source_ns=None,
             duration_ms=None, token_usage=None, cost_usd=None) -> dict:
        sequence = len(self.events) + 1
        elapsed = max(0, ((source_ns or time.monotonic_ns()) - self.origin_ns) // 1_000_000)
        # 侧录发生时间保留在 payload；envelope 是中央写入器的规范顺序。
        elapsed = max(elapsed, self.events[-1]["monotonic_ms"] if self.events else 0)
        event = {"schema_version": self.schema_version, "run_id": self.run_id,
                 "event_id": f"evt-{sequence:06d}", "sequence": sequence,
                 "event_type": kind, "timestamp": timestamp or utc_now(),
                 "monotonic_ms": elapsed, "worker_id": worker_id, "task_id": self.task_id,
                 "parent_event_id": parent, "related_fact_ids": list(facts),
                 "related_intent_ids": list(intents), "related_artifact_ids": list(artifacts),
                 "token_usage": token_usage, "cost_usd": cost_usd, "duration_ms": duration_ms,
                 "payload": payload}
        before, cpu_before = time.monotonic_ns(), time.process_time_ns()
        self.event_writer.append(event)
        self.write_ns += time.monotonic_ns() - before
        self.write_cpu_ns += time.process_time_ns() - cpu_before
        self.events.append(event)
        return event

    def artifact(self, name: str, content: bytes, *, kind="other", media_type="application/json",
                 producer=None, worker_id=None, redacted=False, stream=False) -> str:
        if self.closed:
            raise ValueError("run writer 已关闭")
        path = PurePosixPath(name)
        if path.is_absolute() or ".." in path.parts or "\\" in name or ":" in name or not path.parts:
            raise ValueError("artifact 必须是安全相对路径")
        target = self.directory / "artifacts" / Path(*path.parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        before, cpu_before = time.monotonic_ns(), time.process_time_ns()
        extent = {}
        if stream:
            relative = f"artifacts/{path.as_posix()}"
            if relative not in self.streams:
                self.streams[relative] = AppendBytesWriter(target, self.event_writer.policy)
            output = self.streams[relative]
            extent = {"offset": output.size_bytes, "length": len(content)}
            output.append(content)
            integrity = FileIntegrity(len(content), hashlib.sha256(content).hexdigest())
        else:
            integrity = write_artifact_bytes(target, content)
        artifact_id = f"artifact-{len(self.artifacts) + 1:06d}"
        producer = producer or self.events[0]["event_id"]
        record = {"schema_version": self.schema_version, "run_id": self.run_id, "artifact_id": artifact_id,
                  "artifact_type": kind, "relative_path": f"artifacts/{path.as_posix()}",
                  "sha256": integrity.sha256, "size_bytes": integrity.size_bytes,
                  "media_type": media_type, "producer_worker_id": worker_id,
                  "producer_event_id": producer, "created_at": utc_now(),
                  "redaction": {"applied": redacted, "method": "credential-literal-v1" if redacted else None}, **extent}
        self.index_writer.append(record)
        self.write_ns += time.monotonic_ns() - before
        self.write_cpu_ns += time.process_time_ns() - cpu_before
        self.artifacts.append(record)
        self.emit("artifact_created", {"artifact_id": artifact_id, **extent}, worker_id=worker_id,
                  parent=producer, artifacts=[artifact_id])
        return artifact_id

    def metrics(self, evaluator_version: str) -> dict:
        if not self.event_writer.closed:
            self.event_writer.flush()
        counts = Counter(event["event_type"] for event in self.events)
        accepted = next((e for e in self.events if e["event_type"] == "flag_accepted"), None)
        # Mock 没有 LLM/tool 请求，0 是实测零；未来真实调用按每条 usage 派生。
        calls = [e for e in self.events if e["event_type"] == "llm_call_completed"]
        tokens = None if any(e["token_usage"] is None for e in calls) else sum(
            e["token_usage"]["total_tokens"] for e in calls)
        cost = None if any(e["cost_usd"] is None for e in calls) else sum(e["cost_usd"] for e in calls)
        cutoff = accepted["payload"].get("evidence_run_monotonic_ms", accepted["monotonic_ms"]) if accepted else None
        to_flag = [e for e in calls if accepted and e["monotonic_ms"] <= cutoff]
        values = {"time_to_flag_ms": accepted["payload"].get("execution_elapsed_ms") if accepted else None,
                  "tokens_total": tokens,
                  "tokens_to_flag": (None if any(e["token_usage"] is None for e in to_flag)
                                     else sum(e["token_usage"]["total_tokens"] for e in to_flag)) if accepted else None,
                  "cost_total_usd": cost}
        for metric, event in {"llm_calls": "llm_call_completed", "tool_calls": "tool_call_completed",
                              "runtime_failures": "runtime_error", "facts_created": "fact_created",
                              "intents_created": "intent_created", "intents_completed": "intent_completed",
                              "intents_abandoned": "intent_abandoned", "artifacts_created": "artifact_created"}.items():
            values[metric] = counts[event]
        return {"schema_version": self.schema_version, "run_id": self.run_id, "metric_set_version": "runner-v2",
                "values": values, "derived_from": {
                    "events_sha256": self.event_writer.sha256,
                    "evaluator_version": evaluator_version, "calculation_version": "runner-metrics-v2"}}
