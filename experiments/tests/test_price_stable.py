"""无过期稳定价格表协议：纯本地，不访问 Provider。"""
import copy
from decimal import Decimal
import unittest
from unittest.mock import patch

from experiments.budget.pricing import DEEPSEEK_ROUND1_TABLE, DEEPSEEK_STABLE_TABLE, DeepSeekPrice, price_for
from experiments.budget.ledger import AdmissionDenied, RequestLedger
from experiments.config import CONFIG_ROOT, profile

FUTURE = '2027-06-01T00:00:00+00:00'


class StablePriceTests(unittest.TestCase):
    def test_config_file_matches_frozen_constant(self):
        # JSON 文件与代码常量必须逐值相等，防止配置漂移出已核验合同。
        self.assertEqual(profile('prices', 'deepseek-stable', CONFIG_ROOT), DEEPSEEK_STABLE_TABLE)

    def test_stable_table_has_no_upper_validity_bound(self):
        price = DeepSeekPrice(DEEPSEEK_STABLE_TABLE)
        self.assertTrue(price.valid_at(FUTURE))
        self.assertTrue(price.valid_at(DEEPSEEK_STABLE_TABLE['verified_utc']))
        self.assertFalse(price.valid_at('2026-10-04T00:00:00+00:00'))

    def test_historical_tables_keep_expiry_semantics(self):
        self.assertFalse(price_for(DEEPSEEK_ROUND1_TABLE).valid_at(FUTURE))

    def test_ledger_admits_beyond_old_expiry_with_stable_table(self):
        stable = RequestLedger(call_limit=128, input_upper_bound=1048576, output_limit_enforced=True,
            price=price_for(DEEPSEEK_STABLE_TABLE))
        expired = RequestLedger(call_limit=128, input_upper_bound=1048576, output_limit_enforced=True,
            price=price_for(DEEPSEEK_ROUND1_TABLE))
        with patch('experiments.budget.ledger.utc_now', return_value=FUTURE):
            stable.admit('worker', output_upper_bound=2048)
            with self.assertRaises(AdmissionDenied):
                expired.admit('worker', output_upper_bound=2048)

    def test_stable_rates_and_settlement_match_round1_verification(self):
        stable, round1 = price_for(DEEPSEEK_STABLE_TABLE), price_for(DEEPSEEK_ROUND1_TABLE)
        self.assertEqual(stable.amount(1048576, 2048), round1.amount(1048576, 2048))
        self.assertEqual(stable.amount(1048576, 2048), Decimal('0.3170304'))
        usage = {"input_tokens": 10, "output_tokens": 2, "total_tokens": 12,
                 "details": {"prompt_cache_hit_tokens": 4, "prompt_cache_miss_tokens": 6,
                             "prompt_tokens_details": {"cached_tokens": 4}}}
        # 2026-10-04 为周日，且晚于两表的核验时间，谷时费率对两表均可判定。
        weekend = ('2026-10-04T12:00:00+00:00', '2026-10-04T12:00:02+00:00')
        self.assertEqual(stable.settlement(usage, *weekend), round1.settlement(usage, *weekend))
        self.assertEqual(stable.settlement(usage, *weekend)[0], Decimal('0.000002112'))

    def test_tampered_stable_table_rejected(self):
        changed = copy.deepcopy(DEEPSEEK_STABLE_TABLE)
        changed['peak']['output'] = '0'
        with self.assertRaises(ValueError):
            price_for(changed)


if __name__ == '__main__':
    unittest.main()
