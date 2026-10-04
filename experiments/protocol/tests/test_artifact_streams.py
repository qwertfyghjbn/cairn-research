import hashlib
import json
from pathlib import Path
import tempfile
import time
import unittest

from experiments.evaluator.flags import EvidenceCollector
from experiments.protocol.io import read_artifact_bytes, write_json_atomic
from experiments.protocol.validate import ProtocolValidationError, validate_run
from experiments.recording.writer import RunWriter

EXAMPLE = Path(__file__).resolve().parents[3] / "examples/run-v1/complete"


class ArtifactStreamTests(unittest.TestCase):
    def build(self, root):
        manifest = json.loads((EXAMPLE / "manifest.json").read_bytes())
        result = json.loads((EXAMPLE / "result.json").read_bytes())
        graph = json.loads((EXAMPLE / "graph_snapshot.json").read_bytes())
        for row in (manifest, result, graph):
            row.update(schema_version="2.0", run_id="run-stream-test")
        result.update(status="UNSOLVED", validity="VALID", accepted_submission=None,
                      runtime_invalid_reason=None, termination_reason="wall_budget_exhausted")
        payloads = []
        with RunWriter(root, manifest["run_id"], manifest["task"]["task_id"]) as writer:
            writer.emit("run_started", {"system_version": manifest["system"]["system_version"]})
            for i in range(100):
                payload = bytes([i]) + b"raw\r\n\x00\xff"
                payloads.append(payload)
                writer.artifact("evidence/streams/session.stdout.bin", payload, stream=True)
            writer.artifact("important.bin", b"independent-important-evidence")
            writer.emit("execution_complete", {"state": "EXECUTION_COMPLETE", "execution_time_ms": 0,
                        "execution_started_run_ms": 0, "execution_ended_run_ms": 0})
            writer.emit("run_finished", {"termination_reason": result["termination_reason"]})
        graph["last_event_sequence"] = len(writer.events)
        for name, value in (("manifest", manifest), ("result", result), ("graph_snapshot", graph),
                            ("metrics", writer.metrics(manifest["evaluator_version"]))):
            write_json_atomic(root / (name + ".json"), value)
        return writer, payloads

    def test_exact_extents_and_full_and_fast_validation(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            writer, payloads = self.build(root)
            self.assertEqual(len(writer.artifacts), 101)
            self.assertEqual(len({row["relative_path"] for row in writer.artifacts}), 2)
            for record, payload in zip(writer.artifacts, payloads):
                self.assertEqual(read_artifact_bytes(root, record), payload)
                self.assertEqual(record["sha256"], hashlib.sha256(payload).hexdigest())
            validate_run(root)
            validate_run(root, mode="full")
            with self.assertRaises(ValueError):
                writer.artifact("after-close.bin", b"not-allowed")
            self.assertFalse((root / "artifacts/after-close.bin").exists())

    def test_size_or_extent_corruption_and_missing_closed_metadata(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            writer, _ = self.build(root)
            path = root / "artifacts/index.jsonl"
            rows = writer.artifacts
            rows[1]["offset"] = 0
            path.write_bytes(b"".join((json.dumps(row) + "\n").encode() for row in rows))
            with self.assertRaisesRegex(ProtocolValidationError, "extent|overlap"):
                validate_run(root)
            rows[1]["offset"] = rows[0]["length"]
            path.write_bytes(b"".join((json.dumps(row) + "\n").encode() for row in rows))
            (root / "artifacts/streams.json").unlink()
            with self.assertRaisesRegex(ProtocolValidationError, "streams.json"):
                validate_run(root)

    def test_full_detects_same_size_stream_corruption(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            writer, _ = self.build(root)
            path = root / writer.artifacts[0]["relative_path"]
            raw = path.read_bytes()
            path.write_bytes(b"X" + raw[1:])
            validate_run(root)
            with self.assertRaisesRegex(ProtocolValidationError, "sha256"):
                validate_run(root, mode="full")

    def test_unindexed_partial_write_is_rejected_even_without_partial_suffix(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            self.build(root)
            (root / "artifacts/incomplete.bin").write_bytes(b"partial write")
            with self.assertRaisesRegex(ProtocolValidationError, "unfinished/unindexed"):
                validate_run(root)

    def test_collector_only_packs_same_invocation_stdout(self):
        with tempfile.TemporaryDirectory() as folder, RunWriter(Path(folder), "run-001", "fixture:flag") as writer:
            writer.emit("run_started", {"system_version": "fixture"})
            start = time.monotonic_ns()
            collector = EvidenceCollector(writer, budget_started_ns=start, deadline_ns=start + int(10e9))
            collector.capture(b"message-one", "worker-stdout:invocation-1:0", worker_id="pi-001")
            collector.capture(b"message-two", "worker-stdout:invocation-1:1", worker_id="pi-001")
            collector.capture(b"message-one", "worker-stdout:invocation-2:0", worker_id="pi-002")
            collector.capture(b"model-response", "model-response:call-1", worker_id="pi-001")
            self.assertEqual(len(writer.streams), 2)
            self.assertEqual(writer.artifacts[0]["relative_path"], writer.artifacts[1]["relative_path"])
            self.assertNotIn("offset", writer.artifacts[3])
