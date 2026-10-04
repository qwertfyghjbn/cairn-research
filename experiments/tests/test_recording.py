import io
import json
from pathlib import Path
import tempfile
import unittest
import urllib.error
from unittest.mock import patch

from experiments.recording.observer import ObservedProcess, TraceSink, observed_client
from experiments.recording.writer import RunWriter


class RecordingTests(unittest.TestCase):
    def test_sink_failure_does_not_change_protocol_result(self):
        class Client:
            def _request_json(self, *args, **kwargs):
                class Result:
                    status_code = 200
                    data = {"id": "i001"}
                self.result = Result()
                return self.result

        with tempfile.TemporaryDirectory() as folder, TraceSink(Path(folder) / "trace.jsonl") as sink:
            client = observed_client(Client(), sink)
            with patch.object(sink.writer, "append", side_effect=OSError("full")), \
                    patch("sys.stderr", io.StringIO()):
                result = client._request_json("POST", "/intents", json={})
            self.assertIs(result, client.result)
            self.assertTrue(sink.path.with_suffix(".failed").exists())

    def test_process_trace_preserves_output_and_cancel(self):
        class Process:
            def start(self):
                self.started = True

            def communicate(self, timeout):
                return self.result

            def cancel(self, reason):
                self.reason = reason

        class Result:
            stdout, stderr, returncode = "evidence\n", "", 0
            timed_out, cancelled, cancel_reason = False, False, None

        with tempfile.TemporaryDirectory() as folder:
            process = Process()
            process.result = Result()
            wrapped = ObservedProcess(process, ["python3", '{"phase":"bootstrap"}'],
                                      {"EXPERIMENT_WORKER_ID": "mock-001"},
                                      TraceSink(Path(folder) / "trace.jsonl"))
            wrapped.start()
            self.assertIs(wrapped.communicate(1), process.result)
            wrapped.cancel("stopped")
            self.assertEqual(process.reason, "stopped")
            wrapped.sink.close()
            records = [json.loads(line) for line in (Path(folder) / "trace.jsonl").read_bytes().splitlines()]
            self.assertEqual([row["kind"] for row in records], ["worker_started", "worker_stopped"])
            self.assertEqual(records[-1]["stdout"], process.result.stdout)

    def test_artifact_refuses_escape_and_preserves_bytes(self):
        with tempfile.TemporaryDirectory() as folder, RunWriter(Path(folder), "run-001", "mock:bootstrap") as writer:
            writer.emit("run_started", {"system_version": "cairn-mock-v1"})
            for name in ("../escape", "/absolute", "C:escape", "folder\\escape"):
                with self.subTest(name=name), self.assertRaises(ValueError):
                    writer.artifact(name, b"x")
            content = b"first\r\nsecond\x00\xff"
            writer.artifact("raw.bin", content, media_type="application/octet-stream")
            self.assertEqual((Path(folder) / "artifacts/raw.bin").read_bytes(), content)
            with self.assertRaises(FileExistsError):
                writer.artifact("raw.bin", b"other")

    def test_damaged_trace_is_preserved_and_classified(self):
        # 不依赖 Cairn runtime，验证侧录损坏不能使资源收尾再次抛出解析异常。
        from experiments.runner import TraceReader
        with tempfile.TemporaryDirectory() as folder, RunWriter(Path(folder), "run-001", "mock:bootstrap") as writer:
            root = Path(folder)
            writer.emit("run_started", {"system_version": "cairn-mock-v1"})
            path = root / "observations.jsonl"
            raw = b'{broken}\n{"unfinished":'
            path.write_bytes(raw)
            trace = TraceReader(path, writer)
            trace.drain()
            trace.drain(final=True)
            self.assertEqual(path.read_bytes(), raw)
            self.assertEqual(len(trace.errors), 2)
            self.assertEqual(writer.events[-1]["event_type"], "runtime_error")

    def test_completion_racing_stop_is_checked_against_real_state(self):
        from experiments.runner import stop_active_project
        active = {"project": {"id": "proj_001", "status": "active"}}
        for status in ("completed", "active"):
            calls = []

            def api(method, path, body=None):
                calls.append((method, path))
                if method == "PUT":
                    raise urllib.error.HTTPError("http://localhost", 409, "conflict", {}, None)
                return {"project": {"id": "proj_001", "status": status}}

            with self.subTest(status=status):
                if status == "completed":
                    self.assertEqual(stop_active_project(api, active)["project"]["status"], "completed")
                else:
                    with self.assertRaises(urllib.error.HTTPError):
                        stop_active_project(api, active)
                self.assertEqual([call[0] for call in calls], ["PUT", "GET"])


if __name__ == "__main__":
    unittest.main()
