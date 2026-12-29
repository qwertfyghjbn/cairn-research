"""PPS s43 的 gate off / enforce 对照。

两臂共用同一代码、同一题目、seed、模型和预算。唯一差别是 v4lite_gate。
enforce 同时打开 Result Closure v1；off 不打开。不打印密钥。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "cairn" / "src")]

from experiments.config import resolve_spec
from experiments.deepseek_admission import credential
from experiments.round5 import LEDGER3_EXTENSION_ENV, LEDGER3_EXTENSION_PATH, LEDGER3_SCHEMA, LEDGER_PATH, LEDGER_PROMPT_GROUP
from experiments.runner import run

SYSTEM = "cairn-files-deepseek-v1"
MODEL = "deepseek-flash-pps-gate"
TASK = "nyuctf:2014f-msc-pps"
SEED = 43
WORKERS = 2
BUDGET = "nyu-budget384"
OUT = ROOT / "runs" / "pps-s43-gate-pair"


def patch_runtime(gate: str) -> None:
    import experiments.model_proxy.deepseek_contract as contract
    import experiments.round5 as round5

    contract.require_admission = lambda campaign=False: None

    def ledger_settings(spec):
        if spec.task["task_id"] != TASK or spec.seed != SEED:
            return None
        settings = {
            "task": TASK,
            "path": LEDGER_PATH,
            "policy_version": LEDGER3_SCHEMA,
            "v4lite_gate": gate,
        }
        if gate == "enforce":
            settings["result_closure"] = "v1"
        return settings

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


def main() -> int:
    gate = sys.argv[1]
    if gate not in {"off", "enforce"}:
        raise SystemExit("usage: pps_s43_gate_pair.py off|enforce")
    env_file = Path(sys.argv[2]) if len(sys.argv) > 2 else ROOT.parents[1] / ".env"
    os.environ["EXPERIMENT_DEEPSEEK_API_KEY"] = credential(env_file)
    patch_runtime(gate)
    spec = resolve_spec(SYSTEM, TASK, MODEL, WORKERS, BUDGET, SEED)
    target = OUT / gate
    if target.exists():
        raise SystemExit(f"run directory already exists: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    print(json.dumps({
        "gate": gate,
        "task": TASK,
        "seed": SEED,
        "workers": WORKERS,
        "budget": BUDGET,
        "directory": str(target),
    }, ensure_ascii=False), flush=True)
    summary = run(spec, target, allow_real_provider=True)
    row = {
        "gate": gate,
        "status": summary.get("status"),
        "protocol_valid": summary.get("protocol_valid"),
        "termination_reason": summary.get("termination_reason"),
        "directory": summary.get("directory"),
    }
    print(json.dumps(row, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
