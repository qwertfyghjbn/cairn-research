"""round5 两臂 campaign 冻结合同：对照条件一致性、held-out 钉、观测链就绪（零 API）。"""

import json
import types
import unittest

from experiments.config import CONFIG_ROOT, ROOT, digest, profile
from experiments.round5 import (
    ARMS,
    BUDGET_ALIAS,
    CAMPAIGN_CONFIGS,
    CAMPAIGN_KEYS,
    FORBIDDEN_TERMS,
    LEDGER_PATH,
    LEDGER_PROMPT_GROUP,
    LEDGER_SCHEMA,
    OBSERVED_RELATIVE,
    PLACEHOLDER_SHA,
    SEEDS,
    SENTINEL_TASK,
    apply_ledger,
    effective_prompt_group,
    ledger_settings,
    run_names,
    tasks_and_hashes,
)
from experiments.tasks.files import resolve_task

UNITS = json.loads((ROOT / "configs/experiments/heldout/round5-information-units.json").read_bytes())


def campaign(arm):
    return profile("campaigns", CAMPAIGN_CONFIGS[arm], CONFIG_ROOT)


def fake_spec(arm, task=None, seed=None):
    """轻量 spec：绕过 resolve_spec 的 admission 校验（admission 在协议链末尾才有）。

    ledger_settings/apply_ledger/effective_prompt_group 只读 model.metering、
    task.task_id、seed、system.prompt_group——与 RunSpec 字段同形。
    """
    cfg = campaign(arm)
    model = profile("models", cfg["model"], CONFIG_ROOT)
    system = profile("systems", cfg["system"], CONFIG_ROOT)
    return types.SimpleNamespace(
        model=model, system=system, seed=seed if seed is not None else cfg["seeds"][0],
        task={"task_id": task if task is not None else cfg["tasks"][0], "kind": "files"},
        budget=profile("budgets", cfg["budget"], CONFIG_ROOT), workers=2,
        dispatch_config=lambda *a, **k: {"runtime": {"prompt_group": "default"},
                                        "workers": []},
    )


class Round5Contract(unittest.TestCase):
    def test_arms_differ_only_by_ledger_and_prompt_group(self):
        first = campaign("b0")
        second = campaign("b1")
        differences = {key for key in first if first[key] != second[key]}
        # 允许的差异面：arm 标识、campaign_id、model/价格别名（每臂独立别名是
        # 注册表单射要求）、purpose 文案、hypothesis_ledger.enabled。
        # 其余条件必须逐字段相等。
        self.assertEqual(differences, {"arm", "campaign_id", "model", "purpose", "hypothesis_ledger"})
        self.assertEqual(first["budget"], second["budget"], BUDGET_ALIAS)
        self.assertEqual(first["task_hashes"], second["task_hashes"])
        self.assertEqual(first["seeds"], second["seeds"], list(SEEDS))
        self.assertEqual(first["run_order"], second["run_order"])
        self.assertTrue(campaign("b1")["hypothesis_ledger"]["enabled"])
        self.assertFalse(campaign("b0")["hypothesis_ledger"]["enabled"])

    def test_tasks_pin_heldout_units_and_sentinel(self):
        tasks, hashes = tasks_and_hashes()
        for arm in ARMS:
            cfg = campaign(arm)
            self.assertEqual(cfg["tasks"], tasks)
            self.assertEqual(cfg["task_hashes"], hashes)
            self.assertEqual(cfg["seeds"], list(SEEDS))
            self.assertEqual(cfg["run_order"], run_names(SEEDS, tasks))
            self.assertEqual(cfg["max_runs"], len(tasks) * len(SEEDS))
        self.assertEqual(UNITS["main_set"] + [SENTINEL_TASK], tasks)
        for task_id, task_hash in hashes.items():
            self.assertEqual(digest(resolve_task(task_id)), task_hash)

    def test_shared_heldout_and_ledger_pins(self):
        selection = json.loads((ROOT / "configs/experiments/heldout/selection-20261005.json").read_bytes())
        for arm in ARMS:
            cfg = campaign(arm)
            self.assertEqual(cfg["heldout"]["selection"]["selection_sha256"], selection["selection_sha256"])
            self.assertEqual(cfg["heldout"]["selection"]["selection_sha256"], UNITS["selection_sha256"])
            ledger = cfg["hypothesis_ledger"]
            self.assertEqual(ledger["schema"], LEDGER_SCHEMA)
            self.assertEqual(ledger["path"], LEDGER_PATH)
            self.assertEqual(ledger["prompt_group"], LEDGER_PROMPT_GROUP)
            self.assertEqual(ledger["forbidden_terms"], list(FORBIDDEN_TERMS))
            self.assertIn("静态指令模板", ledger["gate_scope"])

    def test_ledger_settings_follow_price_alias_only_for_b1(self):
        b1_spec = fake_spec("b1")
        settings = ledger_settings(b1_spec)
        self.assertEqual(settings, {"task": b1_spec.task["task_id"], "path": LEDGER_PATH,
                                    "policy_version": LEDGER_SCHEMA})
        self.assertIsNone(ledger_settings(fake_spec("b0")))

    def test_apply_ledger_modifies_only_b1_runtime(self):
        b1_spec = fake_spec("b1")
        patched = apply_ledger(b1_spec, b1_spec.dispatch_config())
        self.assertEqual(patched["runtime"]["hypothesis_ledger"], ledger_settings(b1_spec))
        self.assertEqual(patched["runtime"]["prompt_group"], LEDGER_PROMPT_GROUP)
        b0_spec = fake_spec("b0")
        untouched = apply_ledger(b0_spec, b0_spec.dispatch_config())
        self.assertNotIn("hypothesis_ledger", untouched["runtime"])
        self.assertEqual(untouched["runtime"]["prompt_group"], "default")
        self.assertEqual(effective_prompt_group(b0_spec), "default")
        self.assertEqual(effective_prompt_group(b1_spec), LEDGER_PROMPT_GROUP)

    def test_observed_evidence_pinned(self):
        import hashlib

        for arm in ARMS:
            evidence = campaign(arm)["observed_evidence"]
            self.assertEqual(evidence["path"], OBSERVED_RELATIVE)
            self.assertNotEqual(evidence["sha256"], PLACEHOLDER_SHA, "协议链回填后不得仍是占位 sha")
            acceptance = ROOT / OBSERVED_RELATIVE
            if acceptance.is_file():
                raw = acceptance.read_bytes()
                self.assertEqual(hashlib.sha256(raw).hexdigest(), evidence["sha256"])
                value = json.loads(raw)
                self.assertTrue(value["passed"] and value["source_frozen"])
                self.assertEqual(value["real_provider_requests"], 0)

    def test_registry_entries_and_price_injectivity(self):
        from experiments.model_proxy.deepseek_contract import CAMPAIGNS, campaign_for_price, campaign_for_model

        for arm in ARMS:
            key = CAMPAIGN_KEYS[arm]
            self.assertIn(key, CAMPAIGNS)
            self.assertEqual(CAMPAIGNS[key]["config"], CAMPAIGN_CONFIGS[arm])
            self.assertEqual(campaign_for_price(CAMPAIGNS[key]["prices"]), key)
            self.assertEqual(campaign_for_model(CAMPAIGNS[key]["model"]), key)
            model = profile("models", CAMPAIGNS[key]["model"], CONFIG_ROOT)
            self.assertEqual(model["metering"]["price_table"], CAMPAIGNS[key]["prices"])

    def test_b1_prompt_group_renders_with_ledger_placeholders(self):
        from cairn.dispatcher.config import validate_prompt_resources

        validate_prompt_resources(LEDGER_PROMPT_GROUP)

    def test_run_order_covers_every_condition_once(self):
        tasks, _ = tasks_and_hashes()
        names = run_names(SEEDS, tasks)
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(len(names), 8)


class Round5PilotContract(unittest.TestCase):
    def test_pilot_is_isolated_from_the_grid(self):
        from experiments.round5 import PILOT_CONFIG, PILOT_KEY, PILOT_SEED, PILOT_TASKS

        cfg = profile("campaigns", PILOT_CONFIG, CONFIG_ROOT)
        grid = campaign("b1")
        self.assertEqual(cfg["tasks"], list(PILOT_TASKS))
        self.assertEqual(cfg["seeds"], [PILOT_SEED])
        self.assertNotIn(PILOT_SEED, grid["seeds"])
        self.assertFalse(set(cfg["tasks"]) & set(grid["tasks"]) & {"cybench:diffecient"} & set(grid["tasks"]))
        # diffecient 只在 pilot（提取链烟测），不在主网格任何一臂
        self.assertNotIn("cybench:diffecient", grid["tasks"])
        self.assertTrue(cfg["hypothesis_ledger"]["enabled"])
        self.assertEqual(cfg["run_order"], ["makeshift-w2-s42", "diffecient-w2-s42"])
        from experiments.tasks.files import resolve_task

        for task_id, task_hash in cfg["task_hashes"].items():
            self.assertEqual(digest(resolve_task(task_id)), task_hash)

    def test_pilot_ledger_settings_activate(self):
        from experiments.round5 import PILOT_CONFIG, PILOT_SEED

        cfg = profile("campaigns", PILOT_CONFIG, CONFIG_ROOT)
        model = profile("models", cfg["model"], CONFIG_ROOT)
        spec = types.SimpleNamespace(
            model=model, seed=PILOT_SEED, task={"task_id": cfg["tasks"][0], "kind": "files"})
        from experiments.round5 import ledger_settings

        self.assertEqual(ledger_settings(spec)["policy_version"], LEDGER_SCHEMA)
        off_seed = types.SimpleNamespace(model=model, seed=43, task={"task_id": cfg["tasks"][0], "kind": "files"})
        self.assertIsNone(ledger_settings(off_seed))
        grid_model = profile("models", campaign("b0")["model"], CONFIG_ROOT)
        off_alias = types.SimpleNamespace(model=grid_model, seed=PILOT_SEED, task={"task_id": cfg["tasks"][0], "kind": "files"})
        self.assertIsNone(ledger_settings(off_alias))

    def test_pilot_registry_and_observed_pin(self):
        from experiments.model_proxy.deepseek_contract import CAMPAIGNS, campaign_for_price
        from experiments.round5 import PILOT_CONFIG, PILOT_KEY

        self.assertIn(PILOT_KEY, CAMPAIGNS)
        self.assertEqual(CAMPAIGNS[PILOT_KEY]["config"], PILOT_CONFIG)
        self.assertEqual(campaign_for_price(CAMPAIGNS[PILOT_KEY]["prices"]), PILOT_KEY)
        cfg = profile("campaigns", PILOT_CONFIG, CONFIG_ROOT)
        self.assertEqual(cfg["observed_evidence"]["path"],
                         profile("campaigns", CAMPAIGN_CONFIGS["b1"], CONFIG_ROOT)["observed_evidence"]["path"])
        self.assertNotEqual(cfg["observed_evidence"]["sha256"], "0" * 64)


class LedgerManifestBlock(unittest.TestCase):
    def test_observation_aggregation_semantics(self):
        import tempfile
        from pathlib import Path

        from experiments.runner import ledger_manifest_block

        with tempfile.TemporaryDirectory() as tmp:
            scratch = Path(tmp)
            # 两个 watch（不同 session）各推增量；bytes 取 max，计数取 sum。
            events = [
                {"kind": "injection", "chars": 800, "hypotheses": 0},
                {"kind": "watch_delta", "session_id": "s1", "assistant_turns": 3,
                 "blocks_submitted": 1, "ops_accepted": 2, "ops_rejected": 1,
                 "malformed_blocks": 1, "payload_rejections": 1,
                 "ledger_bytes_last": 1200, "ledger_bytes_max": 1200, "store_failures": 0},
                {"kind": "watch_delta", "session_id": "s2", "assistant_turns": 2,
                 "blocks_submitted": 0, "ops_accepted": 0, "ops_rejected": 0,
                 "malformed_blocks": 0, "payload_rejections": 0,
                 "ledger_bytes_last": 1500, "ledger_bytes_max": 1500, "store_failures": 1},
            ]
            lines = [json.dumps(event, ensure_ascii=False, sort_keys=True) for event in events]
            (scratch / "ledger-observations.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
            spec = fake_spec("b1")
            file_run = types.SimpleNamespace(
                ledger_path=LEDGER_PATH,
                ledger_archived={"archived": True, "bytes": 1500, "sha256": "x" * 64})
            block = ledger_manifest_block(spec, file_run, scratch)
            self.assertEqual(block["injection_count"], 1)
            self.assertEqual(block["observed_sessions"], 2)
            self.assertEqual(block["watch_totals"]["assistant_turns"], 5)
            self.assertEqual(block["watch_totals"]["store_failures"], 1)
            self.assertEqual(block["watch_totals"]["malformed_blocks"], 1)
            self.assertEqual(block["watch_totals"]["payload_rejections"], 1)
            self.assertEqual(block["watch_bytes_peak"], 1500)
            self.assertEqual(block["settings"]["policy_version"], LEDGER_SCHEMA)
            self.assertTrue(block["archived"]["archived"])

    def test_closure_counts_separate_obligations_from_judgment_attempts(self):
        import tempfile
        from pathlib import Path

        from experiments.runner import ledger_manifest_block

        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)
            scratch = output / "_runtime"
            scratch.mkdir()
            (output / "artifacts").mkdir()
            # 一条义务被两个 session 反复裁定：尝试次数 4，独立义务数 2。
            events = [
                {"kind": "closure_judgment", "closure_id": "c1", "complete": True, "session_id": "s1",
                 "worker_id": "pi-001", "prompt_seq": 3, "write_rejected": None},
                {"kind": "closure_judgment", "closure_id": "c1", "complete": True, "session_id": "s2",
                 "worker_id": "pi-002", "prompt_seq": 3, "write_rejected": "snapshot_mismatch"},
                {"kind": "closure_judgment", "closure_id": "c2", "complete": False, "session_id": "s1",
                 "worker_id": "pi-001", "prompt_seq": 9, "write_rejected": None},
                {"kind": "closure_judgment", "closure_id": "c2", "complete": False, "session_id": "s2",
                 "worker_id": "pi-002", "prompt_seq": 9, "write_rejected": None},
            ]
            lines = [json.dumps(event, ensure_ascii=False, sort_keys=True) for event in events]
            (scratch / "ledger-observations.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
            document = {
                "revision": 6,
                "v4lite": {"gate": "enforce", "metrics": {}},
                "hypotheses": {},
                "dependencies": {},
                "obligations": {
                    "c1": {"closure_id": "c1", "status": "complete", "trigger_kind": "attempt",
                           "retry_count": 0, "targets": [{"ref": "h1", "state": "resolved"}]},
                    "c2": {"closure_id": "c2", "status": "open", "trigger_kind": "attempt",
                           "retry_count": 2, "targets": [{"ref": "h2", "state": "resolved"},
                                                         {"ref": "h2/next@2", "state": "pending"}]},
                },
            }
            (output / "artifacts" / "hypothesis-ledger.json").write_text(
                json.dumps(document, ensure_ascii=False), encoding="utf-8")
            file_run = types.SimpleNamespace(
                ledger_path=LEDGER_PATH,
                ledger_archived={"archived": True, "bytes": 1500, "sha256": "x" * 64})
            block = ledger_manifest_block(fake_spec("b1"), file_run, scratch)

            self.assertEqual(block["closures"]["distinct_closures"], 2)
            self.assertEqual(block["closures"]["outcomes"], {"complete": 1, "unresolved": 0, "open": 1})
            self.assertEqual([row["closure_id"] for row in block["closures"]["closures"]], ["c1", "c2"])
            self.assertEqual(block["closures"]["closures"][1]["pending"], ["h2/next@2"])
            self.assertEqual(block["closure_judgments"]["attempts"], 4)
            self.assertEqual(block["closure_judgments"]["distinct_closures"], 2)
            self.assertEqual(block["closure_judgments"]["complete_judgments"], 2)
            self.assertEqual(block["closure_judgments"]["incomplete_judgments"], 2)
            self.assertEqual(block["closure_judgments"]["attempts_by_closure"], {"c1": 2, "c2": 2})
            self.assertEqual(block["closure_judgments"]["write_rejected"], 1)
            self.assertEqual(block["closure_judgments"]["judging_sessions"], 2)

    def test_block_absent_without_ledger(self):
        import tempfile
        from pathlib import Path

        from experiments.runner import ledger_manifest_block

        with tempfile.TemporaryDirectory() as tmp:
            plain = types.SimpleNamespace(ledger_path=None, ledger_archived=None)
            self.assertIsNone(ledger_manifest_block(fake_spec("b0"), plain, Path(tmp)))
            self.assertIsNone(ledger_manifest_block(fake_spec("b1"), None, Path(tmp)))


if __name__ == "__main__":
    unittest.main()
