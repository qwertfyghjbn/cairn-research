import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
import http.client
import time

from experiments.budget.ledger import RequestLedger
from experiments.config import canonical_bytes
from experiments.model_proxy.local_contract import ALLOWED_FILES, LocalInputCounter, require_admission, validate_contract
from experiments.model_proxy.local_provider import local_tool_response, template_messages


def contract():
    files = [{"path": name, "size_bytes": 1, "sha256": "1" * 64} for name in sorted(ALLOWED_FILES)]
    return {"version": "local-transformers-v1", "model_id": "local-qwen2-candidate", "runtime_image": "test/model@sha256:" + "1" * 64,
        "bundle": {"files": files, "sha256": hashlib.sha256(canonical_bytes(files)).hexdigest()}, "adapter_sha256": "1" * 64,
        "context_window": 100, "max_output_tokens": 16, "input_metering": "same-template-tokenizer-before-admission",
        "output_limit": "generate-max-new-tokens", "tools": "qwen-xml-local-functions-v1", "api_cost": None,
        "hardware_cost": None, "provider_supports_seed": False}


class LocalContractTests(unittest.TestCase):
    def test_fixture_and_blocked_admission_never_enable_real_model(self):
        cfg = contract()
        validate_contract(cfg)
        for report in ({"kind": "fixture", "status": "PASSED"},
                       {"kind": "c53-local-model-admission", "status": "BLOCKED", "real_inference": False},
                       {"kind": "c53-local-model-admission", "status": "PASSED", "real_inference": False},
                       {"kind": "c53-local-model-admission", "status": "PASSED", "real_inference": True,
                        "contract_sha256": validate_contract(cfg), "network_mode": "none", "checks": [{"name": "packages-only", "passed": True}]}):
            with self.assertRaises(ValueError):
                require_admission(report, cfg)

    def test_nonfrozen_identity_fake_price_and_fixture_bound_are_rejected(self):
        for key, value in (("runtime_image", "test:latest"), ("api_cost", 0), ("hardware_cost", 0),
                           ("input_metering", "fixture-8192"), ("output_limit", "prompt-only")):
            cfg = contract()
            cfg[key] = value
            with self.assertRaises(ValueError):
                validate_contract(cfg)

    def test_per_request_count_reservation_includes_verified_context(self):
        ledger = RequestLedger(input_limit=20, output_limit=20, input_upper_bound=100, output_limit_enforced=True)
        call = ledger.admit("pi-001", input_upper_bound=12, output_upper_bound=8)
        self.assertEqual(ledger.snapshot()["accounted_input_tokens"], 12)
        ledger.finish(call, status="cancelled")
        self.assertIsNone(ledger.snapshot()["input_tokens"])
        self.assertEqual(ledger.snapshot()["accounted_input_tokens"], 12)
        for count in (-1, True, 101):
            with self.assertRaises(ValueError):
                ledger.admit("pi-001", input_upper_bound=count)

    def test_local_tool_parser_has_no_hosted_function(self):
        response, finish = local_tool_response('<tool_call>{"name":"read","arguments":{"path":"synthetic.txt"}}</tool_call>')
        self.assertEqual(finish, "tool_calls")
        self.assertEqual(response["tool_calls"][0]["function"]["name"], "read")
        with self.assertRaises(ValueError):
            local_tool_response('<tool_call>{"name":"web_search","arguments":{}}</tool_call>')

    def test_pi_text_arrays_and_history_match_local_qwen_template(self):
        messages = [{"role": "user", "content": [{"type": "text", "text": "one"}, {"type": "text", "text": "two"}]},
            {"role": "assistant", "content": None, "tool_calls": [{"id": "one", "type": "function",
                "function": {"name": "read", "arguments": '{"path":"local.txt"}'}}]},
            {"role": "tool", "tool_call_id": "one", "content": "result"}]
        original = copy.deepcopy(messages)
        view = template_messages(messages)
        self.assertEqual(view[0]["content"], "one\ntwo")
        self.assertEqual(view[1]["tool_calls"][0]["function"]["arguments"], {"path": "local.txt"})
        self.assertEqual(messages, original)

    def test_counter_request_and_tokenizer_identity_are_checked(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import threading
        cfg = contract()
        sha = validate_contract(cfg)
        class CounterHandler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass
            def do_POST(self):
                raw = self.rfile.read(int(self.headers["Content-Length"]))
                self.server.raw.append(raw)
                body = json.dumps({"input_tokens": 22, "contract_sha256": self.server.identity,
                    "request_sha256": hashlib.sha256(raw).hexdigest()}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        server = ThreadingHTTPServer(("127.0.0.1", 0), CounterHandler)
        server.raw, server.identity = [], sha
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        try:
            counter = LocalInputCounter(server.server_port, "private", cfg)
            raw = canonical_bytes({"model": cfg["model_id"], "messages": [], "tools": [{"schema": "included"}]})
            self.assertEqual(counter(raw, 16), 22)
            self.assertEqual(server.raw, [raw])
            server.identity = "wrong"
            with self.assertRaises(ValueError):
                counter(raw, 16)
            server.identity = sha
            with self.assertRaises(ValueError):
                counter(raw, 90)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def proxy_case(self, *, mode=None, fail_counter=False):
        # 接线负例使用明确的假服务；该测试不执行、不签发真实推理 admission。
        from experiments.model_proxy.fixture import FixtureThread, FixtureProvider
        from experiments.model_proxy.server import ModelProxy, ProxyThread
        from experiments.model_proxy.audit import ProxyAudit
        raw = canonical_bytes({"model": "fixture-model", "messages": [{"role": "user", "content": "synthetic"}],
                               "max_tokens": 4, "stream": False})
        counted = []
        def count(body, maximum):
            counted.append((body, maximum))
            if fail_counter:
                raise ValueError("tokenizer identity failure")
            return 7
        ledger = RequestLedger(call_limit=1, input_limit=10, output_limit=4, input_upper_bound=100, output_limit_enforced=True)
        with tempfile.TemporaryDirectory() as directory, FixtureThread(FixtureProvider(mode=mode)) as provider:
            proxy = ModelProxy(("127.0.0.1", 0), upstream_url=f"http://127.0.0.1:{provider.server_port}/v1/chat/completions",
                upstream_key="fixture-upstream-key", model_id="fixture-model", worker_tokens={"pi-001": "worker-private"},
                ledger=ledger, audit=ProxyAudit(Path(directory) / "audit"), max_output_tokens=4, timeout_seconds=2,
                allow_loopback_http=True, offline_policy=True, input_counter=count, require_usage=True)
            with ProxyThread(proxy):
                client = http.client.HTTPConnection("127.0.0.1", proxy.server_port, timeout=3)
                client.request("POST", "/v1/chat/completions", raw, {"Authorization": "Bearer worker-private"})
                response = client.getresponse()
                status, body = response.status, response.read()
                client.close()
                until = time.monotonic() + 2
                while ledger.snapshot()["pending"] and time.monotonic() < until:
                    time.sleep(0.01)
            self.assertEqual(counted, [(raw, 4)])
            return status, body, ledger.snapshot(), list(provider.requests), raw

    def test_gateway_uses_verified_count_before_hard_budget_forwarding(self):
        status, body, state, requests, raw = self.proxy_case()
        self.assertEqual(status, 200)
        self.assertEqual(requests[0]["body"], raw)
        self.assertEqual(state["calls"][0]["reservation"]["input_tokens"], 7)
        self.assertEqual(state["input_tokens"], 7)
        self.assertEqual(state["output_tokens"], 3)
        self.assertIsNone(state["cost_usd"])

    def test_untrusted_counter_never_forwards_inference(self):
        status, body, state, requests, raw = self.proxy_case(fail_counter=True)
        self.assertEqual(status, 502)
        self.assertFalse(requests)
        self.assertEqual(state["attempted"], 0)
        self.assertEqual(state["closed_reason"], "provider_failure")

    def test_required_usage_missing_closes_admission_and_keeps_unknown(self):
        status, body, state, requests, raw = self.proxy_case(mode="no-usage")
        self.assertEqual(status, 200)
        self.assertEqual(state["calls"][0]["status"], "failed")
        self.assertIsNone(state["input_tokens"])
        self.assertIsNone(state["cost_usd"])
        self.assertEqual(state["accounted_input_tokens"], 7)
        self.assertEqual(state["closed_reason"], "provider_failure")


if __name__ == "__main__":
    unittest.main()
