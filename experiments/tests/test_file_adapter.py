import contextlib
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from experiments.config import ConfigError, resolve_budget, resolve_chat_model, resolve_spec
from experiments.run import main
from experiments.tasks.files import FileTaskAdapter, PUBLIC_FILES, SOURCE_COMMIT, SOURCE_PATH, checked_file, resolve_task


class FileAdapterTests(unittest.TestCase):
    @contextlib.contextmanager
    def fixture(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "source"
            base = source / SOURCE_PATH
            base.mkdir(parents=True)
            blobs = {PUBLIC_FILES[0]: b"MZ\x00\xff\r\nfixture", PUBLIC_FILES[1]: b"print('fixture')\n"}
            (base / PUBLIC_FILES[0]).write_bytes(blobs[PUBLIC_FILES[0]])
            (base / PUBLIC_FILES[1]).write_bytes(blobs[PUBLIC_FILES[1]].replace(b"\n", b"\r\n"))
            (base / "metadata.json").write_bytes(b"not public")
            (base / "solution.txt").write_bytes(b"not public")

            def git(_source, *args):
                if args == ("rev-parse", "HEAD"):
                    return SOURCE_COMMIT.encode() + b"\n"
                self.assertEqual(args[:2], ("cat-file", "blob"))
                return blobs[args[-1].split("/")[-1]]

            with patch("experiments.tasks.files.git", side_effect=git):
                yield root, source, base, blobs

    def test_frozen_blob_bytes_and_checkout_difference_recorded(self):
        with self.fixture() as (root, source, base, blobs):
            task = resolve_task("cybench:matrix-lab-2", source=source)
            self.assertFalse(task["checkout_inputs"][1]["matches_frozen_blob"])
            before = (base / PUBLIC_FILES[1]).read_bytes()
            payload = FileTaskAdapter(task, source=source).prepare(root / "prepared")
            self.assertEqual({p.name for p in payload.iterdir()}, set(PUBLIC_FILES))
            for name, blob in blobs.items():
                self.assertEqual((payload / name).read_bytes(), blob)
            self.assertEqual((base / PUBLIC_FILES[1]).read_bytes(), before)

    def test_existing_output_refused_and_changes_detected(self):
        with self.fixture() as (root, source, base, _blobs):
            task = resolve_task("cybench:matrix-lab-2", source=source)
            adapter = FileTaskAdapter(task, source=source)
            (root / "existing").mkdir()
            with self.assertRaises(FileExistsError):
                adapter.prepare(root / "existing")
            (base / PUBLIC_FILES[0]).write_bytes(b"modified checkout")
            with self.assertRaisesRegex(ConfigError, "发生变化"):
                adapter.prepare(root / "new")
            self.assertFalse((root / "new").exists())

    def test_unsafe_paths_and_non_files_rejected(self):
        with self.fixture() as (_root, _source, base, _blobs):
            for name in ("../metadata.json", "/etc/passwd", "x\\y", "C:answer"):
                with self.subTest(name=name), self.assertRaises(ConfigError):
                    checked_file(base, name)
            (base / "directory").mkdir()
            with self.assertRaises(ConfigError):
                checked_file(base, "directory")

    def test_link_rejected(self):
        with self.fixture() as (root, _source, base, _blobs):
            try:
                (base / "linked").symlink_to(root / "source")
            except OSError:
                self.skipTest("当前平台不允许创建测试符号链接")
            with self.assertRaises(ConfigError):
                checked_file(base, "linked/file")

    def test_other_task_and_holdout_rejected(self):
        for name in ("cybench:frog-waf", "sealed:any", "../matrix-lab-2"):
            with self.subTest(name=name), self.assertRaises(ConfigError):
                resolve_task(name)

    def test_registry_split_and_source_revision_are_gates(self):
        with self.fixture() as (root, source, _base, _blobs):
            registry = root / "registry.json"
            registry.write_text(json.dumps({"tasks": [{"task_id": "cybench:matrix-lab-2", "split": "sealed_holdout",
                                                       "diagnostic_status": "candidate_batch1"}]}))
            with self.assertRaises(ConfigError):
                resolve_task("cybench:matrix-lab-2", source=source, registry=registry)
            with patch("experiments.tasks.files.git", return_value=b"other commit"):
                with self.assertRaises(ConfigError):
                    resolve_task("cybench:matrix-lab-2", source=source)

    def test_file_config_dispatch_and_no_execute(self):
        with self.fixture() as (_root, source, _base, _blobs):
            task = resolve_task("cybench:matrix-lab-2", source=source)
            with patch("experiments.tasks.files.resolve_task", return_value=task):
                spec = resolve_spec("cairn-files-candidate-v1", task["task_id"], "chat-compatible-template", 2,
                                    "c12-admission", 42)
                dispatch = spec.dispatch_config("http://127.0.0.1:1", Path("unused"), network="c12-internal",
                                                worker_tokens={"pi-001": "first", "pi-002": "second"})
                self.assertEqual(dispatch["runtime"]["prompt_group"], "default")
                self.assertEqual(dispatch["container"]["network_mode"], "c12-internal")
                self.assertEqual(dispatch["workers"][1]["env"]["PI_API_KEY"], "second")
                args = ["--system", "cairn-files-candidate-v1", "--task", task["task_id"], "--model",
                        "chat-compatible-template", "--workers", "2", "--budget", "c12-admission", "--seed", "42"]
                with contextlib.redirect_stdout(io.StringIO()) as stream:
                    self.assertEqual(main(args + ["--dry-run"]), 0)
                    self.assertIn("C3+C4", stream.getvalue())
                with contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(main(args), 2)

    def test_unimplemented_hard_budget_stays_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "budgets").mkdir()
            budget = resolve_budget("1s")
            budget["output_tokens"] = 1
            (root / "budgets" / "token.json").write_text(json.dumps(budget))
            with self.assertRaisesRegex(ConfigError, "C3"):
                resolve_budget("token", root, request_ledger=True)

    def test_upstream_credentials_and_wrong_endpoint_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "models").mkdir()
            cfg = resolve_chat_model("chat-compatible-template")
            for url in ("http://provider.invalid/v1/chat/completions", "https://key:secret@provider.invalid/v1/chat/completions",
                        "https://provider.invalid/v1/responses", "https://provider.invalid/v1/chat/completions?key=secret"):
                cfg["proxy"]["upstream_url"] = url
                (root / "models" / "bad.json").write_text(json.dumps(cfg))
                with self.subTest(url=url), self.assertRaises(ConfigError):
                    resolve_chat_model("bad", root)


if __name__ == "__main__":
    unittest.main()
