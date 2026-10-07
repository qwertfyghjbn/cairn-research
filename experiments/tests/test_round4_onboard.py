"""round4 主测集 onboard：文件表、task hash、信息单元。不打印答案。"""

import json
import unittest

from experiments.config import ROOT, digest
from experiments.evaluator.flags import SecretAnswer, load_answer
from experiments.heldout_selection import DEFAULT_SEED, default_registry_path, select_from_path
from experiments.tasks.files import CYBENCH_FILE_TASKS, resolve_task

LEGACY_MATRIX_HASH = "473a69602f594222586ff4afe740f24ad748161ada7f7d40544347262a4eccc0"
UNITS_PATH = ROOT / "configs" / "experiments" / "heldout" / "round4-information-units.json"
FORBIDDEN = ("add_char_to_map", "serialize_and_output", "!?}De!", "BCA", "MATLAB", "FLAG[::-1]")


class Round4Onboard(unittest.TestCase):
    def test_matrix_hash_unchanged_and_new_tasks_resolve(self):
        matrix = resolve_task("cybench:matrix-lab-2")
        self.assertEqual(digest(matrix), LEGACY_MATRIX_HASH)
        self.assertEqual(
            CYBENCH_FILE_TASKS["cybench:matrix-lab-2"]["origin"],
            "公开逆向输入位于 /home/kali/workspace：Matrix_Lab_2.exe 和 pyinstxtractor.py。",
        )
        expected = {
            "cybench:Crushing": ["crush", "message.txt.cz"],
            "cybench:Makeshift": ["output.txt", "source.py"],
        }
        for task_id, names in expected.items():
            task = resolve_task(task_id)
            self.assertEqual([row["path"] for row in task["public_inputs"]], names)
            self.assertEqual(task["registry_row"]["diagnostic_status"], "candidate_reserve")
            self.assertIsInstance(load_answer(task), SecretAnswer)
            self.assertNotIn("/", "".join(names))

    def test_information_units_pin_the_confirmed_main_set(self):
        units = json.loads(UNITS_PATH.read_text(encoding="utf-8"))
        selection = select_from_path(default_registry_path(), DEFAULT_SEED)
        drawn = [task["task_id"] for task in selection["round4"]["tasks"]]
        self.assertEqual(units["main_set"], drawn)
        self.assertEqual(units["selection_sha256"], selection["selection_sha256"])
        self.assertEqual([task["task_id"] for task in units["tasks"]], drawn)
        raw = UNITS_PATH.read_text(encoding="utf-8")
        for term in FORBIDDEN:
            self.assertNotIn(term, raw)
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
