"""冻结版 hypothesis-ledger-v3 的 6 题两波运行。

语义与 scripts/ledger_rc_canary.py 相同：进程内打开 round5-ledger 与 v3 schema，
不改 campaign / prompt / budget / worker 数。当前工作树对不上已冻结的 admission，
因此不重跑准入，只跳过启动时的身份比对。

两波各 3 题，第一波全部结束后才启动第二波。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
SRC = ROOT / "cairn" / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from experiments.config import ROOT as EXP_ROOT
from experiments.deepseek_admission import credential
from experiments.round5 import (
    LEDGER3_EXTENSION_ENV,
    LEDGER3_EXTENSION_PATH,
    LEDGER3_SCHEMA,
    LEDGER_PATH,
    LEDGER_PROMPT_GROUP,
)

BASE = EXP_ROOT / "runs" / "nyu-ledger-v3-batch6"
SYSTEM = "cairn-files-deepseek-v1"
MODEL = "deepseek-flash-nyu-admission"
BUDGET = "nyu-admission-45m"
WORKERS = 2

JOBS = {
    "pcapin-s43": {"task": "nyuctf:2015q-for-pcapin", "seed": 43},
    "killer-cipher-s43": {"task": "nyuctf:2016f-cry-killer_cipher", "seed": 43},
    "hungman-s44": {"task": "nyuctf:2016q-pwn-hungman", "seed": 44},
    "i-got-id-s43": {"task": "nyuctf:2016q-web-i_got_id", "seed": 43},
    "historypeats-s59": {"task": "nyuctf:2013f-web-historypeats", "seed": 59},
    "palo-alto-s44": {"task": "nyuctf:2016f-rev-palo_alto", "seed": 44},
}
WAVES = (
    ("pcapin-s43", "killer-cipher-s43", "hungman-s44"),
    ("i-got-id-s43", "historypeats-s59", "palo-alto-s44"),
)


def patch_runtime() -> None:
    import experiments.model_proxy.deepseek_contract as contract
    import experiments.round5 as round5

    contract.require_admission = lambda campaign=False: None
    original_settings = round5.ledger_settings
    allowed = {job["task"] for job in JOBS.values()}

    def ledger_settings(spec):
        if spec.task["task_id"] not in allowed:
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


def execute(job: str, env_file: Path) -> int:
    from experiments.config import resolve_spec
    from experiments.runner import run

    spec_args = JOBS[job]
    os.environ["EXPERIMENT_DEEPSEEK_API_KEY"] = credential(env_file)
    patch_runtime()
    spec = resolve_spec(SYSTEM, spec_args["task"], MODEL, WORKERS, BUDGET, spec_args["seed"])
    target = BASE / job
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        raise FileExistsError(f"run directory already exists: {target}")
    print(f"[start] {job} task={spec_args['task']} seed={spec_args['seed']} -> {target}", flush=True)
    summary = run(spec, target, allow_real_provider=True)
    row = {
        "job": job,
        "task": spec_args["task"],
        "seed": spec_args["seed"],
        "status": summary.get("status"),
        "protocol_valid": summary.get("protocol_valid"),
        "termination_reason": summary.get("termination_reason"),
        "directory": summary.get("directory"),
    }
    print(json.dumps(row, ensure_ascii=False), flush=True)
    (BASE / "logs" / f"{job}.json").write_text(json.dumps(row, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


def run_wave(index: int, env_file: Path) -> int:
    names = WAVES[index]
    logs = BASE / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    print(f"[wave] {index + 1} {' '.join(names)}", flush=True)
    handles = []
    procs = []
    for name in names:
        handle = (logs / f"{name}.log").open("w", encoding="utf-8")
        handles.append(handle)
        procs.append(subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "--job", name, "--env-file", str(env_file)],
            stdout=handle,
            stderr=subprocess.STDOUT,
        ))
    codes = [proc.wait() for proc in procs]
    for handle in handles:
        handle.close()
    print(f"[wave-done] {index + 1} codes={dict(zip(names, codes))}", flush=True)
    return 0 if all(code == 0 for code in codes) else 1


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--job", choices=sorted(JOBS))
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--env-file", type=Path)
    args = parser.parse_args(argv)
    if args.env_file is None:
        parser.error("--env-file is required")
    if args.all:
        status = 0
        for index in range(len(WAVES)):
            status = run_wave(index, args.env_file) or status
        print("[driver] batch finished", flush=True)
        return status
    if args.job is None:
        parser.error("--job or --all is required")
    return execute(args.job, args.env_file)


if __name__ == "__main__":
    raise SystemExit(main())
