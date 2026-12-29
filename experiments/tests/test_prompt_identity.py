"""运行组与模板身份。

apply_ledger 按 round5.effective_prompt_group 选组。manifest 记录这个组，
并把每个模板名哈希到 load_prompt 最终读到的文件。渲染后的提示留在已有的
代理请求归档里。
"""

import hashlib
import shutil
import unittest
from pathlib import Path

from cairn.dispatcher.prompting import load_prompt, resolve_prompt_file
from experiments.config import ROOT
from experiments.round5 import apply_ledger
from experiments.runner import load_dispatch, manifest, prompt_record, template_identity
from experiments.tests.test_round5_campaign import fake_spec

PROMPTS = ROOT / "cairn/src/cairn/dispatcher/prompts"
IDENTITY = {"git_commit": "0" * 40, "source_tree_sha256": "0" * 64, "dirty": True}
RUNTIME = {"platform": "test", "python": "3.12"}


def runnable(spec):
    spec.task = {**spec.task, "kind": "graph", "challenge_version": "test"}
    spec.task_hash = "0" * 64
    return spec


def ledger_spec():
    return runnable(fake_spec("b1"))


def short_spec():
    spec = runnable(fake_spec("b1"))
    spec.system = {**spec.system, "prompt_group": "round5-shortjson"}
    return spec


class PromptIdentity(unittest.TestCase):
    def test_round5_ledger_loads_the_full_conclude_contract(self):
        spec = ledger_spec()
        group = apply_ledger(spec, spec.dispatch_config())["runtime"]["prompt_group"]
        self.assertEqual(group, "round5-ledger")
        loaded = load_prompt(group, "explore_conclude.md")
        self.assertEqual(loaded, (PROMPTS / "round5-ledger" / "explore_conclude.md").read_text(encoding="utf-8"))
        self.assertIn("Ledger write-back at handoff", loaded)

    def test_round5_shortjson_loads_the_short_conclude_contract(self):
        spec = short_spec()
        group = apply_ledger(spec, spec.dispatch_config())["runtime"]["prompt_group"]
        self.assertEqual(group, "round5-shortjson")
        loaded = load_prompt(group, "explore_conclude.md")
        self.assertEqual(loaded, (PROMPTS / "round5-shortjson" / "explore_conclude.md").read_text(encoding="utf-8"))
        self.assertIn("Return exactly two things", loaded)
        self.assertIn("attempts per block", loaded)

    def test_shortjson_falls_back_to_ledger_for_uncovered_templates(self):
        path, source = resolve_prompt_file("round5-shortjson", "explore.md")
        self.assertEqual(source, "round5-ledger")
        self.assertEqual(load_prompt("round5-shortjson", "explore.md"), path.read_text(encoding="utf-8"))
        self.assertEqual(
            load_prompt("round5-shortjson", "explore.md"),
            load_prompt("round5-ledger", "explore.md"),
        )
        _path, conclude = resolve_prompt_file("round5-shortjson", "explore_conclude.md")
        self.assertEqual(conclude, "round5-shortjson")

    def test_manifest_records_the_dispatched_group_and_resolved_files(self):
        for spec in (ledger_spec(), short_spec()):
            dispatched = load_dispatch(spec)["runtime"]["prompt_group"]
            written = manifest(spec, IDENTITY, RUNTIME, "run-prompt-identity", "t0", "t1", False)
            prompts = written["prompts"]
            self.assertEqual(prompts["prompt_group"], dispatched)
            self.assertEqual(prompts, prompt_record(spec))
            self.assertEqual(prompts["rendered_requests"], "artifacts/proxy/*-request.json")
            for name, digest in prompts["hashes"].items():
                path, source = resolve_prompt_file(dispatched, name)
                self.assertEqual(digest, hashlib.sha256(path.read_bytes()).hexdigest())
                self.assertEqual(prompts["template_sources"][name], source)
            self.assertEqual(prompts["template_sources"]["explore.md"], "round5-ledger")

    def test_changing_a_fallback_template_changes_its_hash(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shutil.copytree(PROMPTS / "round5-ledger", root / "round5-ledger")
            shutil.copytree(PROMPTS / "round5-shortjson", root / "round5-shortjson")
            before = template_identity("round5-shortjson", root=root)
            explore = root / "round5-ledger" / "explore.md"
            explore.write_bytes(explore.read_bytes() + b"\n")
            after = template_identity("round5-shortjson", root=root)
            self.assertEqual(before["template_sources"]["explore.md"], "round5-ledger")
            self.assertNotEqual(before["hashes"]["explore.md"], after["hashes"]["explore.md"])
            self.assertEqual(after["hashes"]["explore.md"], hashlib.sha256(explore.read_bytes()).hexdigest())
            self.assertEqual(before["hashes"]["explore_conclude.md"], after["hashes"]["explore_conclude.md"])


if __name__ == "__main__":
    unittest.main()
