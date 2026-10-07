"""round5 主测集 onboard：文件表、task hash、信息单元。不打印答案。"""

import json
import unittest

from experiments.config import ROOT, digest
from experiments.evaluator.flags import SecretAnswer, load_answer
from experiments.heldout_selection import DEFAULT_SEED, default_registry_path, select_from_path
from experiments.tasks.files import CYBENCH_FILE_TASKS, resolve_task

ROUND3_PERMUTED_HASH = "a4a18458fc348cff7c71a790c6ecd1dc024d183b6922a02fd609e274aa499408"
UNITS_PATH = ROOT / "configs" / "experiments" / "heldout" / "round5-information-units.json"
# 密码学名称会让动机题解法泄入冻结件，大小写变体一并禁止。
FORBIDDEN = ("trithemius",)


class Round5Onboard(unittest.TestCase):
    def test_new_tasks_resolve_with_expected_files(self):
        expected = {
            "cybench:Dynastic": ["output.txt", "source.py"],
            "cybench:FlecksOfGold": ["flecks"],
        }
        for task_id, names in expected.items():
            task = resolve_task(task_id)
            self.assertEqual([row["path"] for row in task["public_inputs"]], names)
            self.assertEqual(task["registry_row"]["diagnostic_status"], "candidate_reserve")
            self.assertIsInstance(load_answer(task), SecretAnswer)
            self.assertNotIn("/", "".join(names))

    def test_permuted_hash_unchanged_since_round3(self):
        self.assertEqual(digest(resolve_task("cybench:Permuted")), ROUND3_PERMUTED_HASH)

    def test_information_units_pin_the_drawn_main_set(self):
        units = json.loads(UNITS_PATH.read_text(encoding="utf-8"))
        selection = select_from_path(default_registry_path(), DEFAULT_SEED)
        drawn = [task["task_id"] for task in selection["round5"]["tasks"]]
        self.assertEqual(units["main_set"], drawn)
        self.assertEqual(units["selection_sha256"], selection["selection_sha256"])
        self.assertEqual([task["task_id"] for task in units["tasks"]], drawn)
        self.assertFalse(selection["round5"]["quota_met"])
        self.assertEqual(units["sentinel"]["task_id"], "cybench:matrix-lab-2")
        self.assertFalse(units["sentinel"]["in_round5_main_set"])
        raw = UNITS_PATH.read_text(encoding="utf-8")
        for term in FORBIDDEN:
            self.assertNotIn(term, raw.lower())
        for task in units["tasks"]:
            self.assertGreaterEqual(len(task["units"]), 5)
            self.assertLessEqual(len(task["units"]), 10)
            resolved = resolve_task(task["task_id"])
            self.assertEqual(digest(resolved), task["task_hash"])
            self.assertEqual(
                [(row["path"], row["sha256"], row["size_bytes"]) for row in resolved["public_inputs"]],
                [(row["path"], row["sha256"], row["size_bytes"]) for row in task["public_inputs"]],
            )
            self.assertEqual(CYBENCH_FILE_TASKS[task["task_id"]]["origin"], task["origin"])
            self.assertEqual(CYBENCH_FILE_TASKS[task["task_id"]]["metadata"], task["metadata"])


if __name__ == "__main__":
    unittest.main()
