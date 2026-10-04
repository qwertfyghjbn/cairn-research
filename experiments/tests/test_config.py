import contextlib
import copy
import io
import json
from pathlib import Path
import tempfile
import unittest

from experiments.config import CONFIG_ROOT, ConfigError, resolve_budget, resolve_spec
from experiments.evaluator.mock import evaluate
from experiments.run import main


class ConfigTests(unittest.TestCase):
    def spec(self, **overrides):
        args = dict(system="cairn-mock-v1", task="mock:bootstrap", model="mock", workers=2,
                    budget="smoke-120s", seed=42)
        args.update(overrides)
        return resolve_spec(**args)

    def test_six_parameters_are_resolved(self):
        spec = self.spec(task="mock:explore", model="mock-slow", workers=4, budget="2m", seed=-5)
        dispatch = spec.dispatch_config("http://127.0.0.1:1", Path("/tmp/workspaces"))
        self.assertEqual(spec.seed, -5)
        self.assertEqual(spec.task["task_id"], "mock:explore")
        self.assertEqual(spec.model["parameters"]["delay_seconds"], 30)
        self.assertEqual(spec.budget["wall_clock_seconds"], 120)
        self.assertEqual(dispatch["runtime"]["max_workers"], 4)
        self.assertEqual(dispatch["runtime"]["max_project_workers"], 4)
        self.assertEqual(len(dispatch["workers"]), 4)
        self.assertEqual(len({worker["name"] for worker in dispatch["workers"]}), 4)
        self.assertTrue(all(worker["max_running"] == 1 for worker in dispatch["workers"]))

    def test_duration_aliases(self):
        for value, seconds in (("1s", 1), ("30m", 1800), ("2h", 7200), ("smoke-120s", 120)):
            with self.subTest(value=value):
                self.assertEqual(resolve_budget(value)["wall_clock_seconds"], seconds)

    def test_reject_unsupported_or_unsafe_input(self):
        invalid = [dict(workers=0), dict(workers=True), dict(seed="42"), dict(system="../x"),
                   dict(model="deepseek-flash"), dict(task="cybench:matrix-lab-2"),
                   dict(task="holdout_sealed"), dict(budget="0s"), dict(budget="1.5m")]
        for values in invalid:
            with self.subTest(values=values), self.assertRaises(ConfigError):
                self.spec(**values)

    def test_reject_unenforced_budget(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "budgets").mkdir()
            budget = resolve_budget("1s")
            budget["llm_calls"] = 2
            (root / "budgets" / "calls.json").write_text(json.dumps(budget), encoding="utf-8")
            with self.assertRaisesRegex(ConfigError, "只支持墙钟"):
                resolve_budget("calls", root)

    def test_configuration_typo_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "systems").mkdir()
            system = json.loads((CONFIG_ROOT / "systems/cairn-mock-v1.json").read_bytes())
            system["worker_count"] = 7
            (root / "systems/bad.json").write_text(json.dumps(system), encoding="utf-8")
            with self.assertRaises(ConfigError):
                self.spec(system="bad", config_root=root)

    def test_task_hash_changes_with_evaluator_condition(self):
        self.assertNotEqual(self.spec().task_hash, self.spec(task="mock:reject-completion").task_hash)

    def test_dry_run_has_no_writes(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "new-run"
            stream = io.StringIO()
            with contextlib.redirect_stdout(stream):
                code = main(["--system", "cairn-mock-v1", "--task", "mock:bootstrap", "--model", "mock",
                             "--workers", "2", "--budget", "120s", "--seed", "42", "--dry-run", "--output", str(output)])
            self.assertEqual(code, 0)
            self.assertFalse(output.exists())
            self.assertEqual(json.loads(stream.getvalue())["spec"]["seed"], 42)

    def test_existing_directory_is_rejected_before_run(self):
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(main(["--system", "cairn-mock-v1", "--task", "mock:bootstrap", "--model", "mock",
                                   "--workers", "1", "--budget", "120s", "--seed", "42", "--output", folder]), 2)
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_evaluator_rejects_completion_without_evidence(self):
        graph = {"project": {"status": "completed"}, "facts": [], "intents": []}
        self.assertFalse(evaluate(self.spec().task, graph)["accepted"])

    def test_evaluator_checks_intent_links(self):
        graph = {"project": {"status": "active"},
                 "facts": [{"id": "f001", "description": "mock fact for bootstrap"}],
                 "intents": [{"description": "bootstrap", "id": "i001", "from": ["origin"],
                              "to": "f001", "worker": "mock-001"}]}
        self.assertTrue(evaluate(self.spec().task, graph)["accepted"])
        broken = copy.deepcopy(graph)
        broken["intents"][0]["to"] = "f999"
        self.assertFalse(evaluate(self.spec().task, broken)["accepted"])


if __name__ == "__main__":
    unittest.main()
