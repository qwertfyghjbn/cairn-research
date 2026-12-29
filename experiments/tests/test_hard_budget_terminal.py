"""Hard budget exhaustion 的终态语义（w2-s42 修复验收）。

要求：
- 最后一个额度竞争：并发 admit 只有一个确定性赢家；
- 永久 exhaustion 后：后续请求数 = 0（全部 429，无 upstream 发送）；
- CLI 风格重试不能绕过共享 ledger（重试不产生新 upstream attempt）；
- unknown usage 仍保留安全 reservation（不未知记零）；
- runner 从 audit 的永久拒绝行检测终态（不依赖可能停滞的 state.json）；
- scheduler 收到 failed:budget_exhausted 后不再为该项目派发新任务。
"""

import concurrent.futures
import contextlib
import http.client
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from experiments.budget.ledger import (
    AdmissionDenied,
    RequestLedger,
    is_permanent_denial,
)
from experiments.model_proxy.audit import ProxyAudit
from experiments.model_proxy.fixture import FixtureThread
from experiments.model_proxy.server import ModelProxy, ProxyThread
from experiments.runtime import file_run as file_run_module
from experiments.runtime.file_run import FileRun


class PermanentDenialClassification(unittest.TestCase):
    def test_temporary_vs_permanent_reasons(self):
        self.assertFalse(is_permanent_denial("budget_reserved"))
        self.assertFalse(is_permanent_denial("duplicate_request"))
        for reason in (
            "input_tokens",
            "output_tokens",
            "cost_usd",
            "llm_calls",
            "wall_clock_seconds",
            "price_contract_expired",
        ):
            self.assertTrue(is_permanent_denial(reason), reason)


class LedgerAtomicity(unittest.TestCase):
    def test_concurrent_admit_last_slots_are_deterministic(self):
        ledger = RequestLedger(call_limit=5)
        barrier = threading.Barrier(12)

        def admit(_i):
            barrier.wait()
            try:
                return ledger.admit("pi-001")
            except AdmissionDenied as exc:
                return f"denied:{exc}"

        with concurrent.futures.ThreadPoolExecutor(max_workers=12) as executor:
            results = list(executor.map(admit, range(12)))
        admitted = [r for r in results if r.startswith("call-")]
        denied = [r for r in results if r.startswith("denied:")]
        snapshot = ledger.snapshot()
        self.assertEqual(len(admitted), 5)
        self.assertEqual(len(denied), 7)
        self.assertEqual(snapshot["attempted"], 5)
        self.assertTrue(all(r == "denied:llm_calls" for r in denied))

    def test_unknown_usage_retains_reservation(self):
        ledger = RequestLedger(
            call_limit=10, input_limit=2_000_000, input_upper_bound=1_000_000,
            output_limit=4_096, output_limit_enforced=True,
        )
        call = ledger.admit("pi-001")
        ledger.finish(call, status="cancelled", usage=None)
        snapshot = ledger.snapshot()
        self.assertEqual(snapshot["accounted_input_tokens"], 1_000_000)
        self.assertEqual(snapshot["unknown_usage_calls"], 1)
        # 一次未知结算即占满一半预算；预留不被释放。
        with self.assertRaises(AdmissionDenied):
            for _ in range(3):
                ledger.admit("pi-001")


class PermanentExhaustionBlocksUpstream(unittest.TestCase):
    @contextlib.contextmanager
    def proxy(self, *, limit):
        with tempfile.TemporaryDirectory() as folder, FixtureThread() as provider:
            audit = ProxyAudit(Path(folder) / "audit", secrets=[provider.key, "worker-secret"])
            ledger = RequestLedger(call_limit=limit)
            server = ModelProxy(
                ("127.0.0.1", 0),
                upstream_url=f"http://127.0.0.1:{provider.server_port}/v1/chat/completions",
                upstream_key=provider.key,
                model_id="fixture-model",
                worker_tokens={"pi-001": "worker-secret"},
                ledger=ledger,
                audit=audit,
                max_output_tokens=128,
                timeout_seconds=2,
                allow_loopback_http=True,
                cancel_on_exhaustion=True,
            )
            with ProxyThread(server):
                yield server, provider

    def request(self, server):
        body = json.dumps(
            {"model": "fixture-model", "messages": [{"role": "user", "content": "hello"}], "max_tokens": 16}
        ).encode()
        client = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
        try:
            client.request(
                "POST", "/v1/chat/completions", body,
                {"Authorization": "Bearer worker-secret", "Content-Type": "application/json"},
            )
            response = client.getresponse()
            return response.status, response.read()
        finally:
            client.close()

    def wait_done(self, server):
        until = time.monotonic() + 2
        while server.ledger.snapshot()["pending"] and time.monotonic() < until:
            time.sleep(0.01)
        self.assertEqual(server.ledger.snapshot()["pending"], 0)

    def test_exhaustion_then_cli_retries_produce_zero_new_upstream_attempts(self):
        with self.proxy(limit=1) as (server, provider):
            status, _ = self.request(server)
            self.assertEqual(status, 200)
            self.wait_done(server)
            upstream_after_first = len(provider.requests)
            self.assertEqual(upstream_after_first, 1)

            # 模拟 CLI 的自动重试：永久耗尽后再发 5 个请求。
            denied_bodies = []
            for _ in range(5):
                status, raw = self.request(server)
                self.assertEqual(status, 429)
                denied_bodies.append(json.loads(raw))
            # 无任何新 upstream attempt；账本 attempted 不变。
            self.assertEqual(len(provider.requests), 1)
            self.assertEqual(server.ledger.snapshot()["attempted"], 1)
            for body in denied_bodies:
                self.assertEqual(body["error"]["type"], "budget_exhausted")
                self.assertIs(body["error"]["permanent"], True)
                self.assertEqual(body["error"]["message"], "llm_calls")
            # audit 记录永久拒绝，供 runner 终态检测。
            server.audit.flush()
            rows = [
                json.loads(line)
                for line in (server.audit.directory / "requests.jsonl").read_bytes().splitlines()
                if line.strip()
            ]
            denied_rows = [r for r in rows if r["kind"] == "request_denied"]
            self.assertEqual(len(denied_rows), 5)
            self.assertTrue(all(r["permanent"] for r in denied_rows))

    def test_last_slot_competition_is_deterministic_under_cancel_on_exhaustion(self):
        # cancel_on_exhaustion（cloud 合同）下，首个永久拒绝会取消在途请求；
        # 不变量：恰好一个 upstream attempt，其余请求全部 429，胜者 200 或被取消。
        with self.proxy(limit=1) as (server, provider):
            with concurrent.futures.ThreadPoolExecutor(max_workers=6) as executor:
                statuses = [f.result()[0] for f in [executor.submit(self.request, server) for _ in range(6)]]
            self.wait_done(server)
            self.assertLessEqual(len(provider.requests), 1)
            self.assertEqual(server.ledger.snapshot()["attempted"], 1)
            self.assertEqual(statuses.count(429), 5)
            non_denied = [s for s in statuses if s != 429]
            self.assertTrue(all(s in (200, 502) for s in non_denied) and len(non_denied) <= 1)


def _frozen_state(pending=0, exhaustion=None):
    """模拟 w2-s42：state.json 冻结在 exhaustion 之前的快照。"""
    return {
        "audit_failed": False,
        "ledger": {
            "closed_reason": None,
            "metering_failure": None,
            "exhaustion": exhaustion,
            "pending": pending,
            "calls": [],
        },
    }


class PollDetectsPermanentDenial(unittest.TestCase):
    def _make_run(self, state):
        run = FileRun.__new__(FileRun)
        run.bridge = None
        run.lease_failed = False
        run.sandbox = SimpleNamespace(gateway=None)
        run.state = state
        run.rows = []
        run.starts = {}
        run._permanent_denial = None
        run.fault_profile = None
        run.collector = None
        run.writer = None
        return run

    def test_permanent_denial_row_returns_terminal_even_with_frozen_state(self):
        run = self._make_run(_frozen_state())
        rows = [
            {"kind": "request_denied", "worker_id": "pi-002", "reason": "budget_reserved", "permanent": False},
            {"kind": "request_denied", "worker_id": "pi-002", "reason": "input_tokens", "permanent": True},
        ]
        raw = ("\n".join(json.dumps(r) for r in rows) + "\n").encode()

        with contextlib.ExitStack() as stack:
            stack.enter_context(
                mock.patch.object(file_run_module, "read_live_state", lambda _gw: _frozen_state())
            )
            stack.enter_context(
                mock.patch.object(file_run_module, "read_file", lambda _gw, _p, **_k: raw)
            )
            result = run.poll()
        self.assertIsNotNone(run._permanent_denial)
        self.assertEqual(result["budget_type"], "input_tokens")
        self.assertEqual(result["source"], "audit_request_denied")
        self.assertNotIn("limit", result)
        self.assertNotIn("observed", result)

    def test_permanent_denial_carries_audit_limit_and_observed(self):
        run = self._make_run(_frozen_state())
        rows = [{
            "kind": "request_denied",
            "worker_id": "pi-002",
            "reason": "llm_calls",
            "permanent": True,
            "limit": 384,
            "observed": 384,
        }]
        raw = (json.dumps(rows[0]) + "\n").encode()
        with contextlib.ExitStack() as stack:
            stack.enter_context(
                mock.patch.object(file_run_module, "read_live_state", lambda _gw: _frozen_state())
            )
            stack.enter_context(
                mock.patch.object(file_run_module, "read_file", lambda _gw, _p, **_k: raw)
            )
            result = run.poll()
        self.assertEqual(result["budget_type"], "llm_calls")
        self.assertEqual(result["limit"], 384)
        self.assertEqual(result["observed"], 384)
        self.assertNotIn("terminal", result)

    def test_provider_failure_denial_is_not_budget_exhaustion(self):
        run = self._make_run(_frozen_state())
        rows = [{
            "kind": "request_denied",
            "worker_id": "pi-002",
            "reason": "provider_failure",
            "permanent": True,
        }]
        raw = (json.dumps(rows[0]) + "\n").encode()
        with contextlib.ExitStack() as stack:
            stack.enter_context(
                mock.patch.object(file_run_module, "read_live_state", lambda _gw: _frozen_state())
            )
            stack.enter_context(
                mock.patch.object(file_run_module, "read_file", lambda _gw, _p, **_k: raw)
            )
            result = run.poll()
        self.assertEqual(result["terminal"], "provider_stopped")
        self.assertEqual(result["budget_type"], "provider_failure")
        self.assertNotIn("limit", result)
        self.assertNotIn("observed", result)

    def test_temporary_denial_rows_do_not_terminate(self):
        run = self._make_run(_frozen_state())
        rows = [{"kind": "request_denied", "worker_id": "pi-002", "reason": "budget_reserved", "permanent": False}]
        raw = ("\n".join(json.dumps(r) for r in rows) + "\n").encode()
        with contextlib.ExitStack() as stack:
            stack.enter_context(
                mock.patch.object(file_run_module, "read_live_state", lambda _gw: _frozen_state())
            )
            stack.enter_context(
                mock.patch.object(file_run_module, "read_file", lambda _gw, _p, **_k: raw)
            )
            self.assertIsNone(run.poll())

    def test_legacy_denied_rows_without_permanent_flag_still_classified(self):
        # 兼容旧 audit 行（无 permanent 字段）：按 reason 集合判定。
        run = self._make_run(_frozen_state())
        rows = [{"kind": "request_denied", "worker_id": "pi-002", "reason": "cost_usd"}]
        raw = ("\n".join(json.dumps(r) for r in rows) + "\n").encode()
        with contextlib.ExitStack() as stack:
            stack.enter_context(
                mock.patch.object(file_run_module, "read_live_state", lambda _gw: _frozen_state())
            )
            stack.enter_context(
                mock.patch.object(file_run_module, "read_file", lambda _gw, _p, **_k: raw)
            )
            result = run.poll()
        self.assertEqual(result["budget_type"], "cost_usd")

    def test_state_exhaustion_takes_precedence_with_full_details(self):
        exhaustion = {"budget_type": "llm_calls", "limit": 1, "observed": 1}
        run = self._make_run(_frozen_state(exhaustion=exhaustion))
        rows = [{"kind": "request_denied", "worker_id": "pi-002", "reason": "llm_calls", "permanent": True}]
        raw = ("\n".join(json.dumps(r) for r in rows) + "\n").encode()
        with contextlib.ExitStack() as stack:
            stack.enter_context(
                mock.patch.object(file_run_module, "read_live_state", lambda _gw: _frozen_state(exhaustion=exhaustion))
            )
            stack.enter_context(
                mock.patch.object(file_run_module, "read_file", lambda _gw, _p, **_k: raw)
            )
            self.assertEqual(run.poll(), exhaustion)


if __name__ == "__main__":
    unittest.main()
