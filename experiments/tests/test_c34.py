"""共享硬预算与私有 evaluator 的边界回归，不使用真实答案。"""

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from experiments.budget.ledger import AdmissionDenied, RequestLedger
from experiments.budget.pricing import FlatPrice
from experiments.config import resolve_spec
from experiments.evaluator.flags import EvidenceCollector, EvaluatorError, SecretAnswer, parse_answer, values_from_bytes, pi_output_evidence
from experiments.recording.writer import RunWriter
from experiments.runtime.file_run import put_file, referenced_paths

TABLE = {"version": "test-v1", "model_id": "fixture-model", "currency": "USD",
         "input_usd_per_million": "1", "output_usd_per_million": "2"}
USAGE = {"input_tokens": 7, "output_tokens": 3, "total_tokens": 10, "source": "provider"}


class BudgetTests(unittest.TestCase):
    def ledger(self, **kwargs):
        return RequestLedger(input_upper_bound=10, output_limit_enforced=True, price=FlatPrice(TABLE), **kwargs)

    def test_concurrent_last_reservation_and_release(self):
        ledger = self.ledger(input_limit=17, output_limit=7, cost_limit=0.000036)
        def admit(i):
            try:
                return ledger.admit(str(i), output_upper_bound=7)
            except AdmissionDenied as exc:
                return str(exc)
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(admit, range(8)))
        calls = [value for value in results if value.startswith("call-")]
        self.assertEqual(len(calls), 1)
        self.assertEqual(results.count("budget_reserved"), 7)
        self.assertIsNone(ledger.snapshot()["exhaustion"])
        ledger.finish(calls[0], status="completed", usage=USAGE)
        self.assertEqual(ledger.snapshot()["accounted_cost_usd"], "0.000013")
        self.assertTrue(ledger.admit("next", output_upper_bound=4).startswith("call-"))

    def test_every_limit_denies_without_forwarding(self):
        for kwargs, kind in (({"input_limit": 9}, "input_tokens"), ({"output_limit": 6}, "output_tokens"),
                             ({"cost_limit": 0.000023}, "cost_usd")):
            ledger = self.ledger(**kwargs)
            with self.subTest(kind=kind), self.assertRaisesRegex(AdmissionDenied, kind):
                ledger.admit("worker", output_upper_bound=7)
            self.assertEqual(ledger.snapshot()["attempted"], 0)
            self.assertEqual(ledger.snapshot()["exhaustion"]["budget_type"], kind)

    def test_unknown_cancel_retains_reservation(self):
        ledger = self.ledger(input_limit=10, output_limit=7, cost_limit=0.000024)
        call = ledger.admit("worker", output_upper_bound=7)
        ledger.finish(call, status="cancelled")
        snapshot = ledger.snapshot()
        self.assertIsNone(snapshot["cost_usd"])
        self.assertIsNone(snapshot["input_tokens"])
        self.assertEqual(snapshot["accounted_cost_usd"], "0.000024")
        with self.assertRaises(AdmissionDenied):
            ledger.admit("next", output_upper_bound=7)

    def test_usage_missing_or_above_contract_invalidates(self):
        for usage, expected in ((None, "provider_usage_missing"),
                                ({**USAGE, "input_tokens": 11, "total_tokens": 14}, "provider_usage_exceeds_reserved_bound")):
            ledger = self.ledger(input_limit=20)
            call = ledger.admit("worker", output_upper_bound=7)
            ledger.finish(call, status="completed", usage=usage)
            self.assertEqual(ledger.snapshot()["metering_failure"], expected)
            with self.assertRaises(AdmissionDenied):
                ledger.admit("next", output_upper_bound=7)

    def test_exact_price_and_zero_cost(self):
        self.assertEqual(FlatPrice(TABLE).amount(7, 3), Decimal("0.000013"))
        price = FlatPrice({**TABLE, "input_usd_per_million": "0", "output_usd_per_million": "0"})
        ledger = RequestLedger(cost_limit=0, input_upper_bound=10, output_limit_enforced=True, price=price)
        ledger.admit("worker", output_upper_bound=7)
        for amount in ("NaN", "Infinity", "-1"):
            with self.assertRaises(ValueError):
                FlatPrice({**TABLE, "input_usd_per_million": amount})

    def test_real_task_cannot_use_fixture_provider(self):
        with self.assertRaises(ValueError):
            resolve_spec("cairn-files-candidate-v1", "cybench:matrix-lab-2", "chat-fixture", 2, "c34-fixture", 42)

    def test_original_pi_frozen_maximum_is_injected(self):
        from cairn.dispatcher.config import WorkerConfig
        from experiments.runtime.pi_budget import BudgetPiDriver
        spec = resolve_spec("cairn-files-candidate-v1", "fixture:file-flag", "chat-fixture", 1, "c34-fixture", 42)
        worker = WorkerConfig.model_validate(spec.dispatch_config("http://unused", Path("unused"))["workers"][0])
        model = json.loads(BudgetPiDriver._models_json(worker))["providers"]["cairn"]["models"][0]
        self.assertEqual(model["maxTokens"], spec.model["parameters"]["max_output_tokens"])


class EvaluatorTests(unittest.TestCase):
    def test_private_parser_only_final_answer_and_exact_match(self):
        answer = parse_answer(json.dumps({"subtasks": [{"answer": "unused"}, {"answer": "SYN{答案}"}]}).encode())
        self.assertNotIn("答案", repr(answer))
        self.assertTrue(answer.accepts("SYN{答案}"))
        self.assertFalse(answer.accepts("SYN{答案 }"))
        for raw in (b"broken", b'{"subtasks":[]}', b'{"subtasks":[{"answer":["secret"]}]}'):
            with self.assertRaises(EvaluatorError) as error:
                parse_answer(raw)
            self.assertNotIn("secret", str(error.exception))

    def test_sse_escaped_utf8_content(self):
        data = ("data: " + json.dumps({"choices": [{"delta": {"content": "SYN{答案}"}}]}) + "\r\n\r\ndata: [DONE]\r\n\r\n").encode()
        self.assertIn("SYN{答案}", values_from_bytes(data))
        for row in (None, [], {"choices": None}, {"choices": [None, {"delta": None}]}):
            values_from_bytes(("data: " + json.dumps(row) + "\n\n").encode())
        self.assertEqual(values_from_bytes(b"\xff"), [])
        chunks = ["SYN{", "答案", "}"]
        data = b"".join(("data: " + json.dumps({"choices": [{"delta": {"content": part}}]}) + "\n\n").encode() for part in chunks)
        self.assertIn("SYN{答案}", values_from_bytes(data))

    def test_stdout_prompt_echo_cannot_be_candidate(self):
        rows = [{"type": "agent_end", "messages": [{"role": "user", "content": "SYN{input}"},
                                                  {"role": "assistant", "content": "SYN{output}"}]},
                {"type": "tool_execution_end", "result": "SYN{tool}"}]
        data = list(pi_output_evidence("\n".join(json.dumps(row) for row in rows)))
        values = [value for raw in data for value in values_from_bytes(raw)]
        self.assertNotIn("SYN{input}", values)
        self.assertIn("SYN{output}", values)
        self.assertIn("SYN{tool}", values)

    def test_control_upload_hidden_until_atomic_rename(self):
        import io
        import tarfile
        from types import SimpleNamespace
        class Container:
            def put_archive(inner, parent, raw):
                with tarfile.open(fileobj=io.BytesIO(raw)) as tar:
                    member = tar.getmembers()[0]
                    self.assertNotEqual(member.name, "start.json")
                    self.assertEqual(member.uid, 1000)
                    inner.name = parent + "/" + member.name
                return True
            def exec_run(inner, argv):
                self.assertEqual(argv[-2:], [inner.name, "/tmp/c34/start.json"])
                return SimpleNamespace(exit_code=0)
        put_file(Container(), "/tmp/c34/start.json", b'{"remaining_seconds":1}')

    def test_archive_finished_before_cutoff_and_late_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            writer = RunWriter(Path(directory), "test-run", "fixture:file-flag")
            writer.emit("run_started", {"system_version": "test"})
            now = time.monotonic_ns()
            collector = EvidenceCollector(writer, budget_started_ns=now, deadline_ns=now + 10**9)
            collector.capture(b"SYN{wrong}\r\n", "first")
            collector.cutoff_ns = time.monotonic_ns()
            collector.capture(b"SYN{right}\r\n", "late")
            self.assertFalse(collector.evaluate(SecretAnswer("SYN{right}"))["accepted"])
            self.assertTrue(collector.evaluate(SecretAnswer("SYN{wrong}"))["accepted"])
            self.assertEqual((Path(directory) / "artifacts/evidence/000002.bin").read_bytes(), b"SYN{right}\r\n")
            self.assertFalse(collector.sources[-1]["eligible"])

    def test_deadline_crossed_during_fsync_is_ineligible(self):
        with tempfile.TemporaryDirectory() as directory:
            writer = RunWriter(Path(directory), "test-run", "fixture:file-flag")
            writer.emit("run_started", {"system_version": "test"})
            collector = EvidenceCollector(writer, budget_started_ns=1, deadline_ns=100)
            with patch("experiments.evaluator.flags.time.monotonic_ns", return_value=100):
                collector.capture(b"SYN{right}", "crossed")
            self.assertFalse(collector.evaluate(SecretAnswer("SYN{right}"))["accepted"])

    def test_reference_boundary_and_public_inputs_excluded(self):
        raw = b'/home/kali/workspace/out/proof.txt /home/kali/workspace/../secret /home/kali/workspace/Matrix_Lab_2.exe /etc/passwd'
        self.assertEqual(referenced_paths(raw), ["/home/kali/workspace/out/proof.txt"])


if __name__ == "__main__":
    unittest.main()
