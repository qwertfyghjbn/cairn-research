import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from experiments.protocol.io import write_json_atomic
from experiments.recording.writer import RunWriter
from experiments.runtime.lifecycle import RunLifecycle, recover_lifecycle
from experiments.runtime.storage import RunStorage, archive_finalized, archive_run, start_archive


class LifecycleTests(unittest.TestCase):
    def final_run(self, root):
        storage = RunStorage(root / "runtime", check_filesystem=False)
        active = storage.create("run-001", root / "archive")
        (active / "raw.bin").write_bytes(b"original")
        write_json_atomic(active / "writer-finalized.json", {"run_id": "run-001", "closed": True})
        write_json_atomic(active / "validation.json", {"protocol_valid": True})
        timings = {"execution_time": 10, "final_drain_time": 2, "validation_time": 1,
                   "trace_finalization_time": 3, "archive_time": None, "total_finalization_time": None}
        write_json_atomic(active / "finalization.json", timings)
        lifecycle = RunLifecycle(storage.root, "run-001")
        lifecycle.transition("EXECUTION_COMPLETE", status="SOLVED", timings=timings)
        return storage, lifecycle, storage.finalize(active)

    def test_state_transitions_cannot_regress_or_skip(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            root.joinpath("states").mkdir()
            lifecycle = RunLifecycle(root, "run-001")
            lifecycle.transition("RUNNING")
            with self.assertRaises(ValueError):
                lifecycle.transition("TRACE_FINALIZED")
            lifecycle.transition("EXECUTION_COMPLETE")
            lifecycle.transition("TRACE_FINALIZED")
            with self.assertRaises(ValueError):
                lifecycle.transition("EXECUTION_COMPLETE")

    def test_recover_rename_to_state_crash_window(self):
        with tempfile.TemporaryDirectory() as folder:
            storage, lifecycle, final = self.final_run(Path(folder))
            self.assertEqual(lifecycle.read()["state"], "EXECUTION_COMPLETE")
            recovered = recover_lifecycle(final)
            self.assertEqual(recovered.read()["state"], "TRACE_FINALIZED")
            self.assertEqual(recovered.read()["status"], "SOLVED")
            self.assertEqual((final / "raw.bin").read_bytes(), b"original")

    @unittest.skipUnless(sys.platform == "linux", "flock 独立归档使用 Linux/WSL")
    def test_archive_failure_retry_and_receipt_recovery(self):
        with tempfile.TemporaryDirectory() as folder:
            storage, lifecycle, final = self.final_run(Path(folder))
            recover_lifecycle(final)
            with patch("experiments.runtime.storage.shutil.copytree", side_effect=OSError("disk-full")):
                self.assertFalse(archive_finalized(final)["archive_complete"])
            state = lifecycle.read()
            self.assertEqual(state["state"], "TRACE_FINALIZED")
            self.assertEqual(state["status"], "SOLVED")
            self.assertTrue(archive_run(final)["archive_complete"])
            receipt = archive_finalized(final)
            self.assertTrue(receipt["recovered_receipt"])
            self.assertIsNone(receipt["archive_time"])
            self.assertIsNone(lifecycle.read()["timings"]["total_finalization_time"])
            self.assertEqual(lifecycle.read()["state"], "ARCHIVE_COMPLETE")
            self.assertTrue(archive_finalized(final)["archive_complete"])

    def test_background_archive_does_not_hold_next_task(self):
        with tempfile.TemporaryDirectory() as folder:
            storage, lifecycle, final = self.final_run(Path(folder))
            recover_lifecycle(final)
            stop = threading.Event()
            class Process:
                pid = 1234
                def wait(self):
                    stop.wait(5)
            try:
                with patch("experiments.runtime.storage.subprocess.Popen", return_value=Process()):
                    started = time.monotonic()
                    summary = start_archive(final)
                    self.assertLess(time.monotonic() - started, 1)
                    self.assertTrue(summary["pending"])
                    self.assertEqual(lifecycle.read()["state"], "TRACE_FINALIZED")
                    next_run = storage.create("run-002", Path(folder) / "second-archive")
                    self.assertTrue(next_run.exists())
            finally:
                stop.set()

    def test_solve_time_uses_execution_evidence_not_final_drain_event_time(self):
        with tempfile.TemporaryDirectory() as folder, RunWriter(Path(folder), "run-001", "fixture:flag") as writer:
            writer.emit("run_started", {"system_version": "fixture"})
            writer.emit("execution_complete", {"state": "EXECUTION_COMPLETE", "execution_time_ms": 50,
                        "execution_started_run_ms": 0, "execution_ended_run_ms": 50})
            writer.emit("flag_accepted", {"submission_id": "s-001", "value_sha256": "a" * 64,
                        "execution_elapsed_ms": 40, "evidence_run_monotonic_ms": 40},
                        source_ns=writer.origin_ns + int(10e9))
            self.assertEqual(writer.metrics("fixture-evaluator")["values"]["time_to_flag_ms"], 40)
