import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from experiments.protocol.io import write_json_atomic
from experiments.runtime.storage import RunStorage, archive_run
import sys


class StorageTests(unittest.TestCase):
    def test_finalize_failed_archive_retry_and_no_overwrite(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            storage = RunStorage(root / "native", check_filesystem=False)
            target = root / "windows" / "run"
            active = storage.create("run-001", target)
            (active / "raw.bin").write_bytes(b"original\r\n\x00\xff")
            write_json_atomic(active / "validation.json", {"protocol_valid": True})
            final = storage.finalize(active)
            with patch("experiments.runtime.storage.shutil.copytree", side_effect=OSError("full")):
                self.assertFalse(archive_run(final)["archive_complete"])
            self.assertEqual((final / "raw.bin").read_bytes(), b"original\r\n\x00\xff")
            self.assertTrue(archive_run(final)["archive_complete"])
            self.assertEqual((target / "raw.bin").read_bytes(), (final / "raw.bin").read_bytes())
            self.assertFalse(archive_run(final)["archive_complete"])
            with self.assertRaises(FileExistsError):
                storage.create("run-002", target)

    def test_finalize_never_replaces_existing_final(self):
        with tempfile.TemporaryDirectory() as folder:
            storage = RunStorage(Path(folder), check_filesystem=False)
            active = storage.create("run-001", Path(folder) / "archive")
            (storage.root / "finalized-runs" / "run-001").mkdir()
            with self.assertRaises(OSError):
                storage.finalize(active)
            self.assertTrue(active.exists())

    @unittest.skipUnless(sys.platform == "linux", "Linux filesystem mount contract")
    def test_runtime_root_rejects_windows_filesystem_and_child_symlink(self):
        from experiments.runtime.storage import require_native_filesystem
        with patch("experiments.runtime.storage.Path.read_text", return_value="/dev/sdd / ext4 rw 0 0\nD: /mnt/d 9p rw 0 0\n"):
            require_native_filesystem(Path("/home/lqs/native"))
            with self.assertRaises(RuntimeError):
                require_native_filesystem(Path("/mnt/d/runs"))
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "linked-root").mkdir()
            (root / "foreign").mkdir()
            (root / "linked-root/active-runs").symlink_to(root / "foreign", target_is_directory=True)
            with self.assertRaises(ValueError):
                RunStorage(root / "linked-root", check_filesystem=False)
