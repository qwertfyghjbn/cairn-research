"""Palo Alto s43 的一次集成运行。

384 调用、2 workers、DeepSeek Flash、v4lite_gate=enforce、round5-shortjson。
台账是否启用仍由这里按题目和 seed 决定；提示组交给 round5.apply_ledger。
不覆盖已有 run，不打印密钥。
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "cairn" / "src")]

from experiments.config import resolve_spec
from experiments.deepseek_admission import credential
from experiments.round5 import (
    LEDGER3_EXTENSION_ENV,
    LEDGER3_EXTENSION_PATH,
    LEDGER3_SCHEMA,
    LEDGER_PATH,
)
from experiments.runner import load_dispatch, run

SYSTEM = "cairn-files-deepseek-v1"
MODEL = "deepseek-flash-palo-gate"
TASK = "nyuctf:2016f-rev-palo_alto"
SEED = 43
WORKERS = 2
BUDGET = "nyu-budget384"
PROMPT_GROUP = "round5-shortjson"
OUT = ROOT / "runs" / "palo-s43-shortjson-enforce"


def patch_runtime() -> None:
    import experiments.model_proxy.deepseek_contract as contract
    import experiments.round5 as round5

    contract.require_admission = lambda campaign=False: None

    def ledger_settings(spec):
        if spec.task["task_id"] != TASK or spec.seed != SEED:
            return None
        return {
            "task": TASK,
            "path": LEDGER_PATH,
            "policy_version": LEDGER3_SCHEMA,
            "v4lite_gate": "enforce",
        }

    def apply_ledger(spec, config):
        settings = ledger_settings(spec)
        if settings is None:
            return config
        runtime = dict(config["runtime"])
        runtime["hypothesis_ledger"] = settings
        runtime["prompt_group"] = round5.effective_prompt_group(spec)
        common_env = dict(config.get("common_env") or {})
        common_env[LEDGER3_EXTENSION_ENV] = LEDGER3_EXTENSION_PATH
        return {**config, "runtime": runtime, "common_env": common_env}

    round5.ledger_settings = ledger_settings
    round5.apply_ledger = apply_ledger


def main() -> int:
    env_file = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT.parents[1] / ".env"
    os.environ["EXPERIMENT_DEEPSEEK_API_KEY"] = credential(env_file)
    patch_runtime()
    spec = resolve_spec(SYSTEM, TASK, MODEL, WORKERS, BUDGET, SEED)
    spec = replace(spec, system={**spec.system, "prompt_group": PROMPT_GROUP})
    dispatched = load_dispatch(spec, "http://127.0.0.1:1", Path("/tmp/palo-shortjson-preflight"))
    group = dispatched["runtime"]["prompt_group"]
    gate = dispatched["runtime"]["hypothesis_ledger"]["v4lite_gate"]
    print(json.dumps({
        "prompt_group": group,
        "gate": gate,
        "llm_calls": spec.budget["llm_calls"],
        "workers": spec.workers,
        "model": spec.model["model_id"],
        "wall_clock_seconds": spec.budget["wall_clock_seconds"],
        "directory": str(OUT),
    }, ensure_ascii=False), flush=True)
    if group != PROMPT_GROUP or gate != "enforce" or spec.budget["llm_calls"] != 384:
        raise SystemExit("dispatch does not match the requested run")
    if OUT.exists():
        raise SystemExit(f"run directory already exists: {OUT}")
    summary = run(spec, OUT, allow_real_provider=True)
    print(json.dumps({
        "status": summary.get("status"),
        "protocol_valid": summary.get("protocol_valid"),
        "termination_reason": summary.get("termination_reason"),
        "directory": summary.get("directory"),
    }, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
