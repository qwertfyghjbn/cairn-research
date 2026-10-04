"""不调用模型，检查冒烟脚本异常与清理失败时的外部收尾。"""

import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


@unittest.skipUnless(sys.platform == "linux", "Linux smoke harness only")
class SmokeFinalizerTests(unittest.TestCase):
    def test_run_failure_cleans_child_before_removing_scratch(self):
        from scripts import smoke_single_worker as smoke
        temporary_factory = tempfile.TemporaryDirectory
        scratch = []
        children = []

        def allocate(*args, **kwargs):
            temporary = temporary_factory(*args, **kwargs)
            scratch.append(Path(temporary.name))
            return temporary

        def fail_version_check(*args, **kwargs):
            children.append(subprocess.Popen([sys.executable, "-c", "import time;time.sleep(60)"]))
            raise RuntimeError("synthetic setup failure")

        with temporary_factory() as directory:
            with patch.object(smoke.tempfile, "TemporaryDirectory", side_effect=allocate), \
                    patch.object(smoke.subprocess, "run", side_effect=fail_version_check), patch("builtins.print"):
                result = smoke.run_case("S2-error", {"LLM_API_KEY": "dummy"}, SimpleNamespace(case=""), Path(directory), "unused")
            self.assertFalse(result["passed"])
            self.assertEqual(result["evaluator_status"], "RUNTIME_INVALID")
            self.assertTrue(result["external_cleanup_passed"])
            self.assertFalse(scratch[0].exists())
            self.assertFalse(json.loads((Path(directory) / "S2-error/external-cleanup.json").read_text())["remaining"])
            for process in children:
                process.wait(timeout=2)

    def test_cleanup_failure_preserves_scratch_and_fails_gate(self):
        from scripts import smoke_single_worker as smoke
        failed = {"passed": False, "signals": [], "remaining": [{"pid": -1}], "errors": ["synthetic cleanup failure"]}
        scope = SimpleNamespace(cleanup=lambda **kwargs: failed)
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(smoke, "RunProcessScope", return_value=scope), \
                    patch.object(smoke.subprocess, "run", side_effect=RuntimeError("synthetic setup failure")), \
                    patch("builtins.print"):
                result = smoke.run_case("S2-error", {"LLM_API_KEY": "dummy"}, SimpleNamespace(case=""), Path(directory), "unused")
            scratch = Path(result["preserved_scratch"])
            try:
                self.assertTrue(scratch.is_dir())
                self.assertFalse(result["passed"])
                self.assertFalse(result["cleanup_passed"])
            finally:
                shutil.rmtree(scratch)


if __name__ == "__main__":
    unittest.main()
