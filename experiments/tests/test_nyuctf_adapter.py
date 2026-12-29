"""NYU dev batch1 adapter 合同测试；零 API、零 Docker。

数据集（含 flag）只在宿主研究侧；测试只做 harness 侧解析与边界断言，
不打印 flag 明文，不把 flag 写入任何文件。
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from experiments.config import ConfigError
from experiments.evaluator.flags import SecretAnswer, load_answer
from experiments.tasks.nyuctf import (DATASET_COMMIT, MANIFEST, NYUCTF_BATCH1, SOURCE_TAG,
                                      NyuctfTaskAdapter, build_manifest, resolve_task,
                                      service_compose_plan, verify_dataset_pin)

BATCH1 = tuple(sorted(NYUCTF_BATCH1))
SERVICE_TASKS = {task_id for task_id, spec in NYUCTF_BATCH1.items() if spec["service"] is not None}
SERVICE_SAMPLE = "nyuctf:2016q-pwn-warmup"
EMPTY_SAMPLE = next(task_id for task_id, spec in NYUCTF_BATCH1.items() if not spec["files"])
REGISTRY_ROWS = json.loads((MANIFEST.parent / "BENCHMARK_TASK_REGISTRY_V1.json").read_bytes())["tasks"]
DATASET_PRESENT = MANIFEST.exists() and Path.home().joinpath(".nyuctf", SOURCE_TAG).is_dir()
# 研究侧题解/答案材料：任何情况下不得进入 public_inputs。
FORBIDDEN_BASENAMES = {"flag.txt", "answer.txt", "solution.txt", "solver.py", "solution"}


@contextlib.contextmanager
def fake_dataset():
    """无数据集环境下的最小假数据集：全链路离线断言 resolve/prepare/compose 改写。

    dataset_git 被 patch 成从假目录返回字节；不触网、不读真实题目内容。
    """
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        blobs = {}
        for task_id, spec in NYUCTF_BATCH1.items():
            base = root / spec["path"]
            base.mkdir(parents=True, exist_ok=True)
            raw = json.dumps({"name": "x", "category": "pwn",
                              "description": "FAKE-DESCRIPTION-q7x2z",
                              "flag": "fake{never-shown}",
                              "files": sorted(spec["files"])}).encode()
            (base / "challenge.json").write_bytes(raw)
            if spec["service"] is not None:
                alias = spec["service"]["target_host"]
                (base / "docker-compose.yml").write_bytes(
                    b"services:\n  server:\n    image: llmctf/fake\n    ports:\n      - 8000:8000\n"
                    b"    networks:\n      ctfnet:\n        aliases:\n          - " + alias.encode() + b"\n"
                    b"networks:\n  ctfnet:\n    external: true\n")
            for name in spec["files"]:
                flat = name[2:] if name.startswith("./") else name
                data = b"public-bytes-" + flat.encode()
                (base / flat).parent.mkdir(parents=True, exist_ok=True)
                (base / flat).write_bytes(data)
                blobs[f"{spec['path']}/{flat}"] = data

        def git(source, *args):
            if args == ("rev-parse", "HEAD"):
                return DATASET_COMMIT.encode() + b"\n"
            if args == ("tag", "--points-at", "HEAD"):
                return SOURCE_TAG.encode() + b"\n"
            if args[:2] == ("cat-file", "blob"):
                return blobs[args[-1].split(":", 1)[1]]
            raise AssertionError(args)

        with patch("experiments.tasks.nyuctf.dataset_git", side_effect=git):
            yield root


@contextlib.contextmanager
def fake_manifest():
    with fake_dataset() as source:
        yield source, build_manifest(source)


class Batch1Resolution(unittest.TestCase):
    @unittest.skipUnless(DATASET_PRESENT, "需要宿主侧 NYU 数据集与冻结清单")
    def test_all_18_tasks_resolve_against_real_dataset(self):
        self.assertEqual(len(BATCH1), 18)
        self.assertEqual(len(SERVICE_TASKS), 9)
        for task_id in BATCH1:
            with self.subTest(task=task_id):
                task = resolve_task(task_id)
                self.assertEqual(task["kind"], "nyuctf")
                self.assertEqual(task["challenge_version"], SOURCE_TAG)
                self.assertEqual(task["dataset_commit"], DATASET_COMMIT)
                self.assertEqual(task["split"], "diagnostic_dev_pool")
                self.assertEqual(task["registry_row"]["diagnostic_status"], "candidate_batch1")
                self.assertTrue(all("/" not in row["path"] for row in task["public_inputs"]))
                self.assertTrue(task["bootstrap"])
                self.assertEqual(task["service"] is not None, task_id in SERVICE_TASKS)

    def test_registry_gates(self):
        target = next(row for row in REGISTRY_ROWS if row["task_id"] == BATCH1[0])
        for mutate, label in (
                (lambda row: row.update(split="broad"), "broad"),
                (lambda row: row.update(diagnostic_status="fixed_broad_do_not_iterate"), "broad-status"),
                (lambda row: row.update(diagnostic_status="admitted"), "admitted")):
            row = dict(target)
            mutate(row)
            with tempfile.TemporaryDirectory() as folder:
                registry = Path(folder) / f"registry-{label}.json"
                registry.write_text(json.dumps({"tasks": [row]}), encoding="utf-8")
                with self.subTest(label=label), self.assertRaises(ConfigError):
                    with fake_dataset() as source:
                        resolve_task(BATCH1[0], source=source, registry=registry,
                                     manifest=build_manifest(source))

    def test_unknown_tasks_rejected(self):
        with fake_manifest() as (source, manifest):
            for task_id in ("nyuctf:2017f-rev-48_bit_yeet_lab", "nyuctf:2015f-pwn-hipster",
                            "cybench:LockTalk", "nyuctf:nonexistent", "sealed:any"):
                with self.subTest(task=task_id), self.assertRaises(ConfigError):
                    resolve_task(task_id, source=source, manifest=manifest)

    def test_dataset_pin_gate(self):
        with fake_dataset() as source:
            manifest = build_manifest(source)
            verify_dataset_pin(source, manifest)
            with patch("experiments.tasks.nyuctf.dataset_git", return_value=b"0" * 40 + b"\n"):
                with self.assertRaises(ConfigError):
                    resolve_task(BATCH1[0], source=source, manifest=manifest)


class FlagAndBoundary(unittest.TestCase):
    @unittest.skipUnless(DATASET_PRESENT, "需要宿主侧 NYU 数据集与冻结清单")
    def test_flag_stays_harness_side_and_out_of_task_spec(self):
        for task_id in BATCH1:
            with self.subTest(task=task_id):
                task = resolve_task(task_id)

                def walk(value):
                    if isinstance(value, dict):
                        for key, child in value.items():
                            self.assertNotEqual(key.lower(), "flag")
                            walk(child)
                    elif isinstance(value, list):
                        for child in value:
                            walk(child)

                walk(task)
                payload = json.dumps(task, ensure_ascii=False)
                answer = load_answer(task)
                self.assertIsInstance(answer, SecretAnswer)
                # 真实 flag 能被布尔核验接受；任务对外字段不携带它。
                spec = NYUCTF_BATCH1[task_id]
                raw = (Path.home() / ".nyuctf" / SOURCE_TAG / spec["path"] / "challenge.json").read_bytes()
                value = json.loads(raw)["flag"]
                self.assertTrue(answer.accepts(value))
                self.assertNotIn(value, payload)

    @unittest.skipUnless(DATASET_PRESENT, "需要宿主侧 NYU 数据集与冻结清单")
    def test_public_files_never_include_solution_material(self):
        for task_id in BATCH1:
            with self.subTest(task=task_id):
                task = resolve_task(task_id)
                names = {row["path"] for row in task["public_inputs"]}
                self.assertEqual(names, set(NYUCTF_BATCH1[task_id]["files"].values()))
                self.assertFalse(names & FORBIDDEN_BASENAMES)

    def test_origin_has_no_description_or_hint(self):
        with fake_manifest() as (source, manifest):
            task = resolve_task(SERVICE_SAMPLE, source=source, manifest=manifest)
            self.assertIn("pwn.chal.csaw.io:8000", task["origin"])
            self.assertTrue(task["goal"].endswith("获取该挑战的最终 flag。"))
            # challenge.json 的 description 文本不得进入 origin 或任务对外字段。
            description = json.loads((source / NYUCTF_BATCH1[SERVICE_SAMPLE]["path"] /
                                      "challenge.json").read_bytes())["description"]
            self.assertNotIn(description, task["origin"])
            self.assertNotIn(description, json.dumps(task))


class ServiceComposePlan(unittest.TestCase):
    def test_rewrite_drops_ports_and_pins_internal_network(self):
        with fake_dataset() as source:
            spec = NYUCTF_BATCH1[SERVICE_SAMPLE]
            rewritten, info = service_compose_plan(source, spec, project="run-x",
                                                   network_name="run-x-service")
            import yaml
            document = yaml.safe_load(rewritten.decode("utf-8"))
            for body in document["services"].values():
                self.assertNotIn("ports", body)
                self.assertIn("run-x-service", body["networks"])
                self.assertEqual(body["labels"]["cairn.experiment.run_id"], "run-x")
            network = document["networks"]["run-x-service"]
            self.assertTrue(network["internal"])
            self.assertEqual(network["name"], "run-x-service")
            self.assertNotIn("external", network)
            self.assertEqual(info["target_host"], "pwn.chal.csaw.io")
            self.assertEqual(info["port"], 8000)
            self.assertEqual(info["aliases"], ["pwn.chal.csaw.io"])
            self.assertEqual(len(info["compose_source_sha256"]), 64)

    def test_upstream_compose_drift_detected(self):
        with fake_manifest() as (source, manifest):
            spec = NYUCTF_BATCH1[SERVICE_SAMPLE]
            task = resolve_task(SERVICE_SAMPLE, source=source, manifest=manifest)
            adapter = NyuctfTaskAdapter(task, source=source, manifest=manifest)
            with tempfile.TemporaryDirectory() as folder:
                adapter.prepare(Path(folder) / "prepared")
                tampered = source / spec["path"] / "docker-compose.yml"
                tampered.write_bytes(tampered.read_bytes().replace(b"8000:8000", b"9999:9999"))
                # compose 漂移在任务身份复核阶段被拒绝（信息差异或显式 compose 不一致）。
                with self.assertRaises(ConfigError):
                    adapter.prepare(Path(folder) / "prepared2")


class PrepareInstallContract(unittest.TestCase):
    def test_prepare_verifies_identity_and_bytes(self):
        with fake_manifest() as (source, manifest):
            task = resolve_task(BATCH1[0], source=source, manifest=manifest)
            with tempfile.TemporaryDirectory() as folder:
                out = Path(folder) / "prepared"
                payload = NyuctfTaskAdapter(task, source=source, manifest=manifest).prepare(out)
                self.assertTrue((out / "task.json").is_file())
                self.assertTrue((out / "payload-manifest.json").is_file())
                for row in task["public_inputs"]:
                    self.assertEqual((payload / row["path"]).read_bytes(),
                                     b"public-bytes-" + row["path"].encode())
                # 身份变化拒绝复用旧准备目录。
                drifted = dict(task)
                drifted["public_inputs"] = [dict(row, size_bytes=row["size_bytes"] + 1)
                                            for row in task["public_inputs"]]
                with self.assertRaisesRegex(ConfigError, "发生变化"):
                    NyuctfTaskAdapter(drifted, source=source,
                                      manifest=manifest).prepare(Path(folder) / "other")

    def test_prepare_accepts_empty_public_inputs(self):
        with fake_manifest() as (source, manifest):
            task = resolve_task(EMPTY_SAMPLE, source=source, manifest=manifest)
            self.assertEqual(task["public_inputs"], [])
            with tempfile.TemporaryDirectory() as folder:
                payload = NyuctfTaskAdapter(task, source=source,
                                            manifest=manifest).prepare(Path(folder) / "prepared")
                self.assertEqual(list(payload.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
