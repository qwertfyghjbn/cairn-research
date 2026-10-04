import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from experiments.runtime.recovery import RecoveryJournal, alive


@unittest.skipUnless(os.name == "posix", "持久 PID/boot 身份需要 Linux/WSL")
class RecoveryTests(unittest.TestCase):
    def journal(self, directory):
        return RecoveryJournal.create("c5-test", Path(directory) / "run", "test/image@sha256:" + "1" * 64)

    def test_corrupt_journal_keeps_immutable_owner_and_plans(self):
        with tempfile.TemporaryDirectory() as folder:
            journal = self.journal(folder)
            labels = journal.plan("volume", "c5-test-ipc", driver="local")
            with (journal.directory / "journal.jsonl").open("ab") as stream:
                stream.write(b'{"truncated":')
            loaded = RecoveryJournal(journal.directory)
            self.assertFalse(loaded.events_valid)
            self.assertEqual(loaded.labels, journal.labels)
            self.assertTrue((loaded.directory / "plans/volume-c5-test-ipc.json").is_file())
            with self.assertRaises(ValueError):
                loaded.append("do-not-repair", {})

    def test_owner_duplicate_is_recoverable_and_conflict_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            journal = self.journal(folder)
            (journal.directory / "owner.json").write_bytes(b"corrupt")
            self.assertEqual(RecoveryJournal(journal.directory).owner, journal.owner)
            data = dict(journal.owner, nonce="2" * 64)
            (journal.directory / "owner.json").write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                RecoveryJournal(journal.directory)

    def test_plan_traversal_and_unknown_kind_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            journal = self.journal(folder)
            for kind, name in (("network", "c5-test-net"), ("volume", "../escape"), ("container", "foreign-worker")):
                with self.assertRaises(ValueError):
                    journal.plan(kind, name)

    def test_pid_reuse_and_different_boot_never_match(self):
        with tempfile.TemporaryDirectory() as folder:
            journal = self.journal(folder)
            identity = journal.owner["owner_process"]
            self.assertTrue(alive(identity, boot_id=journal.owner["boot_id"]))
            self.assertFalse(alive({**identity, "start_ticks": identity["start_ticks"] + 1}))
            self.assertFalse(alive(identity, boot_id="different-boot"))


if __name__ == "__main__":
    unittest.main()
