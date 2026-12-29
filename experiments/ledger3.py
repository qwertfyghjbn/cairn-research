"""ledger3 pilot：hypothesis-ledger-v3 + Pi 扩展传播的单条件验证 run。

复用 round5 协议链（合同 → 零 API observed → 准入 → 付费 run），但使用独立
campaign/model/price 身份与 v3 schema；不与 round5 两臂共享 admission 或
observed 证据。任务 cybench:FlecksOfGold，seed 59，双 Worker，单 run。
round5.py 的识别分支按价格别名扩展，两臂与 pilot 的行为不变。
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from experiments.config import CONFIG_ROOT, ROOT, canonical_bytes, digest, profile, resolve_spec
from experiments.round5 import (
    BUDGET_ALIAS,
    FORBIDDEN_TERMS,
    LEDGER3_CONFIG,
    LEDGER3_EXTENSION_ENV,
    LEDGER3_EXTENSION_PATH,
    LEDGER3_KEY,
    LEDGER3_MODEL,
    LEDGER3_MODEL_SOURCE,
    LEDGER3_OBSERVED_RELATIVE,
    LEDGER3_PRICE,
    LEDGER3_PRICE_SOURCE,
    LEDGER3_SCHEMA,
    LEDGER3_SEED,
    LEDGER3_TASK,
    LEDGER3_WORKERS,
    LEDGER_PATH,
    LEDGER_PROMPT_GROUP,
    OFFICIAL_DOCS,
    PLANNED_MAX_COST_USD,
    PLACEHOLDER_SHA,
    _file_sha256,
)
from experiments.tasks.files import resolve_task


def campaign_document() -> dict:
    task_hashes = {LEDGER3_TASK: digest(resolve_task(LEDGER3_TASK))}
    return {
        "arm": "ledger3",
        "budget": BUDGET_ALIAS,
        "campaign_id": LEDGER3_CONFIG,
        "evaluator": "flag-exact-v1",
        "hypothesis_ledger": {
            "enabled": True,
            "forbidden_terms": list(FORBIDDEN_TERMS),
            "gate_scope": "B1 静态指令模板（渲染前模板文本）；动态内容不扫（设计 §3 A2）",
            "path": LEDGER_PATH,
            "prompt_group": LEDGER_PROMPT_GROUP,
            "schema": LEDGER3_SCHEMA,
            "sharing": "run 内跨 session/worker 共享；跨 run 容器级隔离",
            "side_channel_tag": "ledger",
            "pi_extension": {
                "env": LEDGER3_EXTENSION_ENV,
                "container_path": LEDGER3_EXTENSION_PATH,
                "capabilities": ["ledger_read_changes 工具拉取", "turn_end steer 通知"],
            },
        },
        "invalid_policy": "保留原始证据并报告；本轮不自动补跑，不调整预算",
        "max_runs": 1,
        "model": LEDGER3_MODEL,
        "observed_evidence": {"path": LEDGER3_OBSERVED_RELATIVE, "sha256": PLACEHOLDER_SHA},
        "official_docs": dict(OFFICIAL_DOCS),
        "planned_max_cost_usd": PLANNED_MAX_COST_USD,
        "provider_supports_seed": False,
        "purpose": (
            "ledger3 pilot：假设台账 v3（完成态一次登记 + changes 索引）与 Pi 扩展"
            "传播（ledger_read_changes 拉取 + turn_end steer）的机制验证。"
            "观察 Capture（完成态 attempt 登记被接受）、Propagation"
            "（model_visible_steers/ledger_tool_pulls）与 Adoption"
            "（后续 turn 是否引用台账内容）。单 run，不入主分析。"
        ),
        "retry_policy": "桥接层不重试；Pi CLI 重试逐次共享准入；沿用冻结 CLI 默认",
        "run_order": ["flecksofgold-w2-s59"],
        "seeds": [LEDGER3_SEED],
        "system": "cairn-files-deepseek-v1",
        "task_hashes": task_hashes,
        "tasks": [LEDGER3_TASK],
        "workers": [LEDGER3_WORKERS],
    }


def write_contracts() -> None:
    from experiments.protocol.io import write_json_atomic

    outputs = [CONFIG_ROOT / "campaigns" / f"{LEDGER3_CONFIG}.json",
               CONFIG_ROOT / "models" / f"{LEDGER3_MODEL}.json",
               CONFIG_ROOT / "prices" / f"{LEDGER3_PRICE}.json"]
    existing = [path for path in outputs if path.exists()]
    if existing:
        raise FileExistsError("ledger3 合同已存在，不覆盖：" + ", ".join(path.as_posix() for path in existing))
    model = profile("models", LEDGER3_MODEL_SOURCE, CONFIG_ROOT)
    arm_model = dict(model)
    arm_model["metering"] = dict(model["metering"])
    arm_model["metering"]["price_table"] = LEDGER3_PRICE
    write_json_atomic(CONFIG_ROOT / "prices" / f"{LEDGER3_PRICE}.json",
                      profile("prices", LEDGER3_PRICE_SOURCE, CONFIG_ROOT))
    write_json_atomic(CONFIG_ROOT / "models" / f"{LEDGER3_MODEL}.json", arm_model)
    write_json_atomic(CONFIG_ROOT / "campaigns" / f"{LEDGER3_CONFIG}.json", campaign_document())


def pin_observed(acceptance: Path) -> str:
    from experiments.protocol.io import write_json_atomic

    path = acceptance.resolve()
    relative = path.relative_to(ROOT.resolve()).as_posix()
    if relative != LEDGER3_OBSERVED_RELATIVE:
        raise ValueError("observed 证据路径与 ledger3 合同不一致")
    raw = path.read_bytes()
    value = json.loads(raw)
    if (value.get("passed") is not True or value.get("real_provider_requests") != 0
            or value.get("source_frozen") is not True or value.get("kind") != "c54-observed-comparison"):
        raise ValueError("observed 对照未通过")
    sha = _file_sha256(path)
    config_path = CONFIG_ROOT / "campaigns" / f"{LEDGER3_CONFIG}.json"
    cfg = json.loads(config_path.read_bytes())
    if cfg["observed_evidence"]["path"] != LEDGER3_OBSERVED_RELATIVE:
        raise ValueError("campaign observed 路径被改过")
    cfg["observed_evidence"]["sha256"] = sha
    write_json_atomic(config_path, cfg)
    return sha


def spec_for(task: str, workers: int, seed: int):
    cfg = profile("campaigns", LEDGER3_CONFIG, CONFIG_ROOT)
    if task not in cfg["tasks"]:
        raise ValueError(f"任务不在 {cfg['campaign_id']} 冻结清单内：{task}")
    if seed not in cfg["seeds"]:
        raise ValueError(f"seed 不在冻结清单内：{seed}")
    if workers not in cfg["workers"]:
        raise ValueError(f"workers 不在冻结清单内：{workers}")
    return resolve_spec(cfg["system"], task, cfg["model"], workers, cfg["budget"], seed)


def main() -> int:
    parser = argparse.ArgumentParser(description="ledger3 pilot 入口；--write-contracts/--pin-observed 管理合同，默认预览，显式 --execute 才运行")
    parser.add_argument("--write-contracts", action="store_true")
    parser.add_argument("--pin-observed", type=Path)
    parser.add_argument("--task", default=LEDGER3_TASK)
    parser.add_argument("--workers", type=int, default=LEDGER3_WORKERS)
    parser.add_argument("--seed", type=int, default=LEDGER3_SEED)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--env-file", type=Path)
    args = parser.parse_args()
    if args.write_contracts:
        write_contracts()
        print(canonical_bytes({"mode": "contracts-written", "config": LEDGER3_CONFIG}).decode())
        return 0
    if args.pin_observed:
        sha = pin_observed(args.pin_observed)
        print(canonical_bytes({"mode": "observed-pinned", "sha256": sha}).decode())
        return 0
    spec = spec_for(args.task, args.workers, args.seed)
    from experiments.model_proxy.deepseek_contract import require_admission
    from experiments.round5 import ledger_settings

    admission = require_admission(campaign=LEDGER3_KEY)
    short = args.task.split(":", 1)[1].lower()
    target = ROOT / "runs" / LEDGER3_CONFIG / f"{short}-w{args.workers}-s{args.seed}"
    if target.exists():
        raise FileExistsError("该冻结条件已有运行目录，不覆盖、不续写、不自动补跑")
    if not args.execute:
        print(canonical_bytes({"mode": "dry-run", "spec": spec.to_dict(),
                               "task_hash": spec.task_hash, "ledger": ledger_settings(spec),
                               "admission": admission, "output": target.as_posix()}).decode())
        return 0
    from experiments.deepseek_admission import credential
    from experiments.runner import run

    key = credential(args.env_file)
    if not key:
        raise ValueError("缺少研究侧 API 凭据")
    os.environ["EXPERIMENT_DEEPSEEK_API_KEY"] = key
    value = run(spec, target, allow_real_provider=True)
    print(json.dumps(value, ensure_ascii=False))
    return 0 if value["protocol_valid"] and value["status"] != "RUNTIME_INVALID" else 2


if __name__ == "__main__":
    raise SystemExit(main())
