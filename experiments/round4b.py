"""round4b 四臂 campaign。不改 Round4 的 observed、admission 或 kill-v2。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from experiments.config import CONFIG_ROOT, ROOT, profile
from experiments.protocol.io import write_json_atomic
from experiments.round4 import (
    BUDGET_ALIAS,
    FROZEN_SEEDS,
    OFFICIAL_DOCS,
    PLACEHOLDER_SHA,
    PLANNED_MAX_COST_USD,
    SELECTION_RELATIVE,
    TASKS,
    UNITS_RELATIVE,
    file_sha256,
    run_names,
)

OBSERVED_RELATIVE = "smoke-results/20261007-round4b-recovery/observed-02/acceptance.json"
KILL_PLAN_RELATIVE = "configs/experiments/heldout/round4b-kill-plan.json"
EXECUTION_ORDER_RELATIVE = "configs/experiments/heldout/round4b-execution-order.json"
PRICE_SOURCE = "deepseek-stable-round4-a0"
MODEL_SOURCE = "deepseek-flash-round4-a0"

ROUND4B_CAMPAIGNS = {
    "round4ba0": "round4b-a0-recovery",
    "round4ba1": "round4b-a1-recovery",
    "round4ba2": "round4b-a2-recovery",
    "round4ba3": "round4b-a3-recovery",
}


def kill_plan_document(tasks=TASKS) -> dict:
    from cairn.dispatcher.recovery.arms import ARMS
    from cairn.dispatcher.recovery.round4b_kill import LABEL, planned_k

    plans = []
    for arm in ARMS:
        for seed in FROZEN_SEEDS:
            for task in tasks:
                plans.append({
                    "arm": arm,
                    "kills_per_run": 1,
                    "planned_K": planned_k(arm, task, seed),
                    "policy_version": LABEL,
                    "seed": seed,
                    "task": task,
                })
    return {
        "kills_per_run": 1,
        "label": LABEL,
        "note": (
            "K_t = max(2, floor(0.5 * L_t))。L_t 沿用规划里已经冻结的最短正常结束长度。"
            "同一题的两个种子、四臂使用同一个 K。Makeshift 的 2 来自 L_t=4。"
        ),
        "plans": plans,
        "policy_version": LABEL,
        "seeds": list(FROZEN_SEEDS),
        "tasks": list(tasks),
    }


def planned_k_by_task(tasks=TASKS) -> dict[str, int]:
    from cairn.dispatcher.recovery.round4b_kill import planned_k

    return {task: planned_k("a0", task, FROZEN_SEEDS[0]) for task in tasks}


def campaign_document(arm: str, *, kill_plan_sha256: str, selection_sha256: str, selection_file_sha256: str,
                      units_sha256: str, task_hashes: dict[str, str]) -> dict:
    from cairn.dispatcher.recovery.arms import capabilities, prompt_group_for
    from cairn.dispatcher.recovery.round4b_kill import LABEL

    caps = capabilities(arm)
    return {
        "arm": arm,
        "budget": BUDGET_ALIAS,
        "campaign_id": f"round4b-{arm}-recovery",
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
        "max_runs": len(TASKS) * len(FROZEN_SEEDS),
        "model": f"deepseek-flash-round4b-{arm}",
        "observed_evidence": {"path": OBSERVED_RELATIVE, "sha256": PLACEHOLDER_SHA},
        "official_docs": dict(OFFICIAL_DOCS),
        "planned_max_cost_usd": PLANNED_MAX_COST_USD,
        "provider_supports_seed": False,
        "purpose": (
            "round4b 会话恢复。不沿用 Round4 的 observed、admission 或 cairn-round4-kill-v2。"
            f"本臂 {arm}：journal={caps.journal}，fact_commit={caps.fact_commit}。"
            "主测集是 3 题 × 2 seed × 2 workers × 30min。"
            "四臂共用 task_hashes、kill 计划、held-out 和一份新的 observed。"
            "policy_version 是 cairn-round4b-kill-v1。Crushing K=4，Makeshift K=2，matrix-lab-2 K=18。"
        ),
        "recovery": {
            "arm": arm,
            "fact_commit": caps.fact_commit,
            "journal": caps.journal,
            "kills_per_run": 1,
            "planned_k_by_task": planned_k_by_task(),
            "policy_version": LABEL,
            "prompt_group": prompt_group_for(arm, "default"),
            "turn_limit": 20,
        },
        "retry_policy": "桥接层不重试；Pi CLI 重试逐次共享准入；沿用冻结 CLI 默认",
        "run_order": run_names(FROZEN_SEEDS),
        "seeds": list(FROZEN_SEEDS),
        "system": "cairn-files-deepseek-v1",
        "task_hashes": task_hashes,
        "tasks": list(TASKS),
        "workers": [2],
    }


def execution_schedule() -> dict:
    from cairn.dispatcher.recovery.arms import ARMS

    cfg = profile("campaigns", ROUND4B_CAMPAIGNS["round4ba0"], CONFIG_ROOT)
    runs = []
    block = 0
    for seed in cfg["seeds"]:
        for task in cfg["tasks"]:
            for offset in range(len(ARMS)):
                arm = ARMS[(block + offset) % len(ARMS)]
                short = task.split(":", 1)[1].lower()
                runs.append({
                    "arm": arm,
                    "block": block,
                    "campaign_id": f"round4b-{arm}-recovery",
                    "position_in_block": offset,
                    "run_name": f"{short}-w2-s{seed}",
                    "seed": seed,
                    "task": task,
                })
            block += 1
    starts = {arm: 0 for arm in ARMS}
    for row in runs:
        if row["position_in_block"] == 0:
            starts[row["arm"]] += 1
    return {
        "blocks": block,
        "note": "每个 (task, seed) 是一块，块内四臂连续执行。第 i 块从 i mod 4 的臂开始。",
        "runs": runs,
        "source_run_order": list(cfg["run_order"]),
        "starting_arm_counts": starts,
    }


def write_contracts() -> None:
    from cairn.dispatcher.recovery.arms import ARMS
    from experiments.config import digest
    from experiments.model_proxy.deepseek_contract import CAMPAIGNS
    from experiments.tasks.files import resolve_task

    outputs = [ROOT / KILL_PLAN_RELATIVE, ROOT / EXECUTION_ORDER_RELATIVE]
    for arm in ARMS:
        outputs.append(CONFIG_ROOT / "campaigns" / f"round4b-{arm}-recovery.json")
        outputs.append(CONFIG_ROOT / "models" / f"deepseek-flash-round4b-{arm}.json")
        outputs.append(CONFIG_ROOT / "prices" / f"deepseek-stable-round4b-{arm}.json")
        outputs.append(CONFIG_ROOT / "admissions" / f"deepseek-round4b-{arm}.json")
    existing = [path for path in outputs if path.exists()]
    if existing:
        raise FileExistsError("round4b 合同已存在，不覆盖：" + ", ".join(path.as_posix() for path in existing))
    missing = [name for name in ROUND4B_CAMPAIGNS if name not in CAMPAIGNS]
    if missing:
        raise ValueError("CAMPAIGNS 尚未登记 round4b：" + ", ".join(missing))
    price = profile("prices", PRICE_SOURCE, CONFIG_ROOT)
    model = profile("models", MODEL_SOURCE, CONFIG_ROOT)
    for arm in ARMS:
        write_json_atomic(CONFIG_ROOT / "prices" / f"deepseek-stable-round4b-{arm}.json", price)
        arm_model = dict(model)
        arm_model["metering"] = dict(model["metering"])
        arm_model["metering"]["price_table"] = f"deepseek-stable-round4b-{arm}"
        write_json_atomic(CONFIG_ROOT / "models" / f"deepseek-flash-round4b-{arm}.json", arm_model)
        write_json_atomic(CONFIG_ROOT / "admissions" / f"deepseek-round4b-{arm}.json", {
            "path": f"smoke-results/20261007-round4b-recovery/admission-01-{arm}/report.json",
            "sha256": PLACEHOLDER_SHA,
        })
    plan_path = ROOT / KILL_PLAN_RELATIVE
    write_json_atomic(plan_path, kill_plan_document())
    selection = json.loads((ROOT / SELECTION_RELATIVE).read_bytes())
    units = json.loads((ROOT / UNITS_RELATIVE).read_bytes())
    if selection["selection_sha256"] != units["selection_sha256"]:
        raise ValueError("held-out 抽取与信息单元的 selection_sha256 不一致")
    if units["main_set"] != list(TASKS):
        raise ValueError("信息单元主测集与 round4b 任务不一致")
    task_hashes = {task_id: digest(resolve_task(task_id)) for task_id in TASKS}
    shared = {
        "kill_plan_sha256": file_sha256(plan_path),
        "selection_sha256": selection["selection_sha256"],
        "selection_file_sha256": file_sha256(ROOT / SELECTION_RELATIVE),
        "units_sha256": file_sha256(ROOT / UNITS_RELATIVE),
        "task_hashes": task_hashes,
    }
    for arm in ARMS:
        write_json_atomic(CONFIG_ROOT / "campaigns" / f"round4b-{arm}-recovery.json",
                          campaign_document(arm, **shared))
    write_json_atomic(ROOT / EXECUTION_ORDER_RELATIVE, execution_schedule())


def pin_observed(acceptance: Path) -> str:
    import hashlib

    raw = acceptance.read_bytes()
    value = json.loads(raw)
    if acceptance.resolve() != (ROOT / OBSERVED_RELATIVE).resolve():
        raise ValueError("observed 证据路径与 round4b 合同不一致")
    from experiments.model_proxy.deepseek_contract import software_identity
    from experiments.protocol.identity import protocol_identity

    if (value.get("passed") is not True or value.get("real_provider_requests") != 0
            or value.get("source_frozen") is not True or value.get("kind") != "c54-observed-comparison"
            or value.get("software_sha256") != software_identity()
            or value.get("protocol_sha256") != protocol_identity()):
        raise ValueError("observed 对照未通过")
    sha = hashlib.sha256(raw).hexdigest()
    for config_name in ROUND4B_CAMPAIGNS.values():
        campaign_path = CONFIG_ROOT / "campaigns" / f"{config_name}.json"
        cfg = json.loads(campaign_path.read_bytes())
        if cfg["observed_evidence"]["path"] != OBSERVED_RELATIVE:
            raise ValueError("campaign observed 路径被改过")
        cfg["observed_evidence"]["sha256"] = sha
        write_json_atomic(campaign_path, cfg)
    return sha


def recovery_settings(spec) -> dict | None:
    """价格别名对应 round4b 臂时，返回 cairn-round4b-kill-v1 的 RecoverySettings 字段。"""
    from cairn.dispatcher.recovery.arms import JOURNAL_PATH
    from cairn.dispatcher.recovery.round4b_kill import LABEL, planned_k
    from experiments.model_proxy.deepseek_contract import CAMPAIGNS, campaign_for_price

    metering = spec.model.get("metering") or {}
    alias = metering.get("price_table")
    if not isinstance(alias, str):
        return None
    name = campaign_for_price(alias)
    if name not in ROUND4B_CAMPAIGNS:
        return None
    cfg = profile("campaigns", CAMPAIGNS[name]["config"], CONFIG_ROOT)
    if cfg["recovery"]["policy_version"] != LABEL:
        raise ValueError("round4b campaign 的 policy_version 不是 cairn-round4b-kill-v1")
    task = spec.task["task_id"]
    if task not in cfg["tasks"] or spec.seed not in cfg["seeds"]:
        return None
    arm = cfg["recovery"]["arm"]
    planned = planned_k(arm, task, spec.seed)
    if cfg["recovery"]["planned_k_by_task"][task] != planned:
        raise ValueError("campaign 里的 K 与 cairn-round4b-kill-v1 不一致")
    return {
        "arm": arm,
        "budget_wall_clock_seconds": spec.budget["wall_clock_seconds"],
        "journal_path": JOURNAL_PATH,
        "planned_k": planned,
        "policy_version": LABEL,
        "seed": spec.seed,
        "task": task,
        "turn_limit": cfg["recovery"]["turn_limit"],
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write-contracts", action="store_true")
    parser.add_argument("--pin-observed", type=Path)
    args = parser.parse_args(argv)
    if args.write_contracts == bool(args.pin_observed):
        parser.error("只能选一个动作")
    if args.write_contracts:
        write_contracts()
        return 0
    print(pin_observed(args.pin_observed))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
