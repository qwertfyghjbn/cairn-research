"""一次正式运行：nyuctf:2016q-web-i_got_id，v4lite_gate=enforce。

复用 nyu ledger v3 批跑的系统、模型、预算和准入跳过。不改那份批跑脚本。
输出目录由运行器创建，已存在则拒绝覆盖。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "cairn" / "src"))

from experiments.config import resolve_spec
from experiments.deepseek_admission import credential
from experiments.runner import run
from scripts.nyu_ledger_v3_batch import (
    BUDGET,
    LEDGER3_EXTENSION_ENV,
    LEDGER3_EXTENSION_PATH,
    LEDGER3_SCHEMA,
    LEDGER_PATH,
    LEDGER_PROMPT_GROUP,
    MODEL,
    SYSTEM,
    WORKERS,
)

TASK = "nyuctf:2016q-web-i_got_id"
SEED = 43


def patch_runtime() -> None:
    import experiments.model_proxy.deepseek_contract as contract
    import experiments.round5 as round5

    contract.require_admission = lambda campaign=None: None

    def ledger_settings(spec):
        if spec.task["task_id"] != TASK:
            raise SystemExit(f"unexpected task {spec.task['task_id']}")
        return {
            "task": spec.task["task_id"],
            "path": LEDGER_PATH,
            "policy_version": LEDGER3_SCHEMA,
            "v4lite_gate": "enforce",
            "result_closure": "v1",
        }

    def apply_ledger(spec, config):
        settings = ledger_settings(spec)
        runtime = dict(config["runtime"])
        runtime["hypothesis_ledger"] = settings
        runtime["prompt_group"] = LEDGER_PROMPT_GROUP
        common_env = dict(config.get("common_env") or {})
        common_env[LEDGER3_EXTENSION_ENV] = LEDGER3_EXTENSION_PATH
        return {**config, "runtime": runtime, "common_env": common_env}

    round5.ledger_settings = ledger_settings
    round5.apply_ledger = apply_ledger


def main() -> int:
    env_file = ROOT.parents[1] / ".env"
    os.environ["EXPERIMENT_DEEPSEEK_API_KEY"] = credential(env_file)
    patch_runtime()
    spec = resolve_spec(SYSTEM, TASK, MODEL, WORKERS, BUDGET, SEED)
    target = ROOT / "runs" / "v4lite-igotid-1"
    print(f"[start] task={TASK} seed={SEED} gate=enforce -> {target}", flush=True)
    summary = run(spec, target, allow_real_provider=True, archive_mode="deferred")
    print(json.dumps({
        "status": summary.get("status"),
        "protocol_valid": summary.get("protocol_valid"),
        "termination_reason": summary.get("termination_reason"),
        "directory": summary.get("directory"),
    }, ensure_ascii=False), flush=True)
    return 0 if summary.get("protocol_valid") else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"[fail] {type(exc).__name__}: {exc}", flush=True)
        raise
