import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from experiments.protocol.io import write_artifact_bytes, write_json_atomic
from experiments.protocol.validate import (
    ProtocolValidationError,
    REPOSITORY_ROOT,
    _validate_schema,
    export_graph,
    validate_run,
)

EXAMPLE = Path(__file__).resolve().parents[3] / "examples/run-v1/complete"


class FastValidationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.run = Path(shutil.copytree(EXAMPLE, Path(temporary.name) / "run"))
        self.ref = json.loads((self.run / "artifacts/index.jsonl").read_bytes())
        self.artifact = self.run / self.ref["relative_path"]

    def test_protocol_export_keeps_intent_lifecycle_only(self):
        raw = {
            "facts": [{"id": "f001", "description": "known", "verification": "unverified"}],
            "intents": [{
                "id": "i005",
                "from": ["f001"],
                "to": None,
                "description": "stop when the premise is refuted",
                "creator": "reasoner",
                "worker": None,
                "last_heartbeat_at": None,
                "created_at": "2026-10-23T10:00:00Z",
                "concluded_at": None,
                "superseded_at": "2026-10-23T10:04:00Z",
                "superseded_reason": "premise refuted",
                "supersede_requested_at": None,
                "supersede_requested_reason": None,
                "supersede_requested_revision": None,
                "review_ledger_revision": 8,
                "review_advice": None,
                "review_note": None,
            }],
            "hints": [],
        }
        schema = json.loads((REPOSITORY_ROOT / "schemas" / "run-v2" / "graph-snapshot.schema.json").read_text(encoding="utf-8"))
        exported = export_graph(raw)
        self.assertNotIn("superseded_at", exported["intents"][0])
        self.assertNotIn("review_advice", exported["intents"][0])
        self.assertNotIn("verification", exported["facts"][0])
        raw_errors = _validate_schema(raw["intents"], schema["properties"]["intents"], root_schema=schema, path="intents")
        exported_errors = _validate_schema(exported["intents"], schema["properties"]["intents"], root_schema=schema, path="intents")
        self.assertTrue(any("unknown property" in item for item in raw_errors))
        self.assertEqual(exported_errors, [])

    def test_fast_does_not_hash_artifact_and_full_detects_same_size_corruption(self):
        raw = self.artifact.read_bytes()
        self.artifact.write_bytes(bytes([raw[0] ^ 1]) + raw[1:])
        with patch("experiments.protocol.validate._sha256", side_effect=AssertionError("readback")):
            validate_run(self.run)  # default fast，明确不承诺取证完整性。
        with self.assertRaisesRegex(ProtocolValidationError, "sha256"):
            validate_run(self.run, mode="full")

    def test_write_time_hash_does_not_read_file_back(self):
        with patch("experiments.protocol.io.measure_file", side_effect=AssertionError("readback")):
            integrity = write_artifact_bytes(self.run / "new.bin", b"raw\r\n\x00\xff")
        self.assertEqual(integrity.sha256, hashlib.sha256(b"raw\r\n\x00\xff").hexdigest())

    def test_missing_or_wrong_size_artifact_is_rejected(self):
        self.artifact.write_bytes(b"short")
        with self.assertRaisesRegex(ProtocolValidationError, "size_bytes"):
            validate_run(self.run)
        self.artifact.unlink()
        with self.assertRaisesRegex(ProtocolValidationError, "missing"):
            validate_run(self.run)

    def test_unfinished_file_and_unterminated_event_are_rejected(self):
        partial = self.run / "artifacts/unfinished.partial"
        partial.write_bytes(b"unfinished")
        with self.assertRaisesRegex(ProtocolValidationError, "unfinished"):
            validate_run(self.run)
        partial.unlink()
        path = self.run / "events.jsonl"
        path.write_bytes(path.read_bytes().rstrip(b"\n"))
        with self.assertRaisesRegex(ProtocolValidationError, "unfinished JSONL"):
            validate_run(self.run)

    def test_sequence_duplicate_dangling_reference_and_final_marker(self):
        original = (self.run / "events.jsonl").read_bytes()
        mutations = [lambda rows: rows[1].update(sequence=99),
                     lambda rows: rows[1].update(event_id=rows[0]["event_id"]),
                     lambda rows: rows[1].update(related_artifact_ids=["missing-artifact"]),
                     lambda rows: rows.pop(),
                     lambda rows: rows[1].update(event_id="illegal /id")]
        for mutation in mutations:
            with self.subTest(mutation=mutation):
                rows = [json.loads(line) for line in original.splitlines()]
                mutation(rows)
                payload = b"".join((json.dumps(row) + "\n").encode() for row in rows)
                (self.run / "events.jsonl").write_bytes(payload)
                metrics = json.loads((self.run / "metrics.json").read_bytes())
                metrics["derived_from"]["events_sha256"] = hashlib.sha256(payload).hexdigest()
                write_json_atomic(self.run / "metrics.json", metrics)
                with self.assertRaises(ProtocolValidationError):
                    validate_run(self.run)

    def test_manifest_result_and_closed_state_required(self):
        manifest = json.loads((self.run / "manifest.json").read_bytes())
        manifest["run_state"] = "active"
        write_json_atomic(self.run / "manifest.json", manifest)
        with self.assertRaisesRegex(ProtocolValidationError, "run_state"):
            validate_run(self.run)
        (self.run / "result.json").unlink()
        with self.assertRaisesRegex(ProtocolValidationError, "missing"):
            validate_run(self.run)

    def test_mode_is_explicit(self):
        with self.assertRaises(ValueError):
            validate_run(self.run, mode="sample")
