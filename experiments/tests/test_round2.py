"""round2 冻结合同：stable 价格表、campaign 钉与接线；不访问 Provider。"""
import hashlib
import json
from unittest.mock import patch
import unittest

from experiments.budget.pricing import DEEPSEEK_STABLE_TABLE
from experiments.config import CONFIG_ROOT, ROOT, ConfigError, profile, resolve_spec
from experiments.model_proxy.deepseek_contract import (CAMPAIGNS, campaign_for_model, campaign_for_price,
                                                       contract_identity, require_observed)

ROUND1_TASK_HASH = "473a69602f594222586ff4afe740f24ad748161ada7f7d40544347262a4eccc0"


class Round2Tests(unittest.TestCase):
    def test_campaign_registry_pins(self):
        cfg = profile('campaigns', 'round2-files-v1', CONFIG_ROOT)
        model = profile('models', cfg['model'], CONFIG_ROOT)
        budget = profile('budgets', cfg['budget'], CONFIG_ROOT)
        self.assertEqual(cfg['model'], 'deepseek-flash-round2')
        self.assertEqual(model['metering']['price_table'], 'deepseek-stable')
        self.assertEqual(budget['price_table_version'], DEEPSEEK_STABLE_TABLE['version'])
        self.assertEqual(CAMPAIGNS['round2']['model'], cfg['model'])
        self.assertEqual(campaign_for_model('deepseek-flash-round2'), 'round2')
        self.assertEqual(campaign_for_price('deepseek-stable'), 'round2')
        self.assertEqual(campaign_for_price('deepseek-20261004-round1'), 'round1')

    def test_resolved_spec_uses_stable_table_and_frozen_task(self):
        with patch('experiments.model_proxy.deepseek_contract.require_admission'):
            spec = resolve_spec('cairn-files-deepseek-v1', 'cybench:matrix-lab-2',
                                'deepseek-flash-round2', 2, 'round2-files-30m', 42)
        self.assertEqual(spec.model['metering']['price_table'], 'deepseek-stable')
        self.assertEqual(spec.model['metering']['resolved_price_table'], DEEPSEEK_STABLE_TABLE)
        self.assertEqual(spec.budget['price_table_version'], DEEPSEEK_STABLE_TABLE['version'])
        # 任务环境与 round1 相同（matrix-lab-2 未变）
        self.assertEqual(spec.task_hash, ROUND1_TASK_HASH)

    def test_frozen_conditions_reject_changes(self):
        defaults = dict(system='cairn-files-deepseek-v1', task='cybench:matrix-lab-2',
                        model='deepseek-flash-round2', workers=1, budget='round2-files-30m', seed=42)
        with patch('experiments.model_proxy.deepseek_contract.require_admission'):
            resolve_spec(**defaults)
            for change in ({'workers': 3}, {'seed': 99}, {'budget': 'round1-files-30m'},
                           {'model': 'deepseek-flash-round1'}, {'task': 'fixture:deepseek-file'}):
                with self.subTest(change=change), self.assertRaises(ConfigError):
                    resolve_spec(**{**defaults, **change})

    def test_budget_change_invalidates_round2_contract(self):
        before = contract_identity('round2')
        from experiments.model_proxy import deepseek_contract
        real_profile = deepseek_contract.profile

        def changed(kind, alias, root):
            cfg = real_profile(kind, alias, root)
            if kind == 'budgets' and alias == 'round2-files-30m':
                cfg['llm_calls'] += 1
            return cfg

        with patch.object(deepseek_contract, 'profile', side_effect=changed):
            self.assertNotEqual(before, contract_identity('round2'))

    def test_round1_identity_unchanged_by_round2_wiring(self):
        # 历史布尔调用与新命名调用给出同一 round1 合同哈希。
        self.assertEqual(contract_identity(True), contract_identity('round1'))

    def test_observed_evidence_pin_matches_bytes(self):
        # 身份时效由 require_admission 运行时现场校验；此处只钉永久不变量：钉 == 字节。
        cfg = profile('campaigns', 'round2-files-v1', CONFIG_ROOT)
        raw = (ROOT / cfg['observed_evidence']['path']).read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), cfg['observed_evidence']['sha256'])
        self.assertEqual(json.loads(raw)['kind'], 'c54-observed-comparison')


if __name__ == '__main__':
    unittest.main()
