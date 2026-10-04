import hashlib
import json
from pathlib import Path
import tempfile
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch

from experiments.protocol.io import AppendJsonlWriter, AppendPolicy


class AppendWriterTests(unittest.TestCase):
    def test_order_count_hash_and_final_sync(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "events.jsonl"
            with patch("experiments.protocol.io.os.fsync") as sync:
                with AppendJsonlWriter(path, AppendPolicy(flush_events=20, fsync_events=1000)) as writer:
                    for i in range(10000):
                        writer.append({"sequence": i + 1, "text": "中文\r\n"})
                    expected_hash = writer.sha256
                self.assertGreaterEqual(sync.call_count, 11)
                self.assertLess(sync.call_count, 100)
            raw = path.read_bytes()
            rows = [json.loads(row) for row in raw.splitlines()]
            self.assertEqual([row["sequence"] for row in rows], list(range(1, 10001)))
            self.assertEqual(hashlib.sha256(raw).hexdigest(), expected_hash)
            self.assertEqual(len(raw), writer.size_bytes)
            self.assertNotIn(b"\r\n", raw)

    def test_idle_flush_and_checkpoint_sync(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "events.jsonl"
            with AppendJsonlWriter(path, AppendPolicy(flush_seconds=0.02, fsync_seconds=0.04)) as writer:
                writer.append({"sequence": 1})
                deadline = time.monotonic() + 2
                while not writer.fsync_count and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertGreater(writer.flush_count, 0)
                self.assertGreater(writer.fsync_count, 0)
                self.assertEqual(json.loads(path.read_bytes()), {"sequence": 1})

    def test_parallel_append_does_not_interleave_or_duplicate(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "events.jsonl"
            with AppendJsonlWriter(path) as writer:
                threads = [threading.Thread(target=lambda n=n: [writer.append({"id": n * 1000 + i}) for i in range(1000)]) for n in range(4)]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join()
            rows = [json.loads(line) for line in path.read_bytes().splitlines()]
            self.assertEqual(len(rows), 4000)
            self.assertEqual({row["id"] for row in rows}, set(range(4000)))

    def test_failed_sync_is_sticky_and_not_silently_retried_as_new_event(self):
        with tempfile.TemporaryDirectory() as folder:
            writer = AppendJsonlWriter(Path(folder) / "events.jsonl", AppendPolicy(fsync_events=1))
            with patch("experiments.protocol.io.os.fsync", side_effect=OSError("full")):
                with self.assertRaises(OSError):
                    writer.append({"sequence": 1})
            with self.assertRaises(OSError):
                writer.append({"sequence": 2})
            with self.assertRaises(OSError):
                writer.close()

    def test_exception_exit_flushes_and_closes(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "events.jsonl"
            code = "from experiments.protocol.io import AppendJsonlWriter; from pathlib import Path; import sys; w=AppendJsonlWriter(Path(sys.argv[1])); w.append({'sequence':1}); raise RuntimeError('exit')"
            process = subprocess.run([sys.executable, "-c", code, str(path)], capture_output=True)
            self.assertNotEqual(process.returncode, 0)
            self.assertEqual(json.loads(path.read_bytes()), {"sequence": 1})
