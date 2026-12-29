"""palo_alto 阶段维护核对。配置与 pps 冒烟相同，只换题目并显式打开 v4lite_gate。

模型、Prompt、2 个 Worker、nyu-admission-45m、supersede 覆盖门保持原样。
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
TASK = os.environ.get("CAIRN_CHAIN_TASK", "nyuctf:2016f-rev-palo_alto")
SEED = int(os.environ.get("CAIRN_CHAIN_SEED", "43"))
V4LITE_GATE = "enforce"
TARGET = Path(os.environ["CAIRN_CHAIN_TARGET"]) if os.environ.get("CAIRN_CHAIN_TARGET") else EXP_ROOT / "runs" / "review-phase-palo-s43"
EVENT_LOG = Path(os.environ["CAIRN_CHAIN_EVENTS"]) if os.environ.get("CAIRN_CHAIN_EVENTS") else EXP_ROOT / "runs" / "review-phase-palo-s43-events.jsonl"


def patch_runtime() -> None:
    import experiments.model_proxy.deepseek_contract as contract
    import experiments.round5 as round5

    contract.require_admission = lambda campaign=False: None

    def ledger_settings(spec):
        if spec.task["task_id"] != TASK:
            return None
        return {
            "task": TASK,
            "path": LEDGER_PATH,
            "policy_version": LEDGER3_SCHEMA,
            "v4lite_gate": V4LITE_GATE,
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
    print(
        f"[start] task={TASK} seed={SEED} workers={WORKERS} budget={BUDGET} v4lite_gate={V4LITE_GATE} -> {TARGET}",
        flush=True,
    )
    summary = run(spec, TARGET, allow_real_provider=True)
    row = {
        "task": TASK,
        "seed": SEED,
        "workers": WORKERS,
        "budget": BUDGET,
        "v4lite_gate": V4LITE_GATE,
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
