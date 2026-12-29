"""NYU 题上的 Hypothesis Ledger v3 探针。

进程内打开台账，不改 campaign、价格或 experiments 源码。那些文件在
source_identity 的字节指纹里，运行中的 admission 重跑会拿前后指纹对比。
价格仍走 deepseek-flash-nyu-admission，预算 nyu-admission-45m，2 workers。
输出在 runs/nyu-ledger-v3/，不覆盖基线目录。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from experiments.config import ROOT, resolve_spec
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
BASE = ROOT / "runs" / "nyu-ledger-v3"
YAAR = "nyuctf:2016q-for-yaar_haar_fiddle_dee_dee"
PPS = "nyuctf:2014f-msc-pps"
QUEUE = (
    (YAAR, 44, "2016q-for-yaar_haar_fiddle_dee_dee-w2-s44"),
    (YAAR, 43, "2016q-for-yaar_haar_fiddle_dee_dee-w2-s43"),
    (PPS, 43, "2014f-msc-pps-w2-s43"),
)
ALLOWED = {(task, seed) for task, seed, _name in QUEUE}


def patch() -> None:
    import experiments.round5 as round5

    original_settings = round5.ledger_settings
    original_apply = round5.apply_ledger

    def ledger_settings(spec):
        if (spec.task["task_id"], spec.seed) in ALLOWED:
            return {
                "task": spec.task["task_id"],
                "path": LEDGER_PATH,
                "policy_version": LEDGER3_SCHEMA,
            }
        return original_settings(spec)

    def apply_ledger(spec, config):
        # 原函数在台账设置非空时会读 campaign；NYU 价格没有 ledger3 campaign。
        if (spec.task["task_id"], spec.seed) not in ALLOWED:
            return original_apply(spec, config)
        settings = ledger_settings(spec)
        runtime = dict(config["runtime"])
        runtime["hypothesis_ledger"] = settings
        runtime["prompt_group"] = LEDGER_PROMPT_GROUP
        common_env = dict(config.get("common_env") or {})
        common_env[LEDGER3_EXTENSION_ENV] = LEDGER3_EXTENSION_PATH
        return {**config, "runtime": runtime, "common_env": common_env}

    round5.ledger_settings = ledger_settings
    round5.apply_ledger = apply_ledger


def preview() -> int:
    from cairn.dispatcher.config import DispatchConfig
    from experiments.model_proxy.deepseek_contract import campaign_for_price, require_admission

    spec = resolve_spec(SYSTEM, YAAR, MODEL, WORKERS, BUDGET, 44)
    price = spec.model["metering"]["price_table"]
    admission = require_admission(campaign=campaign_for_price(price))
    from experiments.round5 import apply_ledger

    config = apply_ledger(spec, spec.dispatch_config("http://127.0.0.1:9", Path("/tmp/nyu-ledger-preview")))
    DispatchConfig.model_validate(config)
    prompts = ROOT / "cairn/src/cairn/dispatcher/prompts" / LEDGER_PROMPT_GROUP
    report = {
        "mode": "preview",
        "campaign": campaign_for_price(price),
        "admission_path": admission["path"],
        "policy_version": config["runtime"]["hypothesis_ledger"]["policy_version"],
        "prompt_group": config["runtime"]["prompt_group"],
        "extension": config["common_env"].get(LEDGER3_EXTENSION_ENV),
        "prompt_files": sorted(path.name for path in prompts.glob("*.md")),
        "queue": [name for _task, _seed, name in QUEUE],
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    ok = (
        report["policy_version"] == LEDGER3_SCHEMA
        and report["prompt_group"] == LEDGER_PROMPT_GROUP
        and report["extension"] == LEDGER3_EXTENSION_PATH
        and report["prompt_files"]
    )
    return 0 if ok else 2


def propagation(summary: dict) -> tuple[int, int, int]:
    directory = Path(summary["directory"])
    manifest_path = directory / "manifest.json"
    if not manifest_path.is_file():
        return 0, 0, 0
    block = json.loads(manifest_path.read_text(encoding="utf-8")).get("hypothesis_ledger") or {}
    totals = block.get("watch_totals") or {}
    return (
        int(totals.get("model_visible_steers") or 0),
        int(totals.get("ledger_tool_pulls") or 0),
        int(totals.get("ops_accepted") or 0),
    )


def execute() -> int:
    from experiments.runner import run

    BASE.mkdir(parents=True, exist_ok=True)
    logs = BASE / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    seen_propagation = False
    for task, seed, name in QUEUE:
        if task == PPS and not seen_propagation:
            print(f"[gate] {name} 未启动：前两题 model_visible_steers 与 ledger_tool_pulls 都是 0", flush=True)
            break
        target = BASE / name
        if target.exists():
            print(f"[skip] {name} 目录已存在", flush=True)
            continue
        print(f"[start] {name} task={task} seed={seed}", flush=True)
        summary = run(spec_for(task, seed), target, allow_real_provider=True)
        (logs / f"{name}.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        steers, pulls, accepted = propagation(summary)
        seen_propagation = seen_propagation or steers > 0 or pulls > 0
        print(
            f"[done] {name} status={summary.get('status')} protocol_valid={summary.get('protocol_valid')} "
            f"termination={summary.get('termination_reason')} steers={steers} pulls={pulls} ops_accepted={accepted}",
            flush=True,
        )
    print("[driver] nyu ledger v3 probe finished", flush=True)
    return 0


def spec_for(task: str, seed: int):
    return resolve_spec(SYSTEM, task, MODEL, WORKERS, BUDGET, seed)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="NYU yaar/pps 上的 ledger v3 串行探针")
    parser.add_argument("--preview", action="store_true")
    args = parser.parse_args(argv)
    patch()
    return preview() if args.preview else execute()


if __name__ == "__main__":
    raise SystemExit(main())
