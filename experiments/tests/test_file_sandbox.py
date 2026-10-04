import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock

from experiments.runtime.file_sandbox import FileSandbox

IMAGE = "example/worker@sha256:" + "1" * 64


class SandboxTests(unittest.TestCase):
    def test_mutable_image_and_invalid_run_id_rejected(self):
        for run_id, image in (("../escape", IMAGE), ("c12-test", "example/worker:latest")):
            with self.assertRaises(ValueError):
                FileSandbox(None, run_id=run_id, image=image)

    def test_install_rejects_nonpublic_names_before_docker(self):
        sandbox = FileSandbox(None, run_id="c12-test", image=IMAGE)
        for name in ("metadata.json", "../flag.txt", "solution.txt"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                sandbox.install_files(Path("unused"), [{"path": name, "sha256": "x", "size_bytes": 1}],
                                      "/home/kali/workspace")

    def test_install_rejects_modified_prepared_bytes(self):
        sandbox = FileSandbox(None, run_id="c12-test", image=IMAGE)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            rows = []
            for name in ("Matrix_Lab_2.exe", "pyinstxtractor.py"):
                (path / name).write_bytes(b"modified")
                rows.append({"path": name, "sha256": hashlib.sha256(b"original").hexdigest(), "size_bytes": 8})
            with self.assertRaisesRegex(ValueError, "已被改写"):
                sandbox.install_files(path, rows, "/home/kali/workspace")

    def test_foreign_resource_never_deleted(self):
        client = MagicMock()
        resource = MagicMock()
        resource.id = "foreign-container-id"
        resource.attrs = {"Config": {"Labels": {"cairn.experiment.run_id": "other-run"}}}
        client.containers.get.return_value = resource
        sandbox = FileSandbox(client, run_id="c12-test", image=IMAGE)
        sandbox.resources.append(("container", resource))
        report = sandbox.cleanup()
        self.assertFalse(report["passed"])
        self.assertEqual(report["remaining"][0]["id"], "foreign-container-id")
        resource.remove.assert_not_called()


if __name__ == "__main__":
    unittest.main()
