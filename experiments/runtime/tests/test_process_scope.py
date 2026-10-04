"""真实 Linux 子进程回归：孤儿、独立 session、TERM 升级和归属边界。"""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

from experiments.runtime.process_scope import RunProcessScope


@unittest.skipUnless(sys.platform == "linux", "Linux process supervision only")
class ProcessScopeTests(unittest.TestCase):
    def test_detached_orphan_survives_between_steps_then_is_cleaned(self):
        scope = RunProcessScope()
        try:
            with tempfile.TemporaryDirectory() as directory:
                marker = Path(directory) / "child.json"
                child = ("import os,time,json,pathlib;os.setsid();"
                         f"pathlib.Path({str(marker)!r}).write_text(json.dumps({{'pid':os.getpid(),'pgid':os.getpgrp()}}));"
                         "time.sleep(60)")
                parent = subprocess.Popen([sys.executable, "-c",
                    f"import subprocess,sys;subprocess.Popen([sys.executable,'-c',{child!r}])"], start_new_session=True)
                parent.wait(timeout=5)
                deadline = time.monotonic() + 5
                while not marker.exists() and time.monotonic() < deadline:
                    time.sleep(0.02)
                orphan = json.loads(marker.read_text())
                self.assertNotEqual(orphan["pgid"], parent.pid)
                self.assertIn(orphan["pid"], [row["pid"] for row in scope.sample()])
                subprocess.run([sys.executable, "-c", "pass"], check=True)
                time.sleep(0.1)
                self.assertIn(orphan["pid"], [row["pid"] for row in scope.sample()])
                report = scope.cleanup(term_seconds=0.2, kill_seconds=2)
                self.assertTrue(report["passed"], report)
                self.assertTrue(report["signals"])
                self.assertTrue(scope.cleanup()["passed"])
        finally:
            scope.cleanup(term_seconds=0.1, kill_seconds=2)

    def test_term_resistance_escalates_to_kill(self):
        scope = RunProcessScope()
        try:
            process = subprocess.Popen([sys.executable, "-u", "-c",
                "import signal,time;signal.signal(signal.SIGTERM,signal.SIG_IGN);print('ready');time.sleep(60)"],
                stdout=subprocess.PIPE, text=True)
            self.assertEqual(process.stdout.readline().strip(), "ready")
            report = scope.cleanup(term_seconds=0.15, kill_seconds=2)
            self.assertTrue(report["passed"], report)
            self.assertEqual([row["signal"] for row in report["signals"]], ["SIGTERM", "SIGKILL"])
            process.wait(timeout=2)
            process.stdout.close()
        finally:
            scope.cleanup(term_seconds=0.1, kill_seconds=2)

    def test_existing_unrelated_child_is_refused_and_untouched(self):
        process = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(60)"])
        try:
            with self.assertRaisesRegex(RuntimeError, "existing children"):
                RunProcessScope()
            self.assertIsNone(process.poll())
        finally:
            process.terminate()
            process.wait(timeout=5)

    def test_reused_pid_identity_is_not_signalled(self):
        process = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(60)"])
        try:
            self.assertFalse(RunProcessScope._send({"pid": process.pid, "start_ticks": -1}, __import__("signal").SIGTERM))
            self.assertIsNone(process.poll())
        finally:
            process.terminate()
            process.wait(timeout=5)

    def test_exception_path_cleans_owned_children(self):
        scope = RunProcessScope()
        try:
            process = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(60)"])
            raise RuntimeError("synthetic run failure")
        except RuntimeError:
            report = scope.cleanup(term_seconds=0.2, kill_seconds=2)
        process.wait(timeout=2)
        self.assertTrue(report["passed"], report)
        self.assertFalse(scope.sample())


if __name__ == "__main__":
    unittest.main()
