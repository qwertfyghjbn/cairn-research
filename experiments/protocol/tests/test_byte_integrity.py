"""验证跨平台写入、Git 检出和原始字节完整性。"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from experiments.protocol.io import append_jsonl, encode_json_line, measure_file, write_artifact_bytes, write_json_atomic
from experiments.protocol.validate import ProtocolValidationError, validate_run


REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
EXAMPLE_RUN = REPOSITORY_ROOT / "examples" / "run-v1" / "complete"


class ByteIntegrityTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="cairn-byte-tests-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def copy_example(self) -> Path:
        return Path(shutil.copytree(EXAMPLE_RUN, self.root / "run"))

    def artifact_path(self, run: Path) -> Path:
        record = json.loads((run / "artifacts" / "index.jsonl").read_text(encoding="utf-8"))
        return run / record["relative_path"]

    def test_committed_example_is_valid(self) -> None:
        validate_run(EXAMPLE_RUN)

    def test_jsonl_has_utf8_lf_and_preserves_values(self) -> None:
        path = self.root / "events.jsonl"
        records = [{"说明": "中文", "原文": "第一行\r\n第二行"}, {"sequence": 2}]
        for record in records:
            append_jsonl(path, record)
        payload = path.read_bytes()
        self.assertNotIn(b"\r\n", payload)
        self.assertFalse(payload.startswith(b"\xef\xbb\xbf"))
        self.assertEqual(payload.count(b"\n"), 2)
        self.assertEqual([json.loads(line) for line in payload.splitlines()], records)
        self.assertEqual(encode_json_line({"a": 1, "b": 2}), encode_json_line({"b": 2, "a": 1}))

    def test_atomic_json_has_utf8_lf(self) -> None:
        path = self.root / "manifest.json"
        value = {"说明": "中文", "sequence": 1}
        write_json_atomic(path, value)
        payload = path.read_bytes()
        self.assertIn("中文".encode("utf-8"), payload)
        self.assertNotIn(b"\r\n", payload)
        self.assertTrue(payload.endswith(b"\n"))
        self.assertEqual(json.loads(payload), value)
        self.assertEqual(list(self.root.glob("*.tmp")), [])

    def test_invalid_json_does_not_replace_existing_file(self) -> None:
        path = self.root / "manifest.json"
        original = b'{"original":true}\n'
        path.write_bytes(original)
        with self.assertRaises(ValueError):
            write_json_atomic(path, {"value": float("nan")})
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(list(self.root.iterdir()), [path])

    def test_failed_atomic_replace_preserves_original_and_cleans_temporary(self) -> None:
        path = self.root / "manifest.json"
        original = b'{"original":true}\n'
        path.write_bytes(original)
        with mock.patch("experiments.protocol.io.os.replace", side_effect=OSError("替换失败")):
            with self.assertRaises(OSError):
                write_json_atomic(path, {"replacement": True})
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(list(self.root.iterdir()), [path])

    def test_artifact_preserves_all_bytes_and_measures_disk(self) -> None:
        path = self.root / "artifact.bin"
        payload = b"\x00\xffraw\r\ntext\n" + "中文".encode("utf-8")
        result = write_artifact_bytes(path, payload)
        self.assertEqual(path.read_bytes(), payload)
        self.assertEqual(result.size_bytes, len(payload))
        self.assertEqual(result.sha256, hashlib.sha256(payload).hexdigest())
        self.assertEqual(result, measure_file(path))
        with self.assertRaises(FileExistsError):
            write_artifact_bytes(path, b"replacement")
        self.assertEqual(path.read_bytes(), payload)

    def test_crlf_conversion_of_events_is_rejected(self) -> None:
        run = self.copy_example()
        path = run / "events.jsonl"
        path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
        with self.assertRaises(ProtocolValidationError) as caught:
            validate_run(run, mode="full")
        self.assertIn("metrics.derived_from.events_sha256: does not match events.jsonl", caught.exception.errors)

    def test_crlf_conversion_of_artifact_is_rejected(self) -> None:
        run = self.copy_example()
        path = self.artifact_path(run)
        path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
        with self.assertRaises(ProtocolValidationError) as caught:
            validate_run(run, mode="full")
        errors = "\n".join(caught.exception.errors)
        self.assertIn("size_bytes: does not match the artifact file", errors)
        self.assertIn("sha256: does not match the artifact file", errors)

    def test_same_size_artifact_corruption_is_rejected(self) -> None:
        run = self.copy_example()
        path = self.artifact_path(run)
        original = path.read_bytes()
        changed = bytes([original[0] ^ 1]) + original[1:]
        path.write_bytes(changed)
        self.assertEqual(len(original), len(changed))
        with self.assertRaises(ProtocolValidationError) as caught:
            validate_run(run, mode="full")
        errors = "\n".join(caught.exception.errors)
        self.assertIn("sha256: does not match the artifact file", errors)
        self.assertNotIn("size_bytes: does not match", errors)

    @unittest.skipUnless(shutil.which("git"), "需要 Git 验证检出规则")
    def test_git_autocrlf_checkout_preserves_hashed_bytes(self) -> None:
        checkout = self.root / "checkout"
        checkout.mkdir()
        shutil.copyfile(REPOSITORY_ROOT / ".gitattributes", checkout / ".gitattributes")
        example = checkout / "examples" / "run-v1" / "complete"
        shutil.copytree(EXAMPLE_RUN, example)
        (checkout / "source.txt").write_bytes(b"source\n")
        (example / "artifacts" / "raw-crlf.txt").write_bytes(b"original\r\nbytes\r\n")
        expected = {path.relative_to(example): path.read_bytes() for path in example.rglob("*") if path.is_file()}
        env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
        for args in (
            ["init", "--quiet", "--template="],
            ["-c", "core.autocrlf=false", "add", "."],
            ["-c", "core.autocrlf=true", "checkout-index", "--all", "--force"],
        ):
            subprocess.run(["git", *args], cwd=checkout, env=env, check=True, capture_output=True)
        for relative, payload in expected.items():
            self.assertEqual((example / relative).read_bytes(), payload, str(relative))
        self.assertEqual((checkout / "source.txt").read_bytes(), b"source\n")
        validate_run(example)


if __name__ == "__main__":
    unittest.main()
