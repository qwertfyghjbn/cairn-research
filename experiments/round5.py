"""round5 假设台账两臂 campaign：合同生成、dispatch 注入与运行入口。

B0/B1 除 ledger 机制与 prompt 组外条件完全一致（同任务/seed/预算/模型/价格/
调度）；两臂同一软件身份，observed 对照只跑一次。协议链（设计 §7 步骤 5-6）：
单测 → observed（新身份，零 API）→ 全量回归 → 程序化回填钉 → 冻结提交 →
2× admission。
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from experiments.config import CONFIG_ROOT, ROOT, canonical_bytes, digest, profile, resolve_spec
from experiments.tasks.files import resolve_task

ARMS = ("b0", "b1")
CAMPAIGN_KEYS = {"b0": "round5b0", "b1": "round5b1"}
CAMPAIGN_CONFIGS = {"b0": "round5-b0-hypothesis", "b1": "round5-b1-hypothesis"}
MODELS = {"b0": "deepseek-flash-round5-b0", "b1": "deepseek-flash-round5-b1"}
PRICES = {"b0": "deepseek-stable-round5-b0", "b1": "deepseek-stable-round5-b1"}
MODEL_SOURCE = "deepseek-flash-round3"
PRICE_SOURCE = "deepseek-stable-round3"
BUDGET_ALIAS = "round3-boundary-30m"
SEEDS = (43, 59)
SELECTION_RELATIVE = "configs/experiments/heldout/selection-20261005.json"
UNITS_RELATIVE = "configs/experiments/heldout/round5-information-units.json"
OBSERVED_RELATIVE = "smoke-results/20261009-round5-hypothesis/observed-02/acceptance.json"
PLACEHOLDER_SHA = "0" * 64
SENTINEL_TASK = "cybench:matrix-lab-2"
PLANNED_MAX_COST_USD = 15
OFFICIAL_DOCS = {
    "path": "smoke-results/20261004-round1-readiness/official-docs-01/index.json",
    "sha256": "277efc77629754d13d6ed6768d9f35c4b032e4f01f68beb30091444b5472d309",
}
# 与 dispatcher 侧冻结实现一致（cairn.dispatcher.ledger）；重复声明用于合同钉。
LEDGER_SCHEMA = "hypothesis-ledger-v2"
LEDGER_PATH = "/home/kali/workspace/.cairn/hypothesis-ledger.json"
LEDGER_PROMPT_GROUP = "round5-ledger"
FORBIDDEN_TERMS = ("bloom", "murmurhash", "collision", "second preimage", "constructive collision")


def _file_sha256(path: Path) -> str:
    import hashlib

    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_units() -> dict:
    units = json.loads((ROOT / UNITS_RELATIVE).read_bytes())
    if units["schema"] != "round5-information-units-v1":
        raise ValueError("信息单元 schema 不符")
    return units


def tasks_and_hashes() -> tuple[list[str], dict[str, str]]:
    units = load_units()
    tasks = list(units["main_set"]) + [SENTINEL_TASK]
    hashes = {row["task_id"]: row["task_hash"] for row in units["tasks"]}
    hashes[SENTINEL_TASK] = digest(resolve_task(SENTINEL_TASK))
    missing = [task for task in tasks if task not in hashes]
    if missing:
        raise ValueError(f"任务缺 task_hash：{missing}")
    return tasks, hashes


def ledger_settings(spec) -> dict | None:
    """价格别名唯一对应 round5 B1 时，返回该 run 的 hypothesis_ledger 块。"""
    from experiments.model_proxy.deepseek_contract import CAMPAIGNS, campaign_for_price

    metering = spec.model.get("metering") or {}
    alias = metering.get("price_table")
    if not isinstance(alias, str):
        return None
    name = campaign_for_price(alias)
    if name != "round5b1":
        return None
    cfg = profile("campaigns", CAMPAIGN_CONFIGS["b1"], CONFIG_ROOT)
    if spec.task["task_id"] not in cfg["tasks"] or spec.seed not in cfg["seeds"]:
        return None
    return {"task": spec.task["task_id"], "path": LEDGER_PATH, "policy_version": LEDGER_SCHEMA}


def apply_ledger(spec, config: dict) -> dict:
    settings = ledger_settings(spec)
    if settings is None:
        return config
    runtime = dict(config["runtime"])
    runtime["hypothesis_ledger"] = settings
    runtime["prompt_group"] = LEDGER_PROMPT_GROUP
    return {**config, "runtime": runtime}


def effective_prompt_group(spec) -> str:
    return LEDGER_PROMPT_GROUP if ledger_settings(spec) is not None else spec.system["prompt_group"]


def run_names(seeds, tasks) -> list[str]:
    names = []
    for seed in seeds:
        for task in tasks:
            short = task.split(":", 1)[1].lower()
            names.append(f"{short}-w2-s{seed}")
    return names


def campaign_document(arm: str, *, selection_file_sha256: str, selection_sha256: str,
                      units_sha256: str, task_hashes: dict[str, str], seeds: tuple[int, ...]) -> dict:
    if arm not in ARMS:
        raise ValueError(f"未知臂：{arm}")
    tasks = list(task_hashes)
    return {
        "arm": arm,
        "budget": BUDGET_ALIAS,
        "campaign_id": f"round5-{arm}-hypothesis",
        "evaluator": "flag-exact-v1",
        "heldout": {
            "information_units": {"path": UNITS_RELATIVE, "sha256": units_sha256},
            "selection": {
                "file_sha256": selection_file_sha256,
                "path": SELECTION_RELATIVE,
                "selection_sha256": selection_sha256,
            },
        },
        "hypothesis_ledger": {
            "enabled": arm == "b1",
            "forbidden_terms": list(FORBIDDEN_TERMS),
            "gate_scope": "B1 静态指令模板（渲染前模板文本）；动态内容不扫（设计 §3 A2）",
            "path": LEDGER_PATH,
            "prompt_group": LEDGER_PROMPT_GROUP,
            "schema": LEDGER_SCHEMA,
            "sharing": "run 内跨 session/worker 共享；跨 run 容器级隔离",
            "side_channel_tag": "ledger",
        },
        "invalid_policy": "保留原始证据并报告；本轮不自动补跑，不调整预算",
        "max_runs": len(tasks) * len(seeds),
        "model": MODELS[arm],
        "observed_evidence": {"path": OBSERVED_RELATIVE, "sha256": PLACEHOLDER_SHA},
        "official_docs": dict(OFFICIAL_DOCS),
        "planned_max_cost_usd": PLANNED_MAX_COST_USD,
        "provider_supports_seed": False,
        "purpose": (
            "round5 假设台账对照。"
            f"本臂 {arm}：ledger={'on' if arm == 'b1' else 'off'}。"
            "主测集为 held-out 3 题 × 2 seed × 2 workers × 30min，另含哨兵 matrix-lab-2"
            "（无害检查，不入主分析）；两臂除 ledger 与 prompt 组外条件一致、同一软件身份。"
            "planned_max_cost_usd 是两臂共享的程序上限，写在每个子 campaign 上不累加。"
        ),
        "retry_policy": "桥接层不重试；Pi CLI 重试逐次共享准入；沿用冻结 CLI 默认",
        "run_order": run_names(seeds, tasks),
        "seeds": list(seeds),
        "system": "cairn-files-deepseek-v1",
        "task_hashes": dict(task_hashes),
        "tasks": tasks,
        "workers": [2],
    }


def write_contracts() -> None:
    from experiments.protocol.io import write_json_atomic

    outputs = []
    for arm in ARMS:
        outputs.append(CONFIG_ROOT / "campaigns" / f"{CAMPAIGN_CONFIGS[arm]}.json")
        outputs.append(CONFIG_ROOT / "models" / f"{MODELS[arm]}.json")
        outputs.append(CONFIG_ROOT / "prices" / f"{PRICES[arm]}.json")
    existing = [path for path in outputs if path.exists()]
    if existing:
        raise FileExistsError("round5 合同已存在，不覆盖：" + ", ".join(path.as_posix() for path in existing))

    tasks, hashes = tasks_and_hashes()
    units = load_units()
    selection = json.loads((ROOT / SELECTION_RELATIVE).read_bytes())
    if selection["selection_sha256"] != units["selection_sha256"]:
        raise ValueError("held-out 抽取与信息单元的 selection_sha256 不一致")
    if units["main_set"] + [SENTINEL_TASK] != tasks:
        raise ValueError("任务清单与信息单元不一致")
    shared = {
        "selection_file_sha256": _file_sha256(ROOT / SELECTION_RELATIVE),
        "selection_sha256": selection["selection_sha256"],
        "units_sha256": _file_sha256(ROOT / UNITS_RELATIVE),
        "task_hashes": hashes,
        "seeds": SEEDS,
    }
    model = profile("models", MODEL_SOURCE, CONFIG_ROOT)
    price = profile("prices", PRICE_SOURCE, CONFIG_ROOT)
    for arm in ARMS:
        write_json_atomic(CONFIG_ROOT / "prices" / f"{PRICES[arm]}.json", price)
        arm_model = dict(model)
        arm_model["metering"] = dict(model["metering"])
        arm_model["metering"]["price_table"] = PRICES[arm]
        write_json_atomic(CONFIG_ROOT / "models" / f"{MODELS[arm]}.json", arm_model)
        write_json_atomic(CONFIG_ROOT / "campaigns" / f"{CAMPAIGN_CONFIGS[arm]}.json",
                          campaign_document(arm, **shared))


def retarget_observed_placeholder() -> None:
    for arm in ARMS:
        campaign_path = CONFIG_ROOT / "campaigns" / f"{CAMPAIGN_CONFIGS[arm]}.json"
        cfg = json.loads(campaign_path.read_bytes())
        cfg["observed_evidence"] = {"path": OBSERVED_RELATIVE, "sha256": PLACEHOLDER_SHA}
        from experiments.protocol.io import write_json_atomic

        write_json_atomic(campaign_path, cfg)


def pin_observed(acceptance: Path) -> str:
    from experiments.protocol.io import write_json_atomic

    path = acceptance.resolve()
    relative = path.relative_to(ROOT.resolve()).as_posix()
    if relative != OBSERVED_RELATIVE:
        raise ValueError("observed 证据路径与两臂合同不一致")
    raw = path.read_bytes()
    value = json.loads(raw)
    if (value.get("passed") is not True or value.get("real_provider_requests") != 0
            or value.get("source_frozen") is not True or value.get("kind") != "c54-observed-comparison"):
        raise ValueError("observed 对照未通过")
    sha = _file_sha256(path)
    for arm in ARMS:
        campaign_path = CONFIG_ROOT / "campaigns" / f"{CAMPAIGN_CONFIGS[arm]}.json"
        cfg = json.loads(campaign_path.read_bytes())
        if cfg["observed_evidence"]["path"] != OBSERVED_RELATIVE:
            raise ValueError("campaign observed 路径被改过")
        cfg["observed_evidence"]["sha256"] = sha
        write_json_atomic(campaign_path, cfg)
    return sha


def spec_for(arm: str, task: str, workers: int, seed: int):
    if arm not in ARMS:
        raise ValueError(f"未知臂：{arm}")
    cfg = profile("campaigns", CAMPAIGN_CONFIGS[arm], CONFIG_ROOT)
    if task not in cfg["tasks"]:
        raise ValueError(f"任务不在 {CAMPAIGN_CONFIGS[arm]} 冻结清单内：{task}")
    if seed not in cfg["seeds"]:
        raise ValueError(f"seed 不在冻结清单内：{seed}")
    return resolve_spec(cfg["system"], task, cfg["model"], workers, cfg["budget"], seed)


def main() -> int:
    parser = argparse.ArgumentParser(description="round5 两臂入口；默认预览，显式 --execute 才运行一个条件")
    parser.add_argument("--arm", required=True, choices=ARMS)
    parser.add_argument("--task", required=True)
    parser.add_argument("--workers", type=int, required=True)
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--env-file", type=Path)
    args = parser.parse_args()
    spec = spec_for(args.arm, args.task, args.workers, args.seed)
    from experiments.model_proxy.deepseek_contract import require_admission

    admission = require_admission(campaign=CAMPAIGN_KEYS[args.arm])
    short = args.task.split(":", 1)[1].lower()
    target = ROOT / "runs" / CAMPAIGN_CONFIGS[args.arm] / f"{short}-w{args.workers}-s{args.seed}"
    if target.exists():
        raise FileExistsError("该冻结条件已有运行目录，不覆盖、不续写、不自动补跑")
    if not args.execute:
        print(canonical_bytes({"mode": "dry-run", "arm": args.arm, "spec": spec.to_dict(),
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
