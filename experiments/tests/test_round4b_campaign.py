"""round4b 四臂合同：cairn-round4b-kill-v1，不复用 Round4 的 observed 或 kill-v2。"""

from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from cairn.dispatcher.recovery.arms import ARMS, capabilities, prompt_group_for
from cairn.dispatcher.recovery.round4b_kill import LABEL, planned_k
from experiments.config import CONFIG_ROOT, ROOT, digest, profile, resolve_spec
from experiments.model_proxy.deepseek_contract import CAMPAIGNS, campaign_for_price
from experiments.round4 import BUDGET_ALIAS, PLACEHOLDER_SHA, ROUND4_CAMPAIGNS, apply_recovery, file_sha256
from experiments.round4b import (
    EXECUTION_ORDER_RELATIVE,
    KILL_PLAN_RELATIVE,
    OBSERVED_RELATIVE,
    ROUND4B_CAMPAIGNS,
    TASKS,
    execution_schedule,
    kill_plan_document,
    planned_k_by_task,
)
from experiments.tasks.files import resolve_task


def campaigns():
    return [profile("campaigns", name, CONFIG_ROOT) for name in ROUND4B_CAMPAIGNS.values()]


class Round4bContract(unittest.TestCase):
    def test_policy_and_task_k_are_shared_by_arms_and_seeds(self):
        rows = campaigns()
        self.assertEqual([row["arm"] for row in rows], ["a0", "a1", "a2", "a3"])
        self.assertEqual(rows[0]["tasks"], list(TASKS))
        self.assertEqual(rows[0]["seeds"], [43, 59])
        self.assertEqual({row["observed_evidence"]["path"] for row in rows}, {OBSERVED_RELATIVE})
        self.assertNotIn("round4-recovery/observed", OBSERVED_RELATIVE)
        plan = json.loads((ROOT / KILL_PLAN_RELATIVE).read_bytes())
        self.assertEqual(plan, kill_plan_document())
        self.assertEqual(plan["policy_version"], LABEL)
        self.assertEqual(rows[0]["kill_plan"]["sha256"], file_sha256(ROOT / KILL_PLAN_RELATIVE))
        expected = {"cybench:Crushing": 4, "cybench:Makeshift": 2, "cybench:matrix-lab-2": 18}
        self.assertEqual(planned_k_by_task(), expected)
        for row in rows:
            self.assertEqual(row["recovery"]["policy_version"], LABEL)
            self.assertEqual(row["recovery"]["planned_k_by_task"], expected)
            caps = capabilities(row["arm"])
            self.assertEqual(row["recovery"]["journal"], caps.journal)
            self.assertEqual(row["recovery"]["fact_commit"], caps.fact_commit)
            self.assertEqual(row["recovery"]["prompt_group"], prompt_group_for(row["arm"], "default"))
        for item in plan["plans"]:
            self.assertEqual(item["policy_version"], LABEL)
            self.assertEqual(item["planned_K"], expected[item["task"]])
            self.assertEqual(item["planned_K"], planned_k(item["arm"], item["task"], item["seed"]))
        schedule = json.loads((ROOT / EXECUTION_ORDER_RELATIVE).read_bytes())
        self.assertEqual(schedule, execution_schedule())
        self.assertEqual(len(schedule["runs"]), 24)
        for task_id in TASKS:
            self.assertEqual(digest(resolve_task(task_id)), rows[0]["task_hashes"][task_id])
        sha = rows[0]["observed_evidence"]["sha256"]
        if sha != PLACEHOLDER_SHA:
            self.assertEqual(file_sha256(ROOT / OBSERVED_RELATIVE), sha)

    def test_dispatch_uses_round4b_policy_and_leaves_round4_on_v2(self):
        from cairn.dispatcher.recovery.kill_plan import LABEL as ROUND4_LABEL
        from cairn.dispatcher.recovery.kill_plan import kill_index

        with patch("experiments.model_proxy.deepseek_contract.require_admission"):
            spec = resolve_spec("cairn-files-deepseek-v1", "cybench:matrix-lab-2",
                                "deepseek-flash-round4b-a3", 2, BUDGET_ALIAS, 59)
            previous = resolve_spec("cairn-files-deepseek-v1", "cybench:Makeshift",
                                    "deepseek-flash-round4-a0", 2, BUDGET_ALIAS, 43)
        config = apply_recovery(spec, spec.dispatch_config("http://127.0.0.1:1", ROOT / "unused"))
        recovery = config["runtime"]["recovery"]
        self.assertEqual(recovery["policy_version"], LABEL)
        self.assertEqual(recovery["planned_k"], 18)
        self.assertEqual(recovery["arm"], "a3")
        self.assertEqual(config["runtime"]["prompt_group"], "round4-fact")
        previous_config = apply_recovery(previous, previous.dispatch_config("http://127.0.0.1:1", ROOT / "unused"))
        self.assertEqual(previous_config["runtime"]["recovery"]["policy_version"], ROUND4_LABEL)
        self.assertEqual(previous_config["runtime"]["recovery"]["planned_k"], kill_index("a0", "cybench:Makeshift", 43))
        self.assertEqual(campaign_for_price("deepseek-stable-round4b-a1"), "round4ba1")
        self.assertEqual(CAMPAIGNS["round4ba0"]["config"], ROUND4B_CAMPAIGNS["round4ba0"])
        self.assertNotEqual(CAMPAIGNS["round4ba0"]["pointer"], CAMPAIGNS[next(iter(ROUND4_CAMPAIGNS))]["pointer"])
        for arm in ARMS:
            self.assertEqual(planned_k(arm, "cybench:Crushing", 43), planned_k(arm, "cybench:Crushing", 59))
