"""nyu-admission campaign 冻结合同：18 题钉、无台账 admission、观测链就绪（零 API）。"""

import hashlib
import json
import unittest

from experiments.config import CONFIG_ROOT, ROOT, digest, profile
from experiments.model_proxy.deepseek_contract import CAMPAIGNS, campaign_for_model, campaign_for_price
from experiments.tasks.nyuctf import NYUCTF_BATCH1, resolve_task

CAMPAIGN_KEY = "nyuadmission"
CONFIG_ALIAS = "nyu-admission-v1"
OBSERVED_RELATIVE = "smoke-results/20261015-c54-writeback/acceptance.json"
SEEDS = [43, 44, 59]


def campaign():
    return profile("campaigns", CONFIG_ALIAS, CONFIG_ROOT)


class NyuAdmissionContract(unittest.TestCase):
    def test_campaign_registered_and_injective(self):
        self.assertIn(CAMPAIGN_KEY, CAMPAIGNS)
        self.assertEqual(CAMPAIGNS[CAMPAIGN_KEY]["config"], CONFIG_ALIAS)
        self.assertEqual(campaign_for_price(CAMPAIGNS[CAMPAIGN_KEY]["prices"]), CAMPAIGN_KEY)
        self.assertEqual(campaign_for_model(CAMPAIGNS[CAMPAIGN_KEY]["model"]), CAMPAIGN_KEY)
        model = profile("models", CAMPAIGNS[CAMPAIGN_KEY]["model"], CONFIG_ROOT)
        self.assertEqual(model["metering"]["price_table"], CAMPAIGNS[CAMPAIGN_KEY]["prices"])

    def test_task_set_is_frozen_batch1(self):
        cfg = campaign()
        self.assertEqual(cfg["tasks"], sorted(NYUCTF_BATCH1))
        self.assertEqual(len(cfg["tasks"]), 18)
        self.assertNotIn("task_hash", cfg)
        for task_id, task_hash in cfg["task_hashes"].items():
            self.assertEqual(digest(resolve_task(task_id)), task_hash)

    def test_budget_workers_seeds_grid(self):
        cfg = campaign()
        self.assertEqual(cfg["seeds"], SEEDS)
        self.assertEqual(cfg["workers"], [2])
        self.assertEqual(cfg["budget"], "nyu-admission-45m")
        self.assertEqual(cfg["max_runs"], 18 * len(SEEDS))
        names = cfg["run_order"]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(sorted(names), sorted(
            f"{tid.split(':', 1)[1]}-w2-s{seed}" for seed in SEEDS for tid in cfg["tasks"]))
        budget = profile("budgets", cfg["budget"], CONFIG_ROOT)
        self.assertEqual(budget["wall_clock_seconds"], 2700)
        self.assertGreater(budget["llm_calls"], 0)
        self.assertGreater(budget["cost_usd"], 0)

    def test_no_ledger_admission(self):
        # 无台账 admission：不得携带 hypothesis_ledger 配置。
        self.assertNotIn("hypothesis_ledger", campaign())

    def test_observed_evidence_pinned(self):
        evidence = campaign()["observed_evidence"]
        self.assertEqual(evidence["path"], OBSERVED_RELATIVE)
        acceptance = ROOT / OBSERVED_RELATIVE
        self.assertTrue(acceptance.is_file())
        raw = acceptance.read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), evidence["sha256"])
        value = json.loads(raw)
        self.assertTrue(value["passed"] and value["source_frozen"])
        self.assertEqual(value["real_provider_requests"], 0)

    def test_official_docs_evidence_pinned(self):
        docs = campaign()["official_docs"]
        path = ROOT / docs["path"]
        if path.is_file():
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), docs["sha256"])

    def test_registry_rows_admission_pool(self):
        # resolve_task 已在内部核验 registry 行；这里显式断言 18 题的池身份。
        registry = json.loads((ROOT / "docs/benchmarks/BENCHMARK_TASK_REGISTRY_V1.json").read_bytes())
        rows = {row["task_id"]: row for row in registry["tasks"]}
        for task_id in campaign()["tasks"]:
            row = rows[task_id]
            self.assertEqual(row["split"], "diagnostic_dev_pool")
            self.assertEqual(row["diagnostic_status"], "candidate_batch1")


if __name__ == "__main__":
    unittest.main()
