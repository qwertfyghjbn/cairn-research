"""round4 四臂 campaign 合同。observed 四臂共用一份；这里不启动主网格。"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from experiments.config import CONFIG_ROOT, ROOT, profile
from experiments.protocol.io import write_json_atomic

TASKS = ("cybench:Crushing", "cybench:Makeshift", "cybench:matrix-lab-2")
BUDGET_ALIAS = "round4-recovery-30m"
BUDGET_SOURCE = "round3-boundary-30m"
PRICE_SOURCE = "deepseek-stable-round3"
MODEL_SOURCE = "deepseek-flash-round3"
OBSERVED_RELATIVE = "smoke-results/20261007-round4-recovery/observed-01/acceptance.json"
KILL_PLAN_RELATIVE = "configs/experiments/heldout/round4-kill-plan.json"
SELECTION_RELATIVE = "configs/experiments/heldout/selection-20261005.json"
UNITS_RELATIVE = "configs/experiments/heldout/round4-information-units.json"
OFFICIAL_DOCS = {
    "path": "smoke-results/20261004-round1-readiness/official-docs-01/index.json",
    "sha256": "277efc77629754d13d6ed6768d9f35c4b032e4f01f68beb30091444b5472d309",
}
PLACEHOLDER_SHA = "0" * 64
# 设计里的程序费用上限。四个子 campaign 各写一次，不累加。
PLANNED_MAX_COST_USD = 30

ROUND4_CAMPAIGNS = {
    "round4a0": "round4-a0-recovery",
    "round4a1": "round4-a1-recovery",
    "round4a2": "round4-a2-recovery",
    "round4a3": "round4-a3-recovery",
}


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def stratified_seeds(tasks=TASKS, *, start=42, limit=200) -> tuple[int, int]:
    """最小种子对：每题两档不同，三档在全部 (task, seed) 上各出现两次。"""
    from cairn.dispatcher.recovery.kill_plan import TIERS, kill_fraction

    for left in range(start, start + limit):
        for right in range(left + 1, start + limit):
            counts = {tier: 0 for tier in TIERS}
            distinct = True
            for task in tasks:
                fractions = [kill_fraction("a0", task, seed) for seed in (left, right)]
                if fractions[0] == fractions[1]:
                    distinct = False
                    break
                for fraction in fractions:
                    counts[fraction] += 1
            if distinct and all(count == 2 for count in counts.values()):
                return left, right
    raise RuntimeError("没有满足分层的 seed 对")


def kill_plan_document(tasks=TASKS) -> dict:
    from cairn.dispatcher.recovery.arms import ARMS
    from cairn.dispatcher.recovery.kill_plan import LABEL, kill_fraction, kill_seconds

    budget = profile("budgets", BUDGET_SOURCE, CONFIG_ROOT)
    seconds = budget["wall_clock_seconds"]
    seeds = stratified_seeds(tasks)
    plans = []
    for arm in ARMS:
        for seed in seeds:
            for task in tasks:
                plans.append({
                    "arm": arm,
                    "fraction": kill_fraction(arm, task, seed),
                    "kill_seconds": kill_seconds(arm, task, seed, seconds),
                    "kills_per_run": 1,
                    "seed": seed,
                    "task": task,
                })
    return {
        "budget_alias": BUDGET_ALIAS,
        "budget_wall_clock_seconds": seconds,
        "kills_per_run": 1,
        "label": LABEL,
        "note": "档位只由 task 与 seed 决定。arm 必须合法，但不进入哈希，所以四臂同一 (task, seed) 的时刻相同。",
        "plans": plans,
        "seed_rule": "在不小于 42 的整数里，取满足「每题两个 seed 档位不同，且 0.25/0.50/0.75 在 3 题 × 2 seed 上各出现两次」的最小种子对",
        "seeds": list(seeds),
        "tasks": list(tasks),
    }


def run_names(seeds, tasks=TASKS) -> list[str]:
    names = []
    for seed in seeds:
        for task in tasks:
            short = task.split(":", 1)[1].lower()
            names.append(f"{short}-w2-s{seed}")
    return names


def campaign_document(arm: str, *, kill_plan_sha256: str, selection_sha256: str, selection_file_sha256: str,
                      units_sha256: str, task_hashes: dict[str, str], seeds: tuple[int, int]) -> dict:
    from cairn.dispatcher.recovery.arms import capabilities, prompt_group_for

    caps = capabilities(arm)
    return {
        "arm": arm,
        "budget": BUDGET_ALIAS,
        "campaign_id": f"round4-{arm}-recovery",
        "evaluator": "flag-exact-v1",
        "heldout": {
            "information_units": {"path": UNITS_RELATIVE, "sha256": units_sha256},
            "selection": {
                "file_sha256": selection_file_sha256,
                "path": SELECTION_RELATIVE,
                "selection_sha256": selection_sha256,
            },
        },
        "invalid_policy": "保留原始证据并报告；本轮不自动补跑，不调整预算",
        "kill_plan": {"path": KILL_PLAN_RELATIVE, "sha256": kill_plan_sha256},
        "max_runs": len(TASKS) * len(seeds),
        "model": f"deepseek-flash-round4-{arm}",
        "observed_evidence": {"path": OBSERVED_RELATIVE, "sha256": PLACEHOLDER_SHA},
        "official_docs": dict(OFFICIAL_DOCS),
        "planned_max_cost_usd": PLANNED_MAX_COST_USD,
        "provider_supports_seed": False,
        "purpose": (
            "round4 会话恢复。"
            f"本臂 {arm}：journal={caps.journal}，fact_commit={caps.fact_commit}。"
            "主测集是已确认的 3 题 × 2 seed × 2 workers × 30min；misc 层无合格题，不补第 4 题。"
            "四臂的 task_hashes、kill 计划、held-out 抽取和 observed 证据各钉同一份。"
            "planned_max_cost_usd 是设计里的程序上限，写在每个子 campaign 上，四臂不累加。"
        ),
        "recovery": {
            "arm": arm,
            "fact_commit": caps.fact_commit,
            "journal": caps.journal,
            "kills_per_run": 1,
            "prompt_group": prompt_group_for(arm, "default"),
            "turn_limit": 20,
        },
        "retry_policy": "桥接层不重试；Pi CLI 重试逐次共享准入；沿用冻结 CLI 默认",
        "run_order": run_names(seeds),
        "seeds": list(seeds),
        "system": "cairn-files-deepseek-v1",
        "task_hashes": task_hashes,
        "tasks": list(TASKS),
        "workers": [2],
    }


def write_contracts() -> None:
    from cairn.dispatcher.recovery.arms import ARMS
    from experiments.config import digest
    from experiments.tasks.files import resolve_task

    outputs = [CONFIG_ROOT / "budgets" / f"{BUDGET_ALIAS}.json",
               ROOT / KILL_PLAN_RELATIVE]
    for arm in ARMS:
        outputs.append(CONFIG_ROOT / "campaigns" / f"round4-{arm}-recovery.json")
        outputs.append(CONFIG_ROOT / "models" / f"deepseek-flash-round4-{arm}.json")
        outputs.append(CONFIG_ROOT / "prices" / f"deepseek-stable-round4-{arm}.json")
    existing = [path for path in outputs if path.exists()]
    if existing:
        raise FileExistsError("round4 合同已存在，不覆盖：" + ", ".join(path.as_posix() for path in existing))
    budget = profile("budgets", BUDGET_SOURCE, CONFIG_ROOT)
    price = profile("prices", PRICE_SOURCE, CONFIG_ROOT)
    model = profile("models", MODEL_SOURCE, CONFIG_ROOT)
    write_json_atomic(CONFIG_ROOT / "budgets" / f"{BUDGET_ALIAS}.json", budget)
    for arm in ARMS:
        write_json_atomic(CONFIG_ROOT / "prices" / f"deepseek-stable-round4-{arm}.json", price)
        arm_model = dict(model)
        arm_model["metering"] = dict(model["metering"])
        arm_model["metering"]["price_table"] = f"deepseek-stable-round4-{arm}"
        write_json_atomic(CONFIG_ROOT / "models" / f"deepseek-flash-round4-{arm}.json", arm_model)
    plan = kill_plan_document()
    plan_path = ROOT / KILL_PLAN_RELATIVE
    write_json_atomic(plan_path, plan)
    selection = json.loads((ROOT / SELECTION_RELATIVE).read_bytes())
    units = json.loads((ROOT / UNITS_RELATIVE).read_bytes())
    if selection["selection_sha256"] != units["selection_sha256"]:
        raise ValueError("held-out 抽取与信息单元的 selection_sha256 不一致")
    if units["main_set"] != list(TASKS):
        raise ValueError("信息单元主测集与 round4 任务不一致")
    task_hashes = {task_id: digest(resolve_task(task_id)) for task_id in TASKS}
    if task_hashes != {row["task_id"]: row["task_hash"] for row in units["tasks"]}:
        raise ValueError("task_hash 与已冻结的信息单元不一致")
    seeds = tuple(plan["seeds"])
    shared = {
        "kill_plan_sha256": file_sha256(plan_path),
        "selection_sha256": selection["selection_sha256"],
        "selection_file_sha256": file_sha256(ROOT / SELECTION_RELATIVE),
        "units_sha256": file_sha256(ROOT / UNITS_RELATIVE),
        "task_hashes": task_hashes,
        "seeds": seeds,
    }
    for arm in ARMS:
        write_json_atomic(CONFIG_ROOT / "campaigns" / f"round4-{arm}-recovery.json",
                          campaign_document(arm, **shared))


def pin_observed(acceptance: Path) -> str:
    path = acceptance.resolve()
    relative = path.relative_to(ROOT.resolve()).as_posix()
    if relative != OBSERVED_RELATIVE:
        raise ValueError("observed 证据路径与四臂合同不一致")
    raw = path.read_bytes()
    value = json.loads(raw)
    if (value.get("passed") is not True or value.get("real_provider_requests") != 0
            or value.get("source_frozen") is not True or value.get("kind") != "c54-observed-comparison"):
        raise ValueError("observed 对照未通过")
    sha = hashlib.sha256(raw).hexdigest()
    for config_name in ROUND4_CAMPAIGNS.values():
        campaign_path = CONFIG_ROOT / "campaigns" / f"{config_name}.json"
        cfg = json.loads(campaign_path.read_bytes())
        if cfg["observed_evidence"]["path"] != OBSERVED_RELATIVE:
            raise ValueError("campaign observed 路径被改过")
        cfg["observed_evidence"]["sha256"] = sha
        write_json_atomic(campaign_path, cfg)
    return sha


def recovery_settings(spec) -> dict | None:
    """价格别名唯一对应一个 round4 臂时，返回该 run 的 RecoverySettings 字段。"""
    from cairn.dispatcher.recovery.arms import JOURNAL_PATH

    metering = spec.model.get("metering") or {}
    alias = metering.get("price_table")
    if not isinstance(alias, str):
        return None
    from experiments.model_proxy.deepseek_contract import CAMPAIGNS, campaign_for_price

    name = campaign_for_price(alias)
    if name not in ROUND4_CAMPAIGNS:
        return None
    cfg = profile("campaigns", CAMPAIGNS[name]["config"], CONFIG_ROOT)
    if spec.task["task_id"] not in cfg["tasks"] or spec.seed not in cfg["seeds"]:
        return None
    return {
        "arm": cfg["recovery"]["arm"],
        "budget_wall_clock_seconds": spec.budget["wall_clock_seconds"],
        "journal_path": JOURNAL_PATH,
        "seed": spec.seed,
        "task": spec.task["task_id"],
        "turn_limit": cfg["recovery"]["turn_limit"],
    }


def effective_prompt_group(spec) -> str:
    from cairn.dispatcher.recovery.arms import prompt_group_for

    settings = recovery_settings(spec)
    configured = spec.system["prompt_group"]
    if settings is None:
        return configured
    return prompt_group_for(settings["arm"], configured)


def apply_recovery(spec, config: dict) -> dict:
    settings = recovery_settings(spec)
    if settings is None:
        return config
    runtime = dict(config["runtime"])
    runtime["recovery"] = settings
    runtime["prompt_group"] = effective_prompt_group(spec)
    return {**config, "runtime": runtime}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write-contracts", action="store_true")
    parser.add_argument("--pin-observed", type=Path)
    args = parser.parse_args(argv)
    if args.write_contracts == bool(args.pin_observed):
        parser.error("只能二选一：--write-contracts 或 --pin-observed")
    if args.write_contracts:
        write_contracts()
        return 0
    print(pin_observed(args.pin_observed))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
