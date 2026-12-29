"""固定出口的受控故障检查；不请求公网。"""

import base64
import json
import threading
import unittest
from unittest.mock import patch
from experiments.model_proxy.deepseek_bridge import DeepSeekBridge, MAX_BODY, MAX_MAILBOX_FILE, freeze_request
from experiments.budget.ledger import RequestLedger, AdmissionDenied


def request(**extra):
    return json.dumps({"model": "deepseek-flash", "messages": [{"role": "user", "content": "test"}],
        "max_tokens": 2, **extra}).encode()


class FixedEndpointTests(unittest.TestCase):
    def test_frozen_thinking_and_usage(self):
        value = json.loads(freeze_request(request(stream=True)))
        self.assertEqual(value["thinking"], {"type": "disabled"})
        self.assertEqual(value["stream_options"], {"include_usage": True})

    def test_output_alias_is_converted_to_official_max_tokens(self):
        payload=json.loads(request());payload['max_completion_tokens']=payload.pop('max_tokens')
        value=json.loads(freeze_request(json.dumps(payload).encode()))
        self.assertEqual(value['max_tokens'],2)
        self.assertNotIn('max_completion_tokens',value)
        payload['max_tokens']=2
        with self.assertRaises(ValueError):freeze_request(json.dumps(payload).encode())

    def test_network_extensions_rejected(self):
        for extra in ({"url": "https://example.invalid"}, {"thinking": {"type": "enabled"}}, {"seed": 42},
                      {"tools": [{"type": "web_search"}]}, {"messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "https://example.invalid"}}]}]}):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                freeze_request(request(**extra))

    def test_size_and_model_and_output_rejected(self):
        for raw in (b"x" * (MAX_BODY + 1), request(model="other"), request(max_tokens=2049)):
            with self.assertRaises(ValueError):
                freeze_request(raw)

    def test_mailbox_file_limit_covers_largest_frozen_request(self):
        # DRAIN 的上限若与 MAX_BODY 脱钩，请求会先过 freeze_request 再在出口容器被拒。
        body = base64.b64encode(b"x" * MAX_BODY).decode()
        mailbox_file = json.dumps({"id": "a" * 32, "body": body})
        self.assertLessEqual(len(mailbox_file), MAX_MAILBOX_FILE)

    def test_shared_output_budget_unknown_reservation(self):
        ledger = RequestLedger(call_limit=2, output_limit=4, output_limit_enforced=True)
        first = ledger.admit("a", output_upper_bound=2)
        second = ledger.admit("b", output_upper_bound=2)
        ledger.finish(first, status="cancelled")
        ledger.finish(second, status="failed")
        with self.assertRaises(AdmissionDenied):
            ledger.admit("c", output_upper_bound=1)
        self.assertEqual(ledger.snapshot()["accounted_output_tokens"], 4)
        self.assertIsNone(ledger.snapshot()["output_tokens"])

    def test_missing_and_excess_usage_close_ledger(self):
        for usage in (None, {"input_tokens": 1, "output_tokens": 3, "total_tokens": 4}):
            ledger = RequestLedger(call_limit=1, output_limit=2, output_limit_enforced=True)
            call = ledger.admit("a", output_upper_bound=2)
            ledger.finish(call, status="completed", usage=usage)
            self.assertEqual(ledger.snapshot()["closed_reason"], "provider_failure")

    def run_bridge(self, connection_factory, *, cancel=False, limit=1, timeout=0.1):
        bridge = DeepSeekBridge(None, "test-key", call_limit=limit, timeout=timeout)
        control = {"cancel": threading.Event(), "connection": None}
        if cancel:
            control["cancel"].set()
        sent = []
        with patch("experiments.model_proxy.deepseek_bridge.http.client.HTTPSConnection", connection_factory), \
             patch("experiments.runtime.file_run.put_file", side_effect=lambda *args: sent.append(json.loads(args[-1]))):
            bridge.forward("a" * 32, {"body": base64.b64encode(request()).decode()}, control)
        return bridge, sent

    def test_no_automatic_retry_provider_error_or_redirect(self):
        for status in (429, 500, 302):
            class Connection:
                sock = None
                def __init__(self, *args, **kwargs):
                    self.reads = 0
                    self.status = status
                    self.args = args
                def connect(self): pass
                def request(self, method, path, body, headers):
                    self.path = path
                def getresponse(self): return self
                def getheader(self, *_args): return "application/json"
                def read1(self, *_args):
                    self.reads += 1
                    return b'{}' if self.reads == 1 else b''
                def close(self): pass
            bridge, sent = self.run_bridge(Connection)
            self.assertEqual(bridge.attempted, 1)
            self.assertEqual(sent[0]["status"], status)
            self.assertIsNone(bridge.records[0]["usage"])

    def test_cancel_before_connect_never_calls_api(self):
        def forbidden(*_args, **_kwargs):
            self.fail("取消后不应连接")
        bridge, sent = self.run_bridge(forbidden, cancel=True)
        self.assertEqual(bridge.attempted, 0)
        self.assertEqual(sent, [])

    def test_timeout_retains_unknown_usage(self):
        class TimeoutConnection:
            sock = None
            def __init__(self, *_args, **_kwargs): pass
            def connect(self): raise TimeoutError()
            def close(self): pass
        bridge, sent = self.run_bridge(TimeoutConnection)
        self.assertEqual(bridge.attempted, 1)
        self.assertEqual(sent[0]["status"], 502)
        self.assertIsNone(bridge.records[0]["usage"])

    def test_cancel_inflight_socket_survives_http_connection_close_header(self):
        connected, release = threading.Event(), threading.Event()
        class Socket:
            def shutdown(self, *_args): release.set()
        class BlockingConnection:
            def __init__(self, *_args, **_kwargs): self.sock = Socket()
            def connect(self): pass
            def request(self, *_args): pass
            def getresponse(self):
                # HTTPConnection 会在 Connection: close 响应后将自身 sock 清空。
                self.sock = None
                connected.set()
                return self
            status = 200
            def getheader(self, *_args): return "text/event-stream"
            def read1(self, *_args):
                if not release.wait(2): raise TimeoutError()
                raise ConnectionAbortedError()
            def close(self): pass
        bridge = DeepSeekBridge(None, "test-key", call_limit=1)
        control = {"cancel": threading.Event(), "connection": None}
        with patch("experiments.model_proxy.deepseek_bridge.http.client.HTTPSConnection", BlockingConnection), \
             patch("experiments.runtime.file_run.put_file") as publish:
            thread = threading.Thread(target=bridge.forward,
                args=("a" * 32, {"body": base64.b64encode(request()).decode()}, control))
            thread.start()
            self.assertTrue(connected.wait(1))
            bridge.abort(control)
            thread.join(timeout=1)
            self.assertFalse(thread.is_alive())
            publish.assert_not_called()
        self.assertIsNone(bridge.records[0]["usage"])

    def test_failure_retry_attempts_share_bridge_limit(self):
        class BrokenConnection:
            sock = None
            def __init__(self, *_args, **_kwargs): pass
            def connect(self): raise TimeoutError()
            def close(self): pass
        bridge = DeepSeekBridge(None, "test-key", call_limit=1)
        with patch("experiments.model_proxy.deepseek_bridge.http.client.HTTPSConnection", side_effect=BrokenConnection) as factory, \
             patch("experiments.runtime.file_run.put_file"):
            for number in range(2):
                bridge.forward(str(number) * 32, {"body": base64.b64encode(request()).decode()},
                    {"cancel": threading.Event(), "connection": None})
        self.assertEqual(factory.call_count, 1)
        self.assertEqual(bridge.attempted, 1)

    def test_controlled_after_headers_faults_and_before_send(self):
        class Socket:
            def shutdown(self,*_args):pass
        class Connection:
            status=200
            def __init__(self,*_args,**_kwargs):self.sock=Socket()
            def connect(self):pass
            def request(self,*_args):pass
            def getresponse(self):return self
            def getheader(self,*_args):return 'text/event-stream'
            def close(self):pass
        for fault in ('before-send','timeout','cli-retry'):
            bridge=DeepSeekBridge(None,'test-key',call_limit=1,fault_profile=fault)
            control={'cancel':threading.Event(),'connection':None}
            with patch('experiments.model_proxy.deepseek_bridge.http.client.HTTPSConnection',Connection) as factory, patch('experiments.runtime.file_run.put_file'):
                bridge.forward('f'*32,{'body':base64.b64encode(request()).decode()},control)
            row=bridge.records[0]
            self.assertIsNone(row['usage'])
            if fault=='before-send':
                self.assertFalse(row['transmission_started']);self.assertEqual(bridge.attempted,0)
            else:
                self.assertTrue(row['provider_received']);self.assertEqual(row['provider_http_status'],200)
                self.assertTrue(row['connection_closed']);self.assertEqual(bridge.ledger.snapshot()['unknown_usage_calls'],1)

    def test_mailbox_replay_cannot_start_second_upstream(self):
        class BrokenConnection:
            sock=None
            def __init__(self,*_args,**_kwargs):pass
            def connect(self):raise TimeoutError()
            def close(self):pass
        bridge=DeepSeekBridge(None,'test-key',call_limit=2)
        with patch('experiments.model_proxy.deepseek_bridge.http.client.HTTPSConnection',side_effect=BrokenConnection) as factory, patch('experiments.runtime.file_run.put_file'):
            for _ in range(2):
                bridge.forward('f'*32,{'body':base64.b64encode(request()).decode()},{'cancel':threading.Event(),'connection':None})
        self.assertEqual(factory.call_count,1)
        self.assertEqual(bridge.ledger.snapshot()['attempted'],1)


if __name__ == "__main__":
    unittest.main()
