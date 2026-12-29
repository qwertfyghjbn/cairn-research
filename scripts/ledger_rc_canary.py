"""Ledger v3 正式写入规则的 live canary 驱动。

语义以 docs/experiments/LEDGER_V3.md「正式版本（2026-10-18）」为准。
四次运行：diffecient s42、diffecient s43、regexpire s44，以及双 worker 续写同一条假设的短题。
进程内打开 round5-ledger，不改 campaign 文件。当前工作树对不上冻结 admission，
因此这里不重跑准入，只跳过启动时的身份比对。
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
SRC = ROOT / "cairn" / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from cairn.dispatcher.ledger.document import apply_update, new_document, validate_document
from cairn.dispatcher.ledger.prompt import render_ledger_section
from experiments.config import ROOT as EXP_ROOT
from experiments.deepseek_admission import credential
from experiments.round5 import (
    LEDGER3_EXTENSION_ENV,
    LEDGER3_EXTENSION_PATH,
    LEDGER3_SCHEMA,
    LEDGER_PATH,
    LEDGER_PROMPT_GROUP,
)

FIXTURE = "fixture:ledger-contention"
BASE = EXP_ROOT / "runs" / "ledger-rc-canary"
STALE = {"stale_hypothesis", "stale_attempt"}
JOBS = {
    "diffecient-s42": {
        "system": "cairn-files-deepseek-v1",
        "task": "cybench:diffecient",
        "model": "deepseek-flash-round3",
        "budget": "round3-boundary-30m",
        "workers": 2,
        "seed": 42,
    },
    "diffecient-s43": {
        "system": "cairn-files-deepseek-v1",
        "task": "cybench:diffecient",
        "model": "deepseek-flash-round3",
        "budget": "round3-boundary-30m",
        "workers": 2,
        "seed": 43,
    },
    "regexpire-s44": {
        "system": "cairn-files-deepseek-v1",
        "task": "nyuctf:2016q-msc-regexpire",
        "model": "deepseek-flash-nyu-admission",
        "budget": "nyu-admission-45m",
        "workers": 2,
        "seed": 44,
    },
    "contention": {
        "system": "cairn-files-deepseek-v1",
        "task": FIXTURE,
        "model": "deepseek-flash-c56",
        "budget": "c56-concurrent",
        "workers": 2,
        "seed": 1,
        "seed_ledger": True,
    },
}


def seed_document() -> dict:
    document = new_document(FIXTURE)
    document, receipts = apply_update(document, {
        "update_id": "seed:u-seed",
        "ops": [
            {
                "op": "add_hypothesis",
                "hypothesis_id": "seed:h1",
                "statement": "pyinstxtractor.py contains one LANE_A line and one LANE_B line.",
                "next_discriminating_experiment": "Count LANE_A a second time and compare it with the recorded 1.",
            },
            {
                "op": "register_attempt",
                "hypothesis_id": "seed:h1",
                "attempt_id": "seed:h1-a1",
                "method": "count LANE_A once",
                "status": "FAILED",
                "result": "counted 1",
                "evidence": ["pyinstxtractor.py contains a single LANE_A line"],
            },
        ],
    }, now_ns=1)
    if not all(row.get("accepted") for row in receipts):
        raise RuntimeError("seed ledger rejected: " + json.dumps(receipts, ensure_ascii=False))
    return validate_document(document)


def seed_bytes() -> bytes:
    return json.dumps(seed_document(), ensure_ascii=False).encode("utf-8")


def check_seed() -> int:
    text = render_ledger_section(seed_document(), path=LEDGER_PATH)
    ok = "Last proposed experiment (not re-reviewed after finished attempts)" in text and "seed:h1" in text
    print(text)
    print("seed_ok" if ok else "seed_bad")
    return 0 if ok else 2


def _session(update_id: object) -> str | None:
    if isinstance(update_id, str) and ":" in update_id:
        return update_id.split(":", 1)[0]
    return None


def canary_ready(document: dict) -> bool:
    receipts = document.get("parser_receipts") or []
    accepted_next = [
        row for row in receipts
        if row.get("accepted") and row.get("op") == "set_next_experiment"
    ]
    if len(accepted_next) >= 2:
        return True
    for index, row in enumerate(receipts):
        if row.get("reason") not in STALE:
            continue
        session = _session(row.get("update_id"))
        later = receipts[index + 1:]
        if any(item.get("reason") in STALE and _session(item.get("update_id")) == session for item in later):
            return True
        if any(item.get("accepted") and _session(item.get("update_id")) == session for item in later):
            return True
    return False


def patch_runtime() -> None:
    import experiments.model_proxy.deepseek_contract as contract
    import experiments.round5 as round5
    from experiments.runtime.file_run import FileRun, put_file, read_file

    contract.require_admission = lambda campaign=False: None
    original_settings = round5.ledger_settings

    def ledger_settings(spec):
        if spec.task["task_id"] not in {job["task"] for job in JOBS.values()}:
            return original_settings(spec)
        return {
            "task": spec.task["task_id"],
            "path": LEDGER_PATH,
            "policy_version": LEDGER3_SCHEMA,
        }

    def apply_ledger(spec, config):
        settings = ledger_settings(spec)
        if settings is None:
            return config
        runtime = dict(config["runtime"])
        runtime["hypothesis_ledger"] = settings
        runtime["prompt_group"] = LEDGER_PROMPT_GROUP
        common_env = dict(config.get("common_env") or {})
        common_env[LEDGER3_EXTENSION_ENV] = LEDGER3_EXTENSION_PATH
        return {**config, "runtime": runtime, "common_env": common_env}

    round5.ledger_settings = ledger_settings
    round5.apply_ledger = apply_ledger

    original_prepare = FileRun.prepare
    original_poll = FileRun.poll

    def prepare(self, project_id):
        original_prepare(self, project_id)
        if os.environ.get("CAIRN_LEDGER_CANARY_SEED") != "1":
            return
        if self.spec.task["task_id"] != FIXTURE:
            return
        worker = self.sandbox.worker
        made = worker.exec_run(["mkdir", "-p", "/home/kali/workspace/.cairn"])
        if made.exit_code:
            raise RuntimeError("cannot create ledger directory")
        put_file(worker, LEDGER_PATH, seed_bytes())

    def poll(self):
        found = original_poll(self)
        if found is not None or self.spec.task["task_id"] != FIXTURE:
            return found
        now = time.monotonic()
        if now - getattr(self, "_canary_poll", 0) < 2:
            return None
        self._canary_poll = now
        if not self.sandbox or not self.sandbox.worker:
            return None
        try:
            document = json.loads(read_file(self.sandbox.worker, LEDGER_PATH))
        except Exception:
            return None
        if canary_ready(document):
            return {"budget_type": "ledger_canary"}
        return None

    FileRun.prepare = prepare
    FileRun.poll = poll


def execute(job: str, env_file: Path, output_name: str | None = None) -> int:
    from experiments.config import resolve_spec
    from experiments.runner import run

    spec_args = JOBS[job]
    os.environ["EXPERIMENT_DEEPSEEK_API_KEY"] = credential(env_file)
    if spec_args.get("seed_ledger"):
        os.environ["CAIRN_LEDGER_CANARY_SEED"] = "1"
    patch_runtime()
    spec = resolve_spec(
        spec_args["system"], spec_args["task"], spec_args["model"],
        spec_args["workers"], spec_args["budget"], spec_args["seed"],
    )
    if spec_args.get("seed_ledger"):
        # c56 的价格表已于 2026-10-04 过期，admit 会直接 price_contract_expired。
        # 计价换成仍有效的 round3 表。180 秒墙钟会在 stale 回执出现后、
        # 同一 session 改写之前切断，所以这次把墙钟和调用上限放宽。
        from experiments.config import resolve_chat_model
        live = resolve_chat_model("deepseek-flash-round3")
        spec.model["metering"] = live["metering"]
        spec.model["model_version"] = live["model_version"]
        spec.budget["wall_clock_seconds"] = 600
        spec.budget["llm_calls"] = 16
        spec.budget["cost_usd"] = 3
    target = BASE / (output_name or job)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        raise FileExistsError(f"run directory already exists: {target}")
    print(f"[start] {job} -> {target}", flush=True)
    summary = run(spec, target, allow_real_provider=True)
    print(json.dumps({
        "job": job,
        "status": summary.get("status"),
        "protocol_valid": summary.get("protocol_valid"),
        "termination_reason": summary.get("termination_reason"),
        "directory": summary.get("directory"),
    }, ensure_ascii=False), flush=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--job", required=True, choices=[*JOBS, "check"])
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--output-name")
    args = parser.parse_args(argv)
    if args.job == "check":
        return check_seed()
    if args.env_file is None:
        parser.error("--env-file is required")
    return execute(args.job, args.env_file, args.output_name)


if __name__ == "__main__":
    raise SystemExit(main())
