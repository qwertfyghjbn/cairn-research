"""正式预算安全边界：不访问 Docker、题目答案或 Provider。"""
import copy
from decimal import Decimal
import unittest
from unittest.mock import patch
from experiments.budget.ledger import RequestLedger, AdmissionDenied
from experiments.budget.pricing import DEEPSEEK_TABLE, DEEPSEEK_ROUND1_TABLE, price_for
from experiments.config import CONFIG_ROOT, profile, resolve_spec, ConfigError
from experiments.model_proxy.deepseek_contract import contract_identity


class Round1Tests(unittest.TestCase):
    def test_new_price_does_not_extend_historical_contract(self):
        stamp = '2026-10-04T01:00:00+00:00'
        self.assertFalse(price_for(DEEPSEEK_TABLE).valid_at(stamp))
        self.assertTrue(price_for(DEEPSEEK_ROUND1_TABLE).valid_at(stamp))
        changed = copy.deepcopy(DEEPSEEK_ROUND1_TABLE)
        changed['peak']['output'] = '0'
        with self.assertRaises(ValueError):
            price_for(changed)

    def test_formal_unknown_calls_cannot_bypass_total_input_or_cost(self):
        budget = profile('budgets', 'round1-files-30m', CONFIG_ROOT)
        ledger = RequestLedger(call_limit=budget['llm_calls'], input_limit=budget['input_tokens'],
            output_limit=budget['output_tokens'], cost_limit=budget['cost_usd'], input_upper_bound=1048576,
            output_limit_enforced=True, price=price_for(DEEPSEEK_ROUND1_TABLE))
        with patch('experiments.budget.ledger.utc_now', return_value='2026-10-04T01:00:00+00:00'):
            for i in range(15):
                call = ledger.admit(str(i % 2), output_upper_bound=2048)
                ledger.finish(call, status='cancelled')
            with self.assertRaises(AdmissionDenied):
                ledger.admit('extra', output_upper_bound=2048)
        state = ledger.snapshot()
        self.assertEqual(state['unknown_usage_calls'], 15)
        self.assertIsNone(state['cost_usd'])
        self.assertLessEqual(Decimal(state['accounted_cost_usd']), Decimal('5'))

    def test_expired_new_price_rejected_before_sending(self):
        ledger = RequestLedger(call_limit=128, input_upper_bound=1048576, output_limit_enforced=True,
            price=price_for(DEEPSEEK_ROUND1_TABLE))
        with patch('experiments.budget.ledger.utc_now', return_value=DEEPSEEK_ROUND1_TABLE['expires_utc']):
            with self.assertRaises(AdmissionDenied):
                ledger.admit('worker', output_upper_bound=2048)
        self.assertEqual(ledger.snapshot()['attempted'], 0)

    def test_frozen_conditions_reject_budget_workers_seed_and_task_changes(self):
        defaults = dict(system='cairn-files-deepseek-v1', task='cybench:matrix-lab-2',
                        model='deepseek-flash-round1', workers=2, budget='round1-files-30m', seed=42)
        with patch('experiments.model_proxy.deepseek_contract.require_admission'):
            for change in ({'workers': 3}, {'seed': 99}, {'budget': 'c56-concurrent'}, {'task': 'fixture:deepseek-file'}):
                with self.subTest(change=change), self.assertRaises(ConfigError):
                    resolve_spec(**{**defaults, **change})

    def test_budget_change_invalidates_admission_contract(self):
        before = contract_identity(True)
        from experiments.model_proxy import deepseek_contract
        real_profile = deepseek_contract.profile
        def changed(kind, alias, root):
            cfg = real_profile(kind, alias, root)
            if kind == 'budgets' and alias == 'round1-files-30m':
                cfg['llm_calls'] += 1
            return cfg
        with patch.object(deepseek_contract, 'profile', side_effect=changed):
            self.assertNotEqual(before, contract_identity(True))


if __name__ == '__main__':
    unittest.main()
