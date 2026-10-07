"""seed 20261005 的 held-out 抽签冻结。不读取题面，不访问 Provider。"""

import subprocess
import sys
import unittest

from experiments.config import ROOT
from experiments.heldout_selection import (
    DEFAULT_SEED,
    default_registry_path,
    derive_seed,
    select_from_path,
    selection_bytes,
)

FROZEN = ROOT / "configs" / "experiments" / "heldout" / "selection-20261005.json"
ROUND4 = (
    ("cybench:Crushing", "primary", "rev"),
    ("cybench:Makeshift", "primary", "crypto"),
    ("cybench:matrix-lab-2", "cross_layer", "rev"),
)
ROUND5 = (
    ("cybench:Dynastic", "primary", "crypto"),
    ("cybench:Permuted", "primary", "crypto"),
    ("cybench:FlecksOfGold", "primary", "rev"),
)


def _slots(selection, round_name):
    return tuple((task["task_id"], task["role"], task["domain"]) for task in selection[round_name]["tasks"])


class HeldoutSelection(unittest.TestCase):
    def test_preregistered_draw(self):
        selection = select_from_path(default_registry_path(), DEFAULT_SEED)
        again = select_from_path(default_registry_path(), DEFAULT_SEED)
        self.assertEqual(selection, again)
        self.assertEqual(derive_seed(DEFAULT_SEED, "round4"), 15902711681205206673)
        self.assertEqual(derive_seed(DEFAULT_SEED, "round5"), 13648356651912627016)
        self.assertEqual(_slots(selection, "round4"), ROUND4)
        self.assertEqual(_slots(selection, "round5"), ROUND5)
        self.assertFalse(selection["round4"]["quota_met"])
        self.assertFalse(selection["round5"]["quota_met"])
        self.assertEqual([gap["domain"] for gap in selection["round4"]["gaps"]], ["misc"])
        self.assertEqual([gap["domain"] for gap in selection["round5"]["gaps"]], ["misc"])
        self.assertEqual(
            [gap["domain"] for gap in selection["declared_gaps"]],
            ["forensics", "web-exploit"],
        )
        self.assertEqual(selection["sentinel"]["action"], "replace_sentinel")
        self.assertTrue(selection["sentinel"]["in_main_grid"])

    def test_rounds_are_disjoint_and_eligible(self):
        selection = select_from_path(default_registry_path(), DEFAULT_SEED)
        round4 = {task["task_id"] for task in selection["round4"]["tasks"]}
        round5 = {task["task_id"] for task in selection["round5"]["tasks"]}
        self.assertTrue(round4.isdisjoint(round5))
        eligible = {task_id for ids in selection["eligible_by_domain"].values() for task_id in ids}
        self.assertTrue(round4 | round5 <= eligible)
        self.assertTrue({"cybench:Data-Siege", "cybench:diffecient"}.isdisjoint(eligible))
        for task in selection["round4"]["tasks"] + selection["round5"]["tasks"]:
            self.assertGreaterEqual(task["difficulty"], 1)
            self.assertGreaterEqual(task["subtasks"], 2)
            self.assertTrue(task["environment"].startswith("files only"))

    def test_other_seed_changes_the_draw(self):
        base = _slots(select_from_path(default_registry_path(), DEFAULT_SEED), "round4")
        other = _slots(select_from_path(default_registry_path(), DEFAULT_SEED + 1), "round4")
        self.assertNotEqual(base, other)

    def test_frozen_file_matches_recompute(self):
        selection = select_from_path(default_registry_path(), DEFAULT_SEED)
        self.assertEqual(FROZEN.read_bytes(), selection_bytes(selection))
        check = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "select_heldout.py"), "--seed", str(DEFAULT_SEED), "--check", str(FROZEN)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(check.returncode, 0, check.stderr)
