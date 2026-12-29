"""ledger3 pilot 冻结合同：schema v3、Pi 扩展注入、任务清单与身份隔离（零 API）。

admission 的受控测试按通用分支运行本模块（experiments.tests.test_ledger3pilot）。
所有断言零 API、零 Docker；只读合同文件与扩展源码，不写任何归档。
"""

import json
import types
import unittest

from experiments.config import CONFIG_ROOT, ROOT, digest, profile
from experiments.round5 import (
    LEDGER3_CONFIG,
    LEDGER3_EXTENSION_ENV,
    LEDGER3_EXTENSION_PATH,
    LEDGER3_KEY,
    LEDGER3_MODEL,
    LEDGER3_MODEL_SOURCE,
    LEDGER3_OBSERVED_RELATIVE,
    LEDGER3_PRICE,
    LEDGER3_PRICE_SOURCE,
    LEDGER3_SCHEMA,
    LEDGER3_SEED,
    LEDGER3_TASK,
    LEDGER3_WORKERS,
    LEDGER_PATH,
    LEDGER_PROMPT_GROUP,
    LEDGER_SCHEMA,
    OBSERVED_RELATIVE,
    PLACEHOLDER_SHA,
    apply_ledger,
    ledger_settings,
)
from experiments.tasks.files import resolve_task

CAMPAIGN = profile("campaigns", LEDGER3_CONFIG, CONFIG_ROOT)


def ledger3_spec():
    """轻量 spec：与 RunSpec 在 ledger_settings/apply_ledger 读取的字段同形。"""
    model = profile("models", LEDGER3_MODEL, CONFIG_ROOT)
    system = profile("systems", CAMPAIGN["system"], CONFIG_ROOT)
    return types.SimpleNamespace(
        model=model, system=system, seed=LEDGER3_SEED,
        task={"task_id": LEDGER3_TASK, "kind": "files"},
        budget=profile("budgets", CAMPAIGN["budget"], CONFIG_ROOT), workers=LEDGER3_WORKERS,
        dispatch_config=lambda *a, **k: {"runtime": {"prompt_group": "default"}, "workers": []})


def round5_b1_spec():
    from experiments.tests.test_round5_campaign import fake_spec

    return fake_spec("b1")


class Ledger3CampaignContract(unittest.TestCase):
    def test_single_condition_pins_task_seed_workers(self):
        self.assertEqual(CAMPAIGN["tasks"], [LEDGER3_TASK])
        self.assertEqual(CAMPAIGN["seeds"], [LEDGER3_SEED])
        self.assertEqual(CAMPAIGN["workers"], [LEDGER3_WORKERS])
        self.assertEqual(CAMPAIGN["run_order"], ["flecksofgold-w2-s59"])
        self.assertEqual(CAMPAIGN["max_runs"], 1)
        self.assertEqual(CAMPAIGN["campaign_id"], LEDGER3_CONFIG)
        self.assertEqual(CAMPAIGN["arm"], "ledger3")
        self.assertEqual(digest(resolve_task(LEDGER3_TASK)), CAMPAIGN["task_hashes"][LEDGER3_TASK])
        self.assertEqual(list(CAMPAIGN["task_hashes"]), [LEDGER3_TASK])

    def test_ledger_block_pins_v3_and_extension(self):
        ledger = CAMPAIGN["hypothesis_ledger"]
        self.assertTrue(ledger["enabled"])
        self.assertEqual(ledger["schema"], LEDGER3_SCHEMA)
        self.assertEqual(ledger["path"], LEDGER_PATH)
        self.assertEqual(ledger["prompt_group"], LEDGER_PROMPT_GROUP)
        extension = ledger["pi_extension"]
        self.assertEqual(extension["env"], LEDGER3_EXTENSION_ENV)
        self.assertEqual(extension["container_path"], LEDGER3_EXTENSION_PATH)

    def test_model_and_price_derive_from_round5_b1_sources(self):
        model = profile("models", LEDGER3_MODEL, CONFIG_ROOT)
        source = profile("models", LEDGER3_MODEL_SOURCE, CONFIG_ROOT)
        self.assertEqual(model, {**source, "metering": {**source["metering"],
                                                        "price_table": LEDGER3_PRICE}})
        self.assertEqual(profile("prices", LEDGER3_PRICE, CONFIG_ROOT),
                         profile("prices", LEDGER3_PRICE_SOURCE, CONFIG_ROOT))

    def test_registry_entry_and_alias_injectivity(self):
        from experiments.model_proxy.deepseek_contract import CAMPAIGNS, campaign_for_model, campaign_for_price

        self.assertIn(LEDGER3_KEY, CAMPAIGNS)
        self.assertEqual(CAMPAIGNS[LEDGER3_KEY]["config"], LEDGER3_CONFIG)
        self.assertEqual(CAMPAIGNS[LEDGER3_KEY]["model"], LEDGER3_MODEL)
        self.assertEqual(CAMPAIGNS[LEDGER3_KEY]["prices"], LEDGER3_PRICE)
        self.assertEqual(campaign_for_price(LEDGER3_PRICE), LEDGER3_KEY)
        self.assertEqual(campaign_for_model(LEDGER3_MODEL), LEDGER3_KEY)

    def test_observed_evidence_path_is_ledger3_own(self):
        self.assertEqual(CAMPAIGN["observed_evidence"]["path"], LEDGER3_OBSERVED_RELATIVE)
        self.assertNotEqual(CAMPAIGN["observed_evidence"]["path"], OBSERVED_RELATIVE)


class Ledger3RuntimeInjection(unittest.TestCase):
    def test_ledger_settings_use_v3_for_ledger3(self):
        settings = ledger_settings(ledger3_spec())
        self.assertEqual(settings, {"task": LEDGER3_TASK, "path": LEDGER_PATH,
                                    "policy_version": LEDGER3_SCHEMA})

    def test_round5_b1_settings_stay_v2(self):
        # 回归：round5 识别分支不受 ledger3 扩展影响。
        spec = round5_b1_spec()
        self.assertEqual(ledger_settings(spec)["policy_version"], LEDGER_SCHEMA)

    def test_apply_ledger_injects_extension_env_only_for_ledger3(self):
        patched = apply_ledger(ledger3_spec(), ledger3_spec().dispatch_config())
        self.assertEqual(patched["common_env"], {LEDGER3_EXTENSION_ENV: LEDGER3_EXTENSION_PATH})
        self.assertEqual(patched["runtime"]["hypothesis_ledger"]["policy_version"], LEDGER3_SCHEMA)
        self.assertEqual(patched["runtime"]["prompt_group"], LEDGER_PROMPT_GROUP)
        untouched = apply_ledger(round5_b1_spec(), round5_b1_spec().dispatch_config())
        self.assertNotIn("common_env", untouched)
        self.assertEqual(untouched["runtime"]["hypothesis_ledger"]["policy_version"], LEDGER_SCHEMA)

    def test_dispatch_config_supports_common_env_merge(self):
        from cairn.dispatcher.config import DispatchConfig

        self.assertIn("common_env", DispatchConfig.model_fields)

    def test_runtime_installs_extension_from_worker_env(self):
        import tempfile
        from pathlib import Path

        from cairn.dispatcher.ledger.runtime import _install_pi_extension, _worker_env

        source = (ROOT / "cairn/src/cairn/dispatcher/ledger/pi_extension.ts").read_text(encoding="utf-8")
        enabled = types.SimpleNamespace(workers=[types.SimpleNamespace(
            name="pi-001", env={LEDGER3_EXTENSION_ENV: LEDGER3_EXTENSION_PATH})])
        disabled = types.SimpleNamespace(workers=[types.SimpleNamespace(name="pi-001", env={})])
        with tempfile.TemporaryDirectory() as tmp:
            installed: list[tuple[str, str, str]] = []
            manager = types.SimpleNamespace(
                replace_file=lambda *args: installed.append(args))
            _install_pi_extension(enabled, manager, "container-x", "pi-001")
            self.assertEqual(installed, [("container-x", LEDGER3_EXTENSION_PATH, source)])
            empty = types.SimpleNamespace(replace_file=lambda *a: self.fail("不应写扩展"))
            _install_pi_extension(disabled, empty, "container-x", "pi-001")
            _install_pi_extension(enabled, empty, "container-x", None)
        self.assertEqual(_worker_env(enabled, "pi-001").get(LEDGER3_EXTENSION_ENV), LEDGER3_EXTENSION_PATH)
        self.assertEqual(_worker_env(enabled, "missing"), {})

    def test_extension_source_matches_dispatcher_contract(self):
        from cairn.dispatcher.ledger.propagate import LEDGER_READ_CHANGES_TOOL, NOTICE_MARKER

        source = (ROOT / "cairn/src/cairn/dispatcher/ledger/pi_extension.ts").read_text(encoding="utf-8")
        self.assertIn(LEDGER_READ_CHANGES_TOOL, source)
        self.assertIn(NOTICE_MARKER, source)
        self.assertIn("CAIRN_LEDGER_PATH", source)
        self.assertIn("registerTool", source)
        self.assertIn('deliverAs: "steer"', source)


class Ledger3ObservationContract(unittest.TestCase):
    def test_watch_stats_distinguish_model_visible_channel(self):
        from cairn.dispatcher.ledger.watch import LedgerWatch

        watch = LedgerWatch(types.SimpleNamespace(), settings=None)
        self.assertIn("model_visible_steers", watch.stats)
        self.assertIn("ledger_tool_pulls", watch.stats)
        # 内部 notices 是另一个口径：不计入模型可见计数。
        self.assertNotIn("notices", watch.stats)

    def test_manifest_block_aggregates_new_counters(self):
        import tempfile
        from pathlib import Path

        from experiments.runner import ledger_manifest_block

        with tempfile.TemporaryDirectory() as tmp:
            scratch = Path(tmp)
            lines = [json.dumps({"kind": "watch_delta", "session_id": "s1",
                                 "model_visible_steers": 2, "ledger_tool_pulls": 1,
                                 "assistant_turns": 3})]
            (scratch / "ledger-observations.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
            file_run = types.SimpleNamespace(ledger_path=LEDGER_PATH, ledger_archived=None)
            block = ledger_manifest_block(ledger3_spec(), file_run, scratch)
            self.assertEqual(block["watch_totals"]["model_visible_steers"], 2)
            self.assertEqual(block["watch_totals"]["ledger_tool_pulls"], 1)
            self.assertEqual(block["settings"]["policy_version"], LEDGER3_SCHEMA)

    def test_gateway_admits_ledger_read_changes_tool(self):
        from experiments.model_proxy.offline_policy import TOOLS, validate_offline_payload

        self.assertIn("ledger_read_changes", TOOLS)
        validate_offline_payload({
            "model": "deepseek-flash",
            "messages": [{"role": "user", "content": "hello"}],
            "stream": True,
            "stream_options": {"include_usage": True},
            "max_completion_tokens": 2048,
            "store": False,
            "tools": [{
                "type": "function",
                "function": {
                    "name": "ledger_read_changes",
                    "description": "Return unseen ledger updates.",
                    "parameters": {"type": "object", "properties": {}},
                    "strict": False,
                },
            }],
        })

    def test_prompt_group_validates_for_v3_tokens(self):
        from cairn.dispatcher.config import validate_prompt_resources

        validate_prompt_resources(LEDGER_PROMPT_GROUP)


if __name__ == "__main__":
    unittest.main()
