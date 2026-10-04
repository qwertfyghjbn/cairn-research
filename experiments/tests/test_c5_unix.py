"""Unix 传输保留字节、唯一预算准入与断线取消的本机回归。"""

import contextlib
import http.client
import json
from pathlib import Path
import socket
import tempfile
import time
import unittest

from experiments.budget.ledger import RequestLedger
from experiments.model_proxy.audit import ProxyAudit
from experiments.model_proxy.fixture import FixtureThread, USAGE
from experiments.model_proxy.server import ProxyThread, UnixModelProxy


@unittest.skipUnless(hasattr(socket, "AF_UNIX"), "Unix transport needs Linux/WSL")
class UnixProxyTests(unittest.TestCase):
    @contextlib.contextmanager
    def proxy(self):
        with tempfile.TemporaryDirectory(prefix="c5-") as folder, FixtureThread() as provider:
            path = str(Path(folder) / "model.sock")
            ledger = RequestLedger(call_limit=4)
            server = UnixModelProxy(path, upstream_url=f"http://127.0.0.1:{provider.server_port}/v1/chat/completions",
                upstream_key=provider.key, model_id="fixture-model", worker_tokens={"pi-001": "secret"},
                ledger=ledger, audit=ProxyAudit(Path(folder) / "audit"), max_output_tokens=128,
                timeout_seconds=2, allow_loopback_http=True, offline_policy=True)
            with ProxyThread(server):
                yield server, provider, path

    def connection(self, path):
        connection = http.client.HTTPConnection("local-model-proxy", timeout=3)
        connection.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        connection.sock.settimeout(3)
        connection.sock.connect(path)
        return connection

    def wait_done(self, server):
        until = time.monotonic() + 2
        while server.ledger.snapshot()["pending"] and time.monotonic() < until:
            time.sleep(0.01)
        self.assertEqual(server.ledger.snapshot()["pending"], 0)

    def test_sse_request_and_response_identity(self):
        with self.proxy() as (server, provider, path):
            raw = json.dumps({"model": "fixture-model", "messages": [{"role": "user", "content": "synthetic"}],
                "stream": True, "max_completion_tokens": 16, "store": False, "stream_options": {"include_usage": True}}).encode()
            connection = self.connection(path)
            try:
                connection.request("POST", "/v1/chat/completions", raw, {"Authorization": "Bearer secret"})
                response = connection.getresponse()
                received = response.read()
                self.assertEqual(response.status, 200)
                self.assertTrue(received.endswith(b"data: [DONE]\r\n\r\n"))
            finally:
                connection.close()
            self.wait_done(server)
            self.assertEqual(provider.requests[0]["body"], raw)
            server.audit.flush()
            ref = json.loads((server.audit.directory / "requests.jsonl").read_bytes().splitlines()[-1])["response"]
            self.assertEqual((server.audit.directory / ref["path"]).read_bytes(), received)
            self.assertEqual(server.ledger.snapshot()["attempted"], 1)
            self.assertEqual(server.ledger.snapshot()["input_tokens"], USAGE["prompt_tokens"])
            self.assertEqual(server.ledger.snapshot()["output_tokens"], USAGE["completion_tokens"])

    def test_hosted_tool_rejected_before_budget_admission(self):
        with self.proxy() as (server, provider, path):
            payload = {"model": "fixture-model", "messages": [], "max_tokens": 16, "tools": [{"type": "web_search"}]}
            with contextlib.closing(self.connection(path)) as connection:
                connection.request("POST", "/v1/chat/completions", json.dumps(payload), {"Authorization": "Bearer secret"})
                response = connection.getresponse()
                self.assertEqual(response.status, 400)
                response.read()
            self.assertEqual(server.ledger.snapshot()["attempted"], 0)
            self.assertEqual(provider.requests, [])

    def test_disconnected_unix_client_cancels_upstream(self):
        with self.proxy() as (server, _provider, path):
            payload = {"model": "fixture-model", "messages": [{"role": "user", "content": "fixture:stall"}], "max_tokens": 16}
            connection = self.connection(path)
            connection.request("POST", "/v1/chat/completions", json.dumps(payload), {"Authorization": "Bearer secret"})
            until = time.monotonic() + 1
            while not server.ledger.snapshot()["pending"] and time.monotonic() < until:
                time.sleep(0.01)
            self.assertEqual(server.ledger.snapshot()["pending"], 1)
            connection.close()
            self.wait_done(server)
            call = server.ledger.snapshot()["calls"][0]
            self.assertEqual(call["status"], "cancelled")
            self.assertIsNone(server.ledger.snapshot()["input_tokens"])


if __name__ == "__main__":
    unittest.main()
