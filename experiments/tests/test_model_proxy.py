import concurrent.futures
import contextlib
import http.client
import json
from pathlib import Path
import socket
import tempfile
import time
import unittest

from experiments.budget.ledger import AdmissionDenied, RequestLedger
from experiments.model_proxy.audit import ProxyAudit
from experiments.model_proxy.fixture import FixtureThread, TEXT, USAGE
from experiments.model_proxy.server import ModelProxy, ProxyThread


class ProxyTests(unittest.TestCase):
    @contextlib.contextmanager
    def proxy(self, *, limit=None, timeout=2, deadline=None):
        with tempfile.TemporaryDirectory() as folder, FixtureThread() as provider:
            audit = ProxyAudit(Path(folder) / "audit", secrets=[provider.key, "worker-secret"])
            ledger = RequestLedger(call_limit=limit, deadline_ns=deadline)
            server = ModelProxy(("127.0.0.1", 0), upstream_url=f"http://127.0.0.1:{provider.server_port}/v1/chat/completions",
                                upstream_key=provider.key, model_id="fixture-model", worker_tokens={"pi-001": "worker-secret"},
                                ledger=ledger, audit=audit, max_output_tokens=128, timeout_seconds=timeout,
                                allow_loopback_http=True)
            with ProxyThread(server):
                yield server, provider

    def request(self, server, *, prompt="hello", stream=False, key="worker-secret", model="fixture-model", path="/v1/chat/completions"):
        body = json.dumps({"model": model, "messages": [{"role": "user", "content": prompt}],
                           "stream": stream, "max_tokens": 16}).encode()
        client = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
        try:
            client.request("POST", path, body, {"Authorization": "Bearer " + key, "Content-Type": "application/json"})
            response = client.getresponse()
            return response.status, response.read(), body, response.getheader("Retry-After")
        finally:
            client.close()

    def wait_done(self, server, timeout=2):
        until = time.monotonic() + timeout
        while server.ledger.snapshot()["pending"] and time.monotonic() < until:
            time.sleep(0.01)
        self.assertEqual(server.ledger.snapshot()["pending"], 0)

    def test_json_body_and_usage_are_preserved(self):
        with self.proxy() as (server, provider):
            status, raw, sent, _ = self.request(server)
            self.wait_done(server)
            self.assertEqual(status, 200)
            self.assertEqual(provider.requests[0]["body"], sent)
            self.assertTrue(provider.requests[0]["authorized"])
            self.assertEqual(json.loads(raw)["usage"], USAGE)
            self.assertEqual(server.ledger.snapshot()["input_tokens"], 7)
            self.assertIsNone(server.ledger.snapshot()["cost_usd"])

    def test_stream_fragments_crlf_and_usage(self):
        with self.proxy() as (server, _provider):
            status, raw, _, _ = self.request(server, stream=True)
            self.wait_done(server)
            self.assertEqual(status, 200)
            self.assertIn(b"\r\n\r\n", raw)
            self.assertTrue(raw.endswith(b"data: [DONE]\r\n\r\n"))
            self.assertEqual(server.ledger.snapshot()["output_tokens"], 3)
            server.audit.flush()
            ref = json.loads((server.audit.directory / "requests.jsonl").read_bytes().splitlines()[-1])["response"]
            self.assertEqual((server.audit.directory / ref["path"]).read_bytes(), raw)

    def test_missing_usage_is_unknown(self):
        with self.proxy() as (server, _provider):
            self.request(server, prompt="fixture:no-usage")
            self.wait_done(server)
            self.assertIsNone(server.ledger.snapshot()["input_tokens"])

    def test_truncated_stream_is_not_completed(self):
        with self.proxy() as (server, _provider):
            self.request(server, prompt="fixture:truncated", stream=True)
            self.wait_done(server)
            self.assertEqual(server.ledger.snapshot()["completed"], 0)
            self.assertIsNone(server.ledger.snapshot()["input_tokens"])

    def test_error_forwarded_without_retry_and_second_attempt_charged(self):
        with self.proxy() as (server, provider):
            for _ in range(2):
                status, raw, _, retry = self.request(server, prompt="fixture:503")
                self.assertEqual((status, retry), (503, "1"))
                self.assertIn(b"fixture provider error", raw)
            self.wait_done(server)
            self.assertEqual(len(provider.requests), 2)
            self.assertEqual(server.ledger.snapshot()["attempted"], 2)
            self.assertEqual(server.ledger.snapshot()["completed"], 0)

    def test_auth_model_and_endpoint_rejected_before_upstream(self):
        with self.proxy() as (server, provider):
            self.assertEqual(self.request(server, key="wrong")[0], 401)
            self.assertEqual(self.request(server, model="other")[0], 400)
            self.assertEqual(self.request(server, path="/v1/responses")[0], 404)
            self.assertEqual(provider.requests, [])
            self.assertEqual(server.ledger.snapshot()["attempted"], 0)

    def test_concurrent_last_call_is_atomic(self):
        with self.proxy(limit=1) as (server, provider):
            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
                statuses = list(executor.map(lambda _: self.request(server)[0], range(8)))
            self.wait_done(server)
            self.assertEqual(statuses.count(200), 1)
            self.assertEqual(statuses.count(429), 7)
            self.assertEqual(len(provider.requests), 1)

    def test_deadline_and_explicit_close_reject_admission(self):
        with self.proxy(deadline=time.monotonic_ns() - 1) as (server, provider):
            self.assertEqual(self.request(server)[0], 429)
            self.assertEqual(provider.requests, [])
        with self.proxy() as (server, provider):
            server.cancel_all("budget_exhausted")
            self.assertEqual(self.request(server)[0], 429)
            self.assertEqual(provider.requests, [])

    def test_absolute_timeout_cancels_stalled_request(self):
        with self.proxy(timeout=0.3) as (server, _provider):
            started = time.monotonic()
            self.assertEqual(self.request(server, prompt="fixture:stall")[0], 502)
            self.wait_done(server)
            self.assertLess(time.monotonic() - started, 1.5)
            self.assertIsNone(server.ledger.snapshot()["input_tokens"])

    def test_disconnect_cancels_upstream(self):
        with self.proxy(timeout=3) as (server, provider):
            client = socket.create_connection(("127.0.0.1", server.server_port))
            body = json.dumps({"model": "fixture-model", "max_tokens": 16,
                               "messages": [{"role": "user", "content": "fixture:stall"}]}).encode()
            client.sendall(b"POST /v1/chat/completions HTTP/1.1\r\nHost: localhost\r\nAuthorization: Bearer worker-secret\r\nContent-Length: " +
                           str(len(body)).encode() + b"\r\n\r\n" + body)
            until = time.monotonic() + 1
            while not provider.requests and time.monotonic() < until:
                time.sleep(0.01)
            client.shutdown(socket.SHUT_RDWR)
            client.close()
            self.wait_done(server, timeout=4)
            self.assertEqual(server.ledger.snapshot()["calls"][0]["status"], "cancelled")

    def test_audit_secrets_redacted_and_failure_closes_admission(self):
        with self.proxy() as (server, provider):
            self.request(server, prompt="worker-secret " + provider.key)
            self.wait_done(server)
            for path in server.audit.directory.iterdir():
                raw = path.read_bytes()
                self.assertNotIn(b"worker-secret", raw)
                self.assertNotIn(provider.key.encode(), raw)
            server.audit.failed = True
            self.assertEqual(self.request(server)[0], 503)
            self.assertEqual(len(provider.requests), 1)

    def test_ledger_rejects_double_settlement(self):
        ledger = RequestLedger(call_limit=1)
        call = ledger.admit("pi-001")
        ledger.finish(call, status="failed")
        with self.assertRaises(ValueError):
            ledger.finish(call, status="completed")
        with self.assertRaises(AdmissionDenied):
            ledger.admit("pi-002")


if __name__ == "__main__":
    unittest.main()
