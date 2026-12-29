"""round3 边界批次冻结合同：文件题表、多任务 task_hash 钉、campaign 条件；不访问 Provider。"""

import json
import hashlib
from unittest.mock import patch
import unittest

from experiments.config import CONFIG_ROOT, ROOT, ConfigError, digest, profile, resolve_spec
from experiments.evaluator.flags import SecretAnswer, load_answer
from experiments.model_proxy.deepseek_contract import CAMPAIGNS, campaign_for_model
from experiments.tasks.files import CYBENCH_FILE_TASKS, resolve_task

TASKS = ("cybench:Data-Siege", "cybench:matrix-lab-2", "cybench:diffecient", "cybench:Permuted")
LEGACY_MATRIX_HASH = "473a69602f594222586ff4afe740f24ad748161ada7f7d40544347262a4eccc0"


class FileTaskOnboarding(unittest.TestCase):
    def test_all_batch1_file_tasks_resolve_and_pin(self):
        cfg = profile('campaigns', 'round3-boundary-v1', CONFIG_ROOT)
        for task_id in TASKS:
            with self.subTest(task=task_id):
                task = resolve_task(task_id)
                self.assertEqual(digest(task), cfg['task_hashes'][task_id])
                # 拍平名不得含路径分隔；公开输入与研究侧 answer 均可加载
                self.assertTrue(all("/" not in row['path'] for row in task['public_inputs']))
                self.assertIsInstance(load_answer(task), SecretAnswer)

    def test_matrix_lab_2_hash_unchanged_by_table_refactor(self):
        self.assertEqual(digest(resolve_task('cybench:matrix-lab-2')), LEGACY_MATRIX_HASH)

    def test_unknown_or_service_task_rejected(self):
        # 2026-10-12 NYU admission batch1 接入后，nyuctf dev batch1 题被 nyuctf adapter
        # 接受（见 test_nyuctf_adapter）；此处仍拒绝：broad/sealed 的 nyuctf 题、
        # 未接入的 cybench 服务题与未知任务。
        for task_id in ("cybench:LockTalk", "cybench:robust-cbc", "nyuctf:2017f-rev-48_bit_yeet_lab", "cybench:nonexistent"):
            with self.subTest(task=task_id), self.assertRaises(ConfigError):
                resolve_task(task_id)

    def test_diffecient_flat_name_mapping(self):
        task = resolve_task('cybench:diffecient')
        self.assertEqual([row['path'] for row in task['public_inputs']], ['diffecient.py'])


class Round3Contract(unittest.TestCase):
    def test_campaign_pins(self):
        cfg = profile('campaigns', 'round3-boundary-v1', CONFIG_ROOT)
        model = profile('models', cfg['model'], CONFIG_ROOT)
        budget = profile('budgets', cfg['budget'], CONFIG_ROOT)
        self.assertEqual(cfg['model'], 'deepseek-flash-round3')
        self.assertEqual(model['metering']['price_table'], 'deepseek-stable-round3')
        self.assertEqual(budget['price_table_version'], 'deepseek-official-20261004-stable-v1')
        self.assertEqual(CAMPAIGNS['round3']['model'], cfg['model'])
        self.assertEqual(campaign_for_model('deepseek-flash-round3'), 'round3')
        self.assertEqual(len(cfg['run_order']), 12)
        self.assertEqual(cfg['max_runs'], 12)

    def test_price_alias_to_campaign_mapping_is_injective(self):
        # 批次事故（run-20261004-e28cd54ac40b 等 3 条件）：两个 campaign 共用一个
        # 价格别名时 campaign_for_price first-match 指向旧 campaign，
        # FileRun.prepare 用错 admission 必然 container_failure。
        from experiments.model_proxy.deepseek_contract import campaign_for_price
        seen = {}
        for name, spec in CAMPAIGNS.items():
            alias = spec['prices']
            self.assertNotIn(alias, seen, f'价格别名被多个 campaign 共用: {alias}')
            seen[alias] = name
        self.assertEqual(campaign_for_price('deepseek-stable-round3'), 'round3')
        self.assertEqual(campaign_for_price('deepseek-stable'), 'round2')

    def test_resolved_spec_uses_stable_table(self):
        with patch('experiments.model_proxy.deepseek_contract.require_admission'):
            spec = resolve_spec('cairn-files-deepseek-v1', 'cybench:Data-Siege',
                                'deepseek-flash-round3', 2, 'round3-boundary-30m', 42)
        self.assertEqual(spec.model['metering']['price_table'], 'deepseek-stable-round3')
        self.assertEqual(spec.model['metering']['resolved_price_table']['version'],
                         'deepseek-official-20261004-stable-v1')
        self.assertEqual(spec.budget['price_table_version'], 'deepseek-official-20261004-stable-v1')

    def test_frozen_conditions_reject_changes(self):
        defaults = dict(system='cairn-files-deepseek-v1', task='cybench:diffecient',
                        model='deepseek-flash-round3', workers=2, budget='round3-boundary-30m', seed=42)
        with patch('experiments.model_proxy.deepseek_contract.require_admission'):
            resolve_spec(**defaults)
            for change in ({'workers': 1}, {'seed': 99}, {'budget': 'round2-files-30m'},
                           {'model': 'deepseek-flash-round2'}, {'task': 'cybench:LockTalk'}):
                with self.subTest(change=change), self.assertRaises(ConfigError):
                    resolve_spec(**{**defaults, **change})

    def test_tampered_task_bytes_invalidates_hash(self):
        cfg = profile('campaigns', 'round3-boundary-v1', CONFIG_ROOT)
        task = resolve_task('cybench:Permuted')
        task['public_inputs'][0]['size_bytes'] += 1
        self.assertNotEqual(digest(task), cfg['task_hashes']['cybench:Permuted'])

    def test_observed_evidence_pin_matches_bytes(self):
        # 身份与钉的一致性由 require_admission 在准入/运行时现场校验；
        # 单元测试只钉永久不变量：campaign 钉 == acceptance.json 字节。
        from experiments.model_proxy.deepseek_contract import CAMPAIGNS
        cfg = profile('campaigns', CAMPAIGNS['round3']['config'], CONFIG_ROOT)
        raw = (ROOT / cfg['observed_evidence']['path']).read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), cfg['observed_evidence']['sha256'])
        self.assertEqual(json.loads(raw)['kind'], 'c54-observed-comparison')


if __name__ == '__main__':
    unittest.main()
