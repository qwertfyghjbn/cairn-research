"""缓存/分时费用与并发硬预算：全部为受控证据，不连接 Provider。"""
from decimal import Decimal
import json
import threading
import unittest
from unittest.mock import patch
from experiments.budget.pricing import DEEPSEEK_TABLE, DeepSeekPrice
from experiments.budget.ledger import RequestLedger, AdmissionDenied
from experiments.model_proxy.deepseek_bridge import input_bound


def usage(hit=4, miss=6, out=2):
    return {"input_tokens": hit + miss, "output_tokens": out, "total_tokens": hit+miss+out,
            "details": {"prompt_cache_hit_tokens": hit, "prompt_cache_miss_tokens": miss,
                        "prompt_tokens_details": {"cached_tokens": hit}}}


class BudgetContractTests(unittest.TestCase):
    def setUp(self):
        # 历史合同测试固定在其有效期；测试不随运行当天到期而改变含义。
        clock = patch('experiments.budget.ledger.utc_now', return_value='2026-10-03T00:00:00+00:00')
        clock.start()
        self.addCleanup(clock.stop)

    def price(self):
        return DeepSeekPrice(DEEPSEEK_TABLE)

    def ledger(self, **kwargs):
        return RequestLedger(input_upper_bound=1048576, output_limit_enforced=True, price=self.price(), **kwargs)

    def test_official_ceiling_covers_transformed_history_and_schema(self):
        body = {"model":"deepseek-flash", "max_tokens":2, "stream":True,
                "messages":[{"role":"system","content":"x"*100}, {"role":"assistant","content":None,
                "tool_calls":[{"id":"t","type":"function","function":{"name":"read","arguments":'{"path":"x"}'}}]},
                {"role":"tool","tool_call_id":"t","content":"汉字"*100}],
                "tools":[{"type":"function","function":{"name":"read","parameters":{"type":"object","properties":{"path":{"type":"string"}}}}}]}
        self.assertEqual(input_bound(json.dumps(body).encode()), 1048576)

    def test_peak_worst_reservation(self):
        self.assertEqual(self.price().amount(1048576,2048), Decimal('0.3170304'))

    def test_known_weekend_cache_tariff(self):
        amount,basis = self.price().settlement(usage(), '2026-10-03T00:00:00+00:00','2026-10-03T00:00:02+00:00')
        self.assertEqual(amount,Decimal('0.000002112'))

    def test_lab_upstream_rewrites_model_and_target(self):
        import os
        from experiments.model_proxy.deepseek_bridge import apply_lab_model, lab_upstream
        body = b'{"model":"deepseek-flash","max_tokens":8,"messages":[],"thinking":{"type":"disabled"}}'
        with patch.dict(os.environ, {"EXPERIMENT_LAB_UPSTREAM": "http://172.27.144.1:18765/v1/chat/completions",
                                      "EXPERIMENT_LAB_MODEL": "DeepSeek-V4-Pro"}, clear=False):
            self.assertEqual(lab_upstream(), ("http", "172.27.144.1", 18765, "/v1/chat/completions"))
            rewritten = json.loads(apply_lab_model(body))
            self.assertEqual(rewritten["model"], "DeepSeek-V4-Pro")
            self.assertNotIn("thinking", rewritten)
        with patch.dict(os.environ, {"EXPERIMENT_LAB_UPSTREAM": "", "EXPERIMENT_LAB_MODEL": ""}, clear=False):
            self.assertIsNone(lab_upstream())
            self.assertEqual(json.loads(apply_lab_model(body))["model"], "deepseek-flash")

    def test_missing_cache_fields_settle_as_full_miss(self):
        plain = {"input_tokens": 10, "output_tokens": 2, "total_tokens": 12,
                 "details": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}}
        amount, basis = self.price().settlement(plain, '2026-10-03T00:00:00+00:00', '2026-10-03T00:00:02+00:00')
        self.assertEqual(amount, Decimal('0.0000027'))
        self.assertEqual(basis, 'provider_usage_off_peak_tariff; invoice_unverified')

    def test_peak_window_settles_actual_usage_at_peak_tariff(self):
        price=self.price()
        with patch.object(price,'valid_at',return_value=True):
            for a,b in [('2026-10-02T00:59:59+00:00','2026-10-02T01:00:01+00:00'),
                        ('2026-10-02T02:00:00+00:00','2026-10-02T02:00:02+00:00')]:
                amount,basis=price.settlement(usage(),a,b)
                self.assertEqual(amount,Decimal('0.000004224'))
                self.assertEqual(basis,'provider_usage_peak_tariff; invoice_unverified')

    def test_anomalous_cache_retains_cost_reserve(self):
        for malformed in ({'prompt_cache_hit_tokens':True,'prompt_cache_miss_tokens':9},
                          {'prompt_cache_hit_tokens':4,'prompt_cache_miss_tokens':5},
                          {'prompt_cache_hit_tokens':4,'prompt_cache_miss_tokens':6,'prompt_tokens_details':{'cached_tokens':5}}):
            ledger=self.ledger(call_limit=2,input_limit=2097152,cost_limit=1)
            call=ledger.admit('a',output_upper_bound=2)
            ledger.finish(call,status='completed',usage={**usage(),'details':malformed})
            value=ledger.snapshot()
            self.assertIsNone(value['cost_usd'])
            self.assertEqual(value['accounted_cost_usd'],value['retained_cost_reservation_usd'])

    def test_failed_cancelled_missing_usage_retains_all(self):
        for status in ('failed','cancelled','completed'):
            ledger=self.ledger(call_limit=1,input_limit=1048576,output_limit=2,cost_limit=1)
            call=ledger.admit('a',output_upper_bound=2)
            ledger.finish(call,status=status)
            value=ledger.snapshot()
            self.assertIsNone(value['cost_usd'])
            self.assertIsNone(value['input_tokens'])
            self.assertEqual(value['accounted_input_tokens'],1048576)
            self.assertEqual(value['unknown_usage_calls'],1)

    def test_final_slot_race_for_each_budget(self):
        for limits in ({'call_limit':1},{'input_limit':1048576},{'output_limit':2},{'cost_limit':0.3145752}):
            ledger=self.ledger(**limits)
            barrier=threading.Barrier(8); successes=[]; denied=[]
            def contend(i):
                barrier.wait()
                try: successes.append(ledger.admit(str(i),output_upper_bound=2))
                except AdmissionDenied as exc: denied.append(str(exc))
            threads=[threading.Thread(target=contend,args=(i,)) for i in range(8)]
            for t in threads:t.start()
            for t in threads:t.join()
            self.assertEqual(len(successes),1)
            self.assertEqual(len(denied),7)

    def test_duplicate_identity_and_finish_rejected(self):
        ledger=self.ledger(call_limit=2)
        call=ledger.admit('a',output_upper_bound=2,request_id='same')
        with self.assertRaises(AdmissionDenied):ledger.admit('a',output_upper_bound=2,request_id='same')
        ledger.finish(call,status='cancelled')
        with self.assertRaises(ValueError):ledger.finish(call,status='cancelled')

    def test_expired_price_denied_before_admission(self):
        ledger=self.ledger(call_limit=1)
        with patch('experiments.budget.ledger.utc_now',return_value='2026-10-04T00:00:00+00:00'):
            with self.assertRaises(AdmissionDenied):ledger.admit('a',output_upper_bound=2)
        self.assertEqual(ledger.snapshot()['attempted'],0)

    def test_permanent_exhaustion_cancels_inflight_with_reservation(self):
        import socket,time
        from experiments.tests.test_model_proxy import ProxyTests
        harness=ProxyTests()
        with harness.proxy(limit=1,timeout=3) as (server,provider):
            server.cancel_on_exhaustion=True
            body=json.dumps({'model':'fixture-model','max_tokens':16,'messages':[{'role':'user','content':'fixture:stall'}]}).encode()
            client=socket.create_connection(('127.0.0.1',server.server_port))
            client.sendall(b'POST /v1/chat/completions HTTP/1.1\r\nHost: localhost\r\nAuthorization: Bearer worker-secret\r\nContent-Length: '+str(len(body)).encode()+b'\r\n\r\n'+body)
            until=time.monotonic()+1
            while not provider.requests and time.monotonic()<until:time.sleep(.01)
            self.assertTrue(provider.requests)
            self.assertEqual(harness.request(server)[0],429)
            harness.wait_done(server,timeout=4)
            value=server.ledger.snapshot()
            self.assertEqual(value['calls'][0]['status'],'cancelled')
            self.assertIsNone(value['input_tokens'])
            self.assertEqual(value['attempted'],1)
            self.assertEqual(len(provider.requests),1)
            client.close()


if __name__ == '__main__':unittest.main()
