"""两个真实 CLI 包装进程使用独立 trace，保持输出与退出码。"""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


@unittest.skipUnless(sys.platform == "linux", "Linux CLI wrapper only")
class CliTraceTests(unittest.TestCase):
    def test_parallel_shims_write_separate_traces_and_preserve_native_output(self):
        from scripts.smoke_single_worker import CLI_SHIM, ROOT, read_cli_lifecycle
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shim = root / "shim.py"
            shim.write_bytes(CLI_SHIM.encode())
            native = root / "native"
            native.write_bytes((f"#!{sys.executable}\nimport time\ntime.sleep(0.1)\nprint('{{\"accepted\":true}}')\n").encode())
            native.chmod(0o700)
            processes = []
            try:
                for number in (1, 2):
                    env = {**os.environ, "SMOKE_NATIVE_CODEX": str(native), "SMOKE_TRACE_DIR": str(root),
                           "SMOKE_REPO_ROOT": str(ROOT), "SMOKE_WORKER_NAME": f"codex-{number}"}
                    prompt = f"## Current Intent\n```\ni{number}\n```"
                    processes.append(subprocess.Popen([sys.executable, str(shim), "exec", "--", prompt], env=env,
                                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True))
                for process in processes:
                    stdout, stderr = process.communicate(timeout=10)
                    self.assertEqual(process.returncode, 0, stderr)
                    self.assertEqual(stdout, b'{"accepted":true}\n')
                records = read_cli_lifecycle(root)
                self.assertEqual(len(records), 6)
                self.assertEqual(len(list(root.glob("*.lifecycle.jsonl"))), 2)
                self.assertFalse((root / "cli-lifecycle.jsonl").exists())
                self.assertEqual({row["worker"] for row in records}, {"codex-1", "codex-2"})
                self.assertEqual({row["intent_id"] for row in records}, {"i1", "i2"})
                self.assertTrue(all(row["phase"] == "explore_execute" for row in records))
            finally:
                for process in processes:
                    if process.poll() is None:
                        process.kill()
                        process.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
