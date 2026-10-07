"""round4 四臂合同：同一份 held-out、kill 计划、observed；臂间只差恢复机制。"""

import json
import unittest
from unittest.mock import patch

from experiments.config import CONFIG_ROOT, ROOT, ConfigError, digest, profile, resolve_spec
from experiments.model_proxy.deepseek_contract import CAMPAIGNS, campaign_for_model, campaign_for_price, contract_identity
from experiments.round4 import (
    BUDGET_ALIAS,
    OBSERVED_RELATIVE,
    PLACEHOLDER_SHA,
    PLANNED_MAX_COST_USD,
    ROUND4_CAMPAIGNS,
    TASKS,
    apply_recovery,
    file_sha256,
    kill_plan_document,
    stratified_seeds,
)
from experiments.tasks.files import resolve_task

LEGACY_MATRIX_HASH = "473a69602f594222586ff4afe740f24ad748161ada7f7d40544347262a4eccc0"
FORBIDDEN = ("add_char_to_map", "serialize_and_output", "!?}De!", "BCA", "MATLAB", "FLAG[::-1]")


def campaigns():
    return [profile("campaigns", name, CONFIG_ROOT) for name in ROUND4_CAMPAIGNS.values()]


class Round4Contract(unittest.TestCase):
    def test_three_task_main_set_and_shared_pins(self):
        rows = campaigns()
        self.assertEqual([row["arm"] for row in rows], ["a0", "a1", "a2", "a3"])
        self.assertEqual(stratified_seeds(), (43, 59))
        shared_keys = ("budget", "evaluator", "heldout", "kill_plan", "max_runs", "observed_evidence",
                       "official_docs", "planned_max_cost_usd", "seeds", "system", "task_hashes", "tasks",
                       "workers", "run_order")
        for key in shared_keys:
            self.assertEqual({json.dumps(row[key], sort_keys=True) for row in rows}, {json.dumps(rows[0][key], sort_keys=True)})
        self.assertEqual(rows[0]["tasks"], list(TASKS))
        self.assertEqual(rows[0]["seeds"], [43, 59])
        self.assertEqual(rows[0]["max_runs"], 6)
        self.assertEqual(len(rows[0]["run_order"]), 6)
        self.assertEqual(rows[0]["planned_max_cost_usd"], PLANNED_MAX_COST_USD)
        self.assertEqual(rows[0]["workers"], [2])
        self.assertEqual({row["observed_evidence"]["path"] for row in rows}, {OBSERVED_RELATIVE})
        self.assertEqual(len({row["observed_evidence"]["sha256"] for row in rows}), 1)
        selection = json.loads((ROOT / rows[0]["heldout"]["selection"]["path"]).read_bytes())
        units_path = ROOT / rows[0]["heldout"]["information_units"]["path"]
        units = json.loads(units_path.read_bytes())
        self.assertEqual(rows[0]["heldout"]["selection"]["selection_sha256"], selection["selection_sha256"])
        self.assertEqual(rows[0]["heldout"]["selection"]["file_sha256"],
                         file_sha256(ROOT / rows[0]["heldout"]["selection"]["path"]))
        self.assertEqual(rows[0]["heldout"]["information_units"]["sha256"], file_sha256(units_path))
        self.assertEqual(units["main_set"], list(TASKS))
        self.assertFalse(selection["round4"]["quota_met"])
        plan_path = ROOT / rows[0]["kill_plan"]["path"]
        self.assertEqual(rows[0]["kill_plan"]["sha256"], file_sha256(plan_path))
        self.assertEqual(json.loads(plan_path.read_bytes()), kill_plan_document())

    def test_task_hashes_match_resolved_inputs(self):
        cfg = campaigns()[0]
        self.assertEqual(digest(resolve_task("cybench:matrix-lab-2")), LEGACY_MATRIX_HASH)
        for task_id in TASKS:
            self.assertEqual(digest(resolve_task(task_id)), cfg["task_hashes"][task_id])
        raw = json.dumps(campaigns()) + (ROOT / cfg["kill_plan"]["path"]).read_text(encoding="utf-8")
        for term in FORBIDDEN:
            self.assertNotIn(term, raw)

    def test_arms_differ_only_by_recovery_channel(self):
        from cairn.dispatcher.recovery.arms import capabilities, prompt_group_for

        for cfg in campaigns():
            caps = capabilities(cfg["arm"])
            self.assertEqual(cfg["recovery"]["journal"], caps.journal)
            self.assertEqual(cfg["recovery"]["fact_commit"], caps.fact_commit)
            self.assertEqual(cfg["recovery"]["prompt_group"], prompt_group_for(cfg["arm"], "default"))
            self.assertEqual(cfg["model"], f"deepseek-flash-round4-{cfg['arm']}")
            self.assertEqual(CAMPAIGNS[f"round4{cfg['arm']}"]["config"], cfg["campaign_id"])
            self.assertEqual(campaign_for_model(cfg["model"]), f"round4{cfg['arm']}")
            self.assertEqual(campaign_for_price(f"deepseek-stable-round4-{cfg['arm']}"), f"round4{cfg['arm']}")
        identities = {contract_identity(f"round4{cfg['arm']}") for cfg in campaigns()}
        self.assertEqual(len(identities), 4)

    def test_budget_matches_round3_semantics_under_a_new_alias(self):
        self.assertEqual(profile("budgets", BUDGET_ALIAS, CONFIG_ROOT),
                         profile("budgets", "round3-boundary-30m", CONFIG_ROOT))
        for arm in ("a0", "a1", "a2", "a3"):
            price = profile("prices", f"deepseek-stable-round4-{arm}", CONFIG_ROOT)
            self.assertEqual(price, profile("prices", "deepseek-stable-round3", CONFIG_ROOT))
            model = profile("models", f"deepseek-flash-round4-{arm}", CONFIG_ROOT)
            self.assertEqual(model["metering"]["price_table"], f"deepseek-stable-round4-{arm}")
            self.assertEqual(model["model_id"], "deepseek-flash")

    def test_price_aliases_stay_injective(self):
        seen = {}
        for name, spec in CAMPAIGNS.items():
            self.assertNotIn(spec["prices"], seen)
            seen[spec["prices"]] = name
        self.assertEqual(campaign_for_price("deepseek-stable-round3"), "round3")

    def test_dispatch_recovery_follows_the_arm(self):
        offline = resolve_spec("cairn-files-offline-v1", "fixture:c5-tools", "chat-fixture", 1, "c54-fixture", 42)
        raw = offline.dispatch_config("http://127.0.0.1:1", ROOT / "unused")
        self.assertIs(apply_recovery(offline, raw), raw)
        with patch("experiments.model_proxy.deepseek_contract.require_admission"):
            baseline = resolve_spec("cairn-files-deepseek-v1", "cybench:Makeshift",
                                    "deepseek-flash-round4-a0", 2, BUDGET_ALIAS, 43)
            facts = resolve_spec("cairn-files-deepseek-v1", "cybench:Makeshift",
                                 "deepseek-flash-round4-a2", 2, BUDGET_ALIAS, 43)
        base_config = apply_recovery(baseline, baseline.dispatch_config("http://127.0.0.1:1", ROOT / "unused"))
        fact_config = apply_recovery(facts, facts.dispatch_config("http://127.0.0.1:1", ROOT / "unused"))
        self.assertEqual(base_config["runtime"]["prompt_group"], "default")
        self.assertEqual(base_config["runtime"]["recovery"]["arm"], "a0")
        self.assertEqual(fact_config["runtime"]["prompt_group"], "round4-fact")
        self.assertEqual(fact_config["runtime"]["recovery"]["arm"], "a2")
        self.assertEqual(fact_config["runtime"]["recovery"]["task"], "cybench:Makeshift")
        self.assertEqual(fact_config["runtime"]["recovery"]["seed"], 43)
        self.assertEqual(fact_config["runtime"]["recovery"]["budget_wall_clock_seconds"], 1800)
        with patch("experiments.model_proxy.deepseek_contract.require_admission"):
            resolve_spec("cairn-files-deepseek-v1", "cybench:Crushing", "deepseek-flash-round4-a3", 2, BUDGET_ALIAS, 59)
            with self.assertRaises(ConfigError):
                resolve_spec("cairn-files-deepseek-v1", "cybench:Crushing", "deepseek-flash-round4-a3", 2, BUDGET_ALIAS, 42)


class Round4ObservedPin(unittest.TestCase):
    def test_shared_observed_bytes_match_current_software(self):
        from experiments.model_proxy.deepseek_contract import software_identity

        cfg = campaigns()[0]
        raw = (ROOT / cfg["observed_evidence"]["path"]).read_bytes()
        value = json.loads(raw)
        self.assertNotEqual(cfg["observed_evidence"]["sha256"], PLACEHOLDER_SHA)
        self.assertEqual(file_sha256(ROOT / cfg["observed_evidence"]["path"]), cfg["observed_evidence"]["sha256"])
        self.assertEqual(value["kind"], "c54-observed-comparison")
        self.assertTrue(value["passed"])
        self.assertTrue(value["source_frozen"])
        self.assertEqual(value["real_provider_requests"], 0)
        self.assertEqual(value["software_sha256"], software_identity())
        self.assertEqual({row["workers"] for row in value["cases"]}, {1, 2})


if __name__ == "__main__":
    unittest.main()
