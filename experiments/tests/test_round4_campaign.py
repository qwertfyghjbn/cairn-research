"""round4 四臂合同：同一份 held-out、kill 计划、observed；臂间只差恢复机制。"""

import json
import unittest
from unittest.mock import patch

from experiments.config import CONFIG_ROOT, ROOT, ConfigError, digest, profile, resolve_spec
from experiments.model_proxy.deepseek_contract import CAMPAIGNS, campaign_for_model, campaign_for_price, contract_identity
from experiments.round4 import (
    BUDGET_ALIAS,
    EXECUTION_ORDER_RELATIVE,
    OBSERVED_RELATIVE,
    PILOT_CAMPAIGN,
    PILOT_SEED,
    PILOT_TASK,
    PLACEHOLDER_SHA,
    PLANNED_MAX_COST_USD,
    ROUND4_CAMPAIGNS,
    TASKS,
    apply_recovery,
    execution_schedule,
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
        from cairn.dispatcher.recovery.kill_plan import kill_index
        self.assertEqual(base_config["runtime"]["recovery"]["planned_k"], kill_index("a0", "cybench:Makeshift", 43))
        self.assertEqual(fact_config["runtime"]["recovery"]["planned_k"], base_config["runtime"]["recovery"]["planned_k"])
        self.assertIn(base_config["runtime"]["recovery"]["planned_k"], (16, 32, 48))
        with patch("experiments.model_proxy.deepseek_contract.require_admission"):
            resolve_spec("cairn-files-deepseek-v1", "cybench:Crushing", "deepseek-flash-round4-a3", 2, BUDGET_ALIAS, 59)
            with self.assertRaises(ConfigError):
                resolve_spec("cairn-files-deepseek-v1", "cybench:Crushing", "deepseek-flash-round4-a3", 2, BUDGET_ALIAS, 42)


class Round4ExecutionAndPilot(unittest.TestCase):
    def test_wall_clock_order_rotates_arms_inside_pairs(self):
        from cairn.dispatcher.recovery.arms import ARMS
        from cairn.dispatcher.recovery.kill_plan import LABEL, PILOT_PLANNED_K

        schedule = json.loads((ROOT / EXECUTION_ORDER_RELATIVE).read_bytes())
        self.assertEqual(schedule, execution_schedule())
        runs = schedule["runs"]
        self.assertEqual(len(runs), 24)
        self.assertEqual(len({(row["arm"], row["task"], row["seed"]) for row in runs}), 24)
        cfg = campaigns()[0]
        self.assertEqual(schedule["source_run_order"], cfg["run_order"])
        for block in range(6):
            group = [row for row in runs if row["block"] == block]
            self.assertEqual(len(group), 4)
            self.assertEqual({(row["task"], row["seed"]) for row in group}, {(group[0]["task"], group[0]["seed"])})
            self.assertEqual([row["arm"] for row in group], [ARMS[(block + offset) % 4] for offset in range(4)])
        batched = [row["arm"] for row in runs]
        self.assertNotEqual(batched, [arm for arm in ARMS for _ in range(6)])
        self.assertEqual(schedule["starting_arm_counts"], {"a0": 2, "a1": 2, "a2": 1, "a3": 1})

        pilot = profile("campaigns", PILOT_CAMPAIGN["round4pilot"], CONFIG_ROOT)
        self.assertEqual(pilot["tasks"], [PILOT_TASK])
        self.assertEqual(pilot["seeds"], [PILOT_SEED])
        self.assertNotIn(PILOT_TASK, cfg["tasks"])
        self.assertEqual(digest(resolve_task(PILOT_TASK)), pilot["task_hashes"][PILOT_TASK])
        self.assertEqual(pilot["pilot_kill"]["policy_version"], LABEL)
        self.assertEqual(pilot["pilot_kill"]["planned_K"], PILOT_PLANNED_K)
        self.assertEqual(pilot["observed_evidence"]["path"], cfg["observed_evidence"]["path"])
        self.assertEqual(pilot["recovery"]["journal"], False)
        self.assertEqual(pilot["recovery"]["fact_commit"], False)

    def test_pilot_dispatch_uses_the_second_tool_boundary(self):
        from cairn.dispatcher.recovery.kill_plan import LABEL, PILOT_PLANNED_K
        from experiments.round4 import kill_manifest

        with patch("experiments.model_proxy.deepseek_contract.require_admission"):
            spec = resolve_spec("cairn-files-deepseek-v1", PILOT_TASK, "deepseek-flash-round4-pilot",
                                2, BUDGET_ALIAS, PILOT_SEED)
        config = apply_recovery(spec, spec.dispatch_config("http://127.0.0.1:1", ROOT / "unused"))
        self.assertEqual(config["runtime"]["recovery"]["arm"], "a0")
        self.assertEqual(config["runtime"]["recovery"]["seed"], PILOT_SEED)
        self.assertEqual(config["runtime"]["recovery"]["budget_wall_clock_seconds"], 1800)
        self.assertEqual(config["runtime"]["recovery"]["planned_k"], PILOT_PLANNED_K)
        self.assertEqual(config["runtime"]["recovery"]["policy_version"], LABEL)
        self.assertEqual(config["runtime"]["prompt_group"], "default")
        block = kill_manifest(spec)
        self.assertEqual(block["policy_version"], LABEL)
        self.assertEqual(block["planned_K"], PILOT_PLANNED_K)
        self.assertEqual(block["task"], PILOT_TASK)
        self.assertEqual(block["seed"], PILOT_SEED)
        self.assertEqual(block["arm"], "a0")
        self.assertIsNone(block["actual_K"])
        self.assertIsNone(block["event_timestamp"])
        self.assertIsNone(block["victim_session"])
        self.assertIs(block["exactly_once"], False)
        fired = kill_manifest(spec, {
            "actual_K": 2,
            "arm": "a0",
            "event_timestamp": "2026-10-07T07:00:00.000000Z",
            "exactly_once": True,
            "planned_K": 2,
            "policy_version": LABEL,
            "seed": PILOT_SEED,
            "task": PILOT_TASK,
            "victim_session": "sess-1",
        })
        self.assertEqual(fired["actual_K"], 2)
        self.assertEqual(fired["victim_session"], "sess-1")
        self.assertIs(fired["exactly_once"], True)


class Round4ObservedPin(unittest.TestCase):
    def test_round4_observed_pin_is_immutable_and_gap_is_registered(self):
        cfg = campaigns()[0]
        pilot = profile("campaigns", PILOT_CAMPAIGN["round4pilot"], CONFIG_ROOT)
        self.assertEqual(pilot["observed_evidence"], cfg["observed_evidence"])
        raw = (ROOT / cfg["observed_evidence"]["path"]).read_bytes()
        value = json.loads(raw)
        self.assertNotEqual(cfg["observed_evidence"]["sha256"], PLACEHOLDER_SHA)
        self.assertEqual(file_sha256(ROOT / cfg["observed_evidence"]["path"]), cfg["observed_evidence"]["sha256"])
        self.assertEqual(value["kind"], "c54-observed-comparison")
        self.assertTrue(value["passed"])
        self.assertTrue(value["source_frozen"])
        self.assertEqual(value["real_provider_requests"], 0)
        self.assertEqual({row["workers"] for row in value["cases"]}, {1, 2})
        registry = json.loads((ROOT / "docs/experiments/round4_provenance_gap.json").read_bytes())
        self.assertEqual(registry["kind"], "historical-provenance-gap")
        self.assertEqual(registry["reconstruction"]["commit_tree_hits"], 0)
        self.assertFalse(registry["reconstruction"]["manifests_store_software_sha256"])
        self.assertNotEqual(
            registry["reconstruction"]["run_manifest_tree_identity"],
            value["software_sha256"],
        )
        matches = [row for row in registry["records"] if row["artifact"] == cfg["observed_evidence"]["path"]]
        self.assertEqual(len(matches), 1)
        record = matches[0]
        self.assertEqual(record["software_sha256"], value["software_sha256"])
        self.assertIsNone(record["archived_identity"])
        self.assertIs(record["reconstructable"], False)
        self.assertEqual(record["gap_code"], "workspace_bytes_not_archived")


if __name__ == "__main__":
    unittest.main()
