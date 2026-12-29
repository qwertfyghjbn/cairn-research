"""fc2 pilot 合同：A2 臂上 Fact-commit v1 vs v2，按题配对 kill policy。"""

from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from cairn.dispatcher.recovery.arms import capabilities, prompt_group_for
from cairn.dispatcher.recovery.kill_plan import LABEL as ROUND4_LABEL
from cairn.dispatcher.recovery.round4b_kill import LABEL as ROUND4B_LABEL
from experiments.config import CONFIG_ROOT, ROOT, digest, profile, resolve_spec
from experiments.deepseek_admission import controlled_tests
from experiments.fc2 import (
    EXECUTION_ORDER_RELATIVE,
    FC2_ARM,
    FC2_CAMPAIGNS,
    FC2_TASKS,
    KILL_PLAN_RELATIVE,
    KILL_POLICY_BY_TASK,
    OBSERVED_RELATIVE,
    execution_schedule,
    expected_kill_policy,
    kill_plan_document,
    planned_k,
    policy_for,
)
from experiments.model_proxy.deepseek_contract import CAMPAIGNS, campaign_for_price
from experiments.round4 import (
    BUDGET_ALIAS,
    KillPolicyError,
    PLACEHOLDER_SHA,
    apply_recovery,
    check_kill_policy,
    file_sha256,
    run_names,
)
from experiments.tasks.files import resolve_task


def campaigns():
    return [profile("campaigns", name, CONFIG_ROOT) for name in FC2_CAMPAIGNS.values()]


class Fc2Contract(unittest.TestCase):
    def test_contract_pair_is_frozen(self):
        rows = campaigns()
        self.assertEqual([row["campaign_id"] for row in rows], ["fc2-f1-pilot", "fc2-f2-pilot"])
        self.assertEqual([row["fact_commit_version"] for row in rows], ["v1", "v2"])
        caps = capabilities(FC2_ARM)
        for row in rows:
            self.assertEqual(row["arm"], "a2")
            self.assertEqual(row["tasks"], list(FC2_TASKS))
            self.assertEqual(row["seeds"], [43, 59])
            self.assertEqual(row["max_runs"], 4)
            self.assertEqual(row["workers"], [2])
            self.assertEqual(row["budget"], BUDGET_ALIAS)
            self.assertEqual(row["run_order"], run_names([43, 59], FC2_TASKS))
            self.assertEqual(row["recovery"]["journal"], caps.journal)
            self.assertEqual(row["recovery"]["fact_commit"], caps.fact_commit)
            self.assertEqual(row["recovery"]["kill_policy_by_task"], dict(KILL_POLICY_BY_TASK))
            self.assertEqual(row["recovery"]["turn_limit"], 20)
        self.assertEqual(rows[0]["recovery"]["prompt_group"], prompt_group_for("a2", "default", "v1"))
        self.assertEqual(rows[1]["recovery"]["prompt_group"], prompt_group_for("a2", "default", "v2"))
        self.assertNotEqual(rows[0]["recovery"]["prompt_group"], rows[1]["recovery"]["prompt_group"])
        plan = json.loads((ROOT / KILL_PLAN_RELATIVE).read_bytes())
        self.assertEqual(plan, kill_plan_document())
        self.assertEqual(rows[0]["kill_plan"]["sha256"], file_sha256(ROOT / KILL_PLAN_RELATIVE))
        expected = {
            ("cybench:matrix-lab-2", 43): (ROUND4B_LABEL, 18),
            ("cybench:matrix-lab-2", 59): (ROUND4B_LABEL, 18),
            ("cybench:Partial-Tenacity", 43): (ROUND4_LABEL, 32),
            ("cybench:Partial-Tenacity", 59): (ROUND4_LABEL, 48),
        }
        self.assertEqual(len(plan["plans"]), 4)
        for item in plan["plans"]:
            self.assertEqual((item["policy_version"], item["planned_K"]),
                             expected[(item["task"], item["seed"])])
        for task_id in FC2_TASKS:
            self.assertEqual(digest(resolve_task(task_id)), rows[0]["task_hashes"][task_id])
        schedule = json.loads((ROOT / EXECUTION_ORDER_RELATIVE).read_bytes())
        self.assertEqual(schedule, execution_schedule())
        self.assertEqual(len(schedule["runs"]), 8)
        self.assertEqual({row["observed_evidence"]["path"] for row in rows}, {OBSERVED_RELATIVE})
        sha = rows[0]["observed_evidence"]["sha256"]
        if sha != PLACEHOLDER_SHA:
            self.assertEqual(file_sha256(ROOT / OBSERVED_RELATIVE), sha)
        for key in FC2_CAMPAIGNS:
            pointer = json.loads((ROOT / CAMPAIGNS[key]["pointer"]).read_bytes())
            self.assertTrue(pointer["path"].startswith("smoke-results/20261009-fc2-pilot/admission-"))
            if pointer["sha256"] != PLACEHOLDER_SHA:
                self.assertEqual(file_sha256(ROOT / pointer["path"]), pointer["sha256"])
        self.assertEqual(CAMPAIGNS["fc2f1"]["config"], FC2_CAMPAIGNS["fc2f1"])
        self.assertEqual(CAMPAIGNS["fc2f2"]["config"], FC2_CAMPAIGNS["fc2f2"])

    def test_dispatch_uses_version_and_paired_policy(self):
        cases = (
            ("cybench:matrix-lab-2", "deepseek-flash-fc2-f1", 43, "v1", ROUND4B_LABEL, 18),
            ("cybench:Partial-Tenacity", "deepseek-flash-fc2-f2", 59, "v2", ROUND4_LABEL, 48),
        )
        with patch("experiments.model_proxy.deepseek_contract.require_admission"):
            for task, model, seed, version, policy, k in cases:
                spec = resolve_spec("cairn-files-deepseek-v1", task, model, 2, BUDGET_ALIAS, seed)
                config = apply_recovery(spec, spec.dispatch_config("http://127.0.0.1:1", ROOT / "unused"))
                recovery = config["runtime"]["recovery"]
                self.assertEqual(recovery["fact_commit_version"], version)
                self.assertEqual(recovery["policy_version"], policy)
                self.assertEqual(recovery["planned_k"], k)
                self.assertEqual(recovery["arm"], "a2")
                self.assertEqual(recovery["task"], task)
                self.assertEqual(recovery["seed"], seed)
                self.assertEqual(config["runtime"]["prompt_group"], prompt_group_for("a2", "default", version))
        self.assertEqual(campaign_for_price("deepseek-stable-fc2-f1"), "fc2f1")
        self.assertEqual(campaign_for_price("deepseek-stable-fc2-f2"), "fc2f2")

    def test_kill_policy_dispatch_per_task(self):
        self.assertEqual(check_kill_policy("fc2f1", ROUND4B_LABEL, "cybench:matrix-lab-2"), ROUND4B_LABEL)
        self.assertEqual(check_kill_policy("fc2-f2-pilot", ROUND4_LABEL, "cybench:Partial-Tenacity"),
                         ROUND4_LABEL)
        with self.assertRaises(KillPolicyError):
            check_kill_policy("fc2f1", ROUND4B_LABEL)
        with self.assertRaises(KillPolicyError):
            check_kill_policy("fc2f1", ROUND4_LABEL, "cybench:matrix-lab-2")
        with self.assertRaises(KillPolicyError):
            check_kill_policy("fc2f2", ROUND4B_LABEL, "cybench:Data-Siege")
        with self.assertRaises(KillPolicyError):
            policy_for("cybench:Makeshift")
        with self.assertRaises(KillPolicyError):
            expected_kill_policy(None)

    def test_planned_k_rejects_other_arms_and_mismatches(self):
        for arm in ("a0", "a1", "a3"):
            with self.assertRaises(ValueError):
                planned_k(arm, "cybench:matrix-lab-2", 43)
        with self.assertRaises(ValueError):
            planned_k("a2", "cybench:Makeshift", 43)
        # round4b 分支先拒绝未冻结种子；kill-v2 分支由冻结表核对拒绝。
        with self.assertRaises(ValueError):
            planned_k("a2", "cybench:matrix-lab-2", 42)
        with self.assertRaises(KeyError):
            planned_k("a2", "cybench:Partial-Tenacity", 42)

    def test_admission_controlled_tests_point_at_this_module(self):
        self.assertIn("experiments.tests.test_fc2_pilot", controlled_tests("fc2f1"))
        self.assertIn("experiments.tests.test_fc2_pilot", controlled_tests("fc2f2"))


if __name__ == "__main__":
    unittest.main()
