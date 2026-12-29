"""Palo Alto s43 前瞻 A/B：只差 closure_obligations。

A 创建并分类 Closure。B 不创建、不分类、不跑 Closure Planner。
两臂都是 gate=enforce、round5-shortjson、同一题目、seed、模型、worker 和预算。
不覆盖已有 enforce 档案，不打印密钥。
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
OUT = ROOT / "runs" / "palo-s43-closure-pair3"


def patch_runtime(closure_obligations: bool) -> None:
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
            "closure_obligations": closure_obligations,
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


def arm_spec(closure_obligations: bool):
    patch_runtime(closure_obligations)
    spec = resolve_spec(SYSTEM, TASK, MODEL, WORKERS, BUDGET, SEED)
    return replace(spec, system={**spec.system, "prompt_group": PROMPT_GROUP})


def preflight(spec) -> dict:
    config = load_dispatch(spec, "http://127.0.0.1:1", Path("/tmp/palo-closure-ab-preflight"))
    settings = config["runtime"]["hypothesis_ledger"]
    row = {
        "task": spec.task["task_id"],
        "seed": spec.seed,
        "workers": spec.workers,
        "model": spec.model["model_id"],
        "provider_supports_seed": spec.model.get("provider_supports_seed"),
        "budget": BUDGET,
        "llm_calls": spec.budget["llm_calls"],
        "wall_clock_seconds": spec.budget["wall_clock_seconds"],
        "cost_usd": spec.budget["cost_usd"],
        "prompt_group": config["runtime"]["prompt_group"],
        "v4lite_gate": settings["v4lite_gate"],
        "closure_obligations": settings["closure_obligations"],
        "result_closure": settings.get("result_closure", False),
        "ledger": settings["policy_version"],
    }
    if row["prompt_group"] != PROMPT_GROUP or row["v4lite_gate"] != "enforce":
        raise SystemExit(f"preflight mismatch: {row}")
    if row["llm_calls"] != 384:
        raise SystemExit(f"budget mismatch: {row}")
    return row


def run_arm(name: str) -> int:
    if name not in {"a", "b"}:
        raise SystemExit("usage: palo_s43_closure_ab.py a|b [a|b ...]")
    enabled = name == "a"
    spec = arm_spec(enabled)
    target = OUT / name
    row = preflight(spec)
    row["arm"] = name
    row["directory"] = str(target)
    if target.exists():
        raise SystemExit(f"run directory already exists: {target}")
    print(json.dumps(row, ensure_ascii=False), flush=True)
    OUT.mkdir(parents=True, exist_ok=True)
    summary = run(spec, target, allow_real_provider=True)
    done = {
        "arm": name,
        "closure_obligations": enabled,
        "status": summary.get("status"),
        "protocol_valid": summary.get("protocol_valid"),
        "termination_reason": summary.get("termination_reason"),
        "directory": summary.get("directory"),
    }
    print(json.dumps(done, ensure_ascii=False), flush=True)
    if summary.get("status") == "RUNTIME_INVALID" or summary.get("termination_reason") == "runtime_failure":
        return 1
    return 0


def main() -> int:
    arms = sys.argv[1:]
    if not arms or any(arm not in {"a", "b"} for arm in arms):
        raise SystemExit("usage: palo_s43_closure_ab.py a|b [a|b ...]")
    env_file = ROOT.parents[1] / ".env"
    os.environ["EXPERIMENT_DEEPSEEK_API_KEY"] = credential(env_file)
    code = 0
    for arm in arms:
        try:
            code = run_arm(arm) or code
            if code:
                break
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 1
            print(json.dumps({"arm": arm, "error": str(exc)}, ensure_ascii=False), flush=True)
        except Exception as exc:
            code = 1
            print(json.dumps({"arm": arm, "error": type(exc).__name__, "message": str(exc)}, ensure_ascii=False), flush=True)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
