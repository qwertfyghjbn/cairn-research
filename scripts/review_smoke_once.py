"""一次 pps 冒烟，用来看 Ledger 变化会不会走到 Intent Review。

配置与此前 NYU ledger 运行相同：cairn-files-deepseek-v1、deepseek-flash-nyu-admission、
nyu-admission-45m、2 workers、round5-ledger。不改 campaign，不重跑准入。
不覆盖已有 run 目录。
"""

from __future__ import annotations

import json
import os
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

SYSTEM = "cairn-files-deepseek-v1"
MODEL = "deepseek-flash-nyu-admission"
BUDGET = "nyu-admission-45m"
WORKERS = 2
TASK = "nyuctf:2014f-msc-pps"
SEED = 43
TARGET = EXP_ROOT / "runs" / "review-smoke-pps-s43-phase"
EVENT_LOG = EXP_ROOT / "runs" / "review-smoke-pps-s43-phase-events.jsonl"


def patch_runtime() -> None:
    import experiments.model_proxy.deepseek_contract as contract
    import experiments.round5 as round5

    contract.require_admission = lambda campaign=False: None

    def ledger_settings(spec):
        if spec.task["task_id"] != TASK:
            return None
        return {"task": TASK, "path": LEDGER_PATH, "policy_version": LEDGER3_SCHEMA}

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
    from experiments.config import resolve_spec
    from experiments.runner import run

    env_file = Path(sys.argv[1]) if len(sys.argv) > 1 else EXP_ROOT.parents[1] / ".env"
    if TARGET.exists():
        raise SystemExit(f"run directory already exists: {TARGET}")
    EVENT_LOG.parent.mkdir(parents=True, exist_ok=True)
    os.environ["CAIRN_REVIEW_LOG"] = str(EVENT_LOG)
    os.environ["EXPERIMENT_DEEPSEEK_API_KEY"] = credential(env_file)
    patch_runtime()
    spec = resolve_spec(SYSTEM, TASK, MODEL, WORKERS, BUDGET, SEED)
    print(f"[start] pps seed={SEED} -> {TARGET}", flush=True)
    summary = run(spec, TARGET, allow_real_provider=True)
    row = {
        "task": TASK,
        "seed": SEED,
        "status": summary.get("status"),
        "protocol_valid": summary.get("protocol_valid"),
        "termination_reason": summary.get("termination_reason"),
        "directory": summary.get("directory"),
        "event_log": str(EVENT_LOG),
    }
    print(json.dumps(row, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
