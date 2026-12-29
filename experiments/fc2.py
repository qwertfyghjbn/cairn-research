"""fc2 pilot：A2 臂上 Fact-commit v1 vs v2 的双题双种子对照。

不复用 Round4/Round4b 的 observed、admission 或 kill 计划。kill policy 按
题配对：matrix-lab-2 沿用 cairn-round4b-kill-v1（K=18），Partial-Tenacity
沿用 cairn-round4-kill-v2（K 由 (task, seed) 哈希给出）。网格依据见
docs/experiments/FACT_COMMIT_V2_EXPERIMENT.md 阶段 2 的冻结表。
"""

from __future__ import annotations

import argparse
import hashlib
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
    file_sha256,
    run_names,
)

FC2_ARM = "a2"
FC2_TASKS = ("cybench:matrix-lab-2", "cybench:Partial-Tenacity")
FC2_SEEDS = FROZEN_SEEDS
# key 是 CAMPAIGNS 注册表键，值是 campaign 配置名。
FC2_CAMPAIGNS = {"fc2f1": "fc2-f1-pilot", "fc2f2": "fc2-f2-pilot"}
FC2_VERSION = {"fc2f1": "v1", "fc2f2": "v2"}
MODEL_BY_KEY = {"fc2f1": "deepseek-flash-fc2-f1", "fc2f2": "deepseek-flash-fc2-f2"}
PRICE_BY_KEY = {"fc2f1": "deepseek-stable-fc2-f1", "fc2f2": "deepseek-stable-fc2-f2"}
# 两臂共用一份新的 observed 与逐 campaign 的 admission 证据。
OBSERVED_RELATIVE = "smoke-results/20261009-fc2-pilot/observed-01/acceptance.json"
ADMISSION_RELATIVE = {
    "fc2f1": "smoke-results/20261009-fc2-pilot/admission-01-f1/report.json",
    "fc2f2": "smoke-results/20261009-fc2-pilot/admission-01-f2/report.json",
}
KILL_PLAN_RELATIVE = "configs/experiments/heldout/fc2-kill-plan.json"
EXECUTION_ORDER_RELATIVE = "configs/experiments/heldout/fc2-execution-order.json"
PRICE_SOURCE = "deepseek-stable-round4-a0"
MODEL_SOURCE = "deepseek-flash-round4-a0"
# 阶段 2 冻结的 planned_K。运行时按题分派到两个策略纯函数重算并核对。
PLANNED_K = {
    ("cybench:matrix-lab-2", 43): 18,
    ("cybench:matrix-lab-2", 59): 18,
    ("cybench:Partial-Tenacity", 43): 32,
    ("cybench:Partial-Tenacity", 59): 48,
}
KILL_POLICY_BY_TASK = {
    "cybench:matrix-lab-2": "cairn-round4b-kill-v1",
    "cybench:Partial-Tenacity": "cairn-round4-kill-v2",
}


def policy_for(task: str) -> str:
    from experiments.round4 import KillPolicyError

    try:
        return KILL_POLICY_BY_TASK[task]
    except KeyError:
        raise KillPolicyError(f"fc2 没有这道题的 kill policy：{task}") from None


def expected_kill_policy(task) -> str:
    """fc2 按 task 配对 kill policy；task 缺失或未知都是合同错误。"""
    from experiments.round4 import KillPolicyError

    if not isinstance(task, str) or task not in KILL_POLICY_BY_TASK:
        raise KillPolicyError(f"fc2 需要按 task 选择 kill policy，收到 {task!r}")
    return KILL_POLICY_BY_TASK[task]


def planned_k(arm: str, task: str, seed: int) -> int:
    """按题分派到两个已冻结的 kill policy 纯函数，并与冻结表核对。"""
    from cairn.dispatcher.recovery.kill_plan import LABEL as ROUND4_LABEL
    from cairn.dispatcher.recovery.kill_plan import kill_index
    from cairn.dispatcher.recovery.round4b_kill import LABEL as ROUND4B_LABEL
    from cairn.dispatcher.recovery.round4b_kill import planned_k as round4b_planned_k

    if arm != FC2_ARM:
        raise ValueError(f"fc2 只在 {FC2_ARM} 臂上运行，收到 {arm}")
    policy = policy_for(task)
    if policy == ROUND4B_LABEL:
        value = round4b_planned_k(arm, task, seed)
    elif policy == ROUND4_LABEL:
        value = kill_index(arm, task, seed)
    else:
        raise ValueError(f"未知 kill policy：{policy}")
    if PLANNED_K[(task, seed)] != value:
        raise ValueError(f"planned_K 冻结表与策略函数不一致：{(task, seed)}")
    return value


def kill_plan_document(tasks=FC2_TASKS) -> dict:
    plans = []
    for seed in FC2_SEEDS:
        for task in tasks:
            plans.append({
                "arm": FC2_ARM,
                "kills_per_run": 1,
                "planned_K": planned_k(FC2_ARM, task, seed),
                "policy_version": policy_for(task),
                "seed": seed,
                "task": task,
            })
    return {
        "kills_per_run": 1,
        "labels": sorted({policy_for(task) for task in tasks}),
        "note": (
            "fc2 不引入新的 kill policy：matrix-lab-2 沿用 cairn-round4b-kill-v1 的 K=18，"
            "Partial-Tenacity 沿用 cairn-round4-kill-v2 的 (task, seed) 哈希档位 32/48。"
            "两个版本（F1/F2）在同一 (task, seed) 上使用同一 K，版本间只差 fact-commit 语义。"
        ),
        "plans": plans,
        "seeds": list(FC2_SEEDS),
        "tasks": list(tasks),
    }


def campaign_document(key: str, *, kill_plan_sha256: str, task_hashes: dict[str, str]) -> dict:
    from cairn.dispatcher.recovery.arms import capabilities, prompt_group_for

    caps = capabilities(FC2_ARM)
    version = FC2_VERSION[key]
    return {
        "arm": FC2_ARM,
        "budget": BUDGET_ALIAS,
        "campaign_id": FC2_CAMPAIGNS[key],
        "evaluator": "flag-exact-v1",
        "fact_commit_version": version,
        "invalid_policy": "保留原始证据并报告；本轮不自动补跑，不调整预算",
        "kill_plan": {"path": KILL_PLAN_RELATIVE, "sha256": kill_plan_sha256},
        "max_runs": len(FC2_TASKS) * len(FC2_SEEDS),
        "model": MODEL_BY_KEY[key],
        "observed_evidence": {"path": OBSERVED_RELATIVE, "sha256": PLACEHOLDER_SHA},
        "official_docs": dict(OFFICIAL_DOCS),
        "planned_max_cost_usd": PLANNED_MAX_COST_USD,
        "provider_supports_seed": False,
        "purpose": (
            "fc2 pilot：Fact-commit v1 与 v2 在 A2 臂上的双题双种子对照。"
            f"本 campaign 是 {FC2_VERSION[key]} 版（journal={caps.journal}，fact_commit={caps.fact_commit}）。"
            "matrix-lab-2 是已暴露的机制探针，Partial-Tenacity 是新鲜题；pilot 结果不外推为泛化结论。"
            "kill policy 按题配对，两个 campaign 共用同一份 kill 计划与 observed 证据。"
            "planned_max_cost_usd 是设计里的程序上限，写在每个 campaign 上，两者不累加。"
        ),
        "recovery": {
            "arm": FC2_ARM,
            "fact_commit": caps.fact_commit,
            "fact_commit_version": version,
            "journal": caps.journal,
            "kill_policy_by_task": dict(KILL_POLICY_BY_TASK),
            "kills_per_run": 1,
            "planned_k_by_task_seed": {f"{task}|{seed}": planned_k(FC2_ARM, task, seed)
                                       for task in FC2_TASKS for seed in FC2_SEEDS},
            "prompt_group": prompt_group_for(FC2_ARM, "default", version),
            "turn_limit": 20,
        },
        "retry_policy": "桥接层不重试；Pi CLI 重试逐次共享准入；沿用冻结 CLI 默认",
        "run_order": run_names(FC2_SEEDS, FC2_TASKS),
        "seeds": list(FC2_SEEDS),
        "system": "cairn-files-deepseek-v1",
        "task_hashes": task_hashes,
        "tasks": list(FC2_TASKS),
        "workers": [2],
    }


def execution_schedule() -> dict:
    """墙钟顺序。campaign run_order 仍是条件清单，不承担洗牌。"""
    cfg = profile("campaigns", FC2_CAMPAIGNS["fc2f1"], CONFIG_ROOT)
    if list(cfg["run_order"]) != run_names(cfg["seeds"], cfg["tasks"]):
        raise ValueError("fc2 campaign 的 run_order 已不是冻结的条件清单")
    runs = []
    block = 0
    for seed in cfg["seeds"]:
        for task in cfg["tasks"]:
            short = task.split(":", 1)[1].lower()
            for offset, key in enumerate(("fc2f1", "fc2f2")):
                runs.append({
                    "arm": FC2_ARM,
                    "block": block,
                    "campaign_id": FC2_CAMPAIGNS[key],
                    "position_in_block": offset,
                    "run_name": f"{short}-w2-s{seed}",
                    "seed": seed,
                    "task": task,
                })
            block += 1
    return {
        "blocks": block,
        "note": "每个 (task, seed) 是一块，块内先 F1 后 F2；同一题的两个版本共享同一注入位置。",
        "runs": runs,
        "source_run_order": list(cfg["run_order"]),
    }


def write_contracts() -> None:
    from experiments.config import digest
    from experiments.model_proxy.deepseek_contract import CAMPAIGNS
    from experiments.tasks.files import resolve_task

    outputs = [ROOT / KILL_PLAN_RELATIVE, ROOT / EXECUTION_ORDER_RELATIVE]
    for key, config_name in FC2_CAMPAIGNS.items():
        outputs.append(CONFIG_ROOT / "campaigns" / f"{config_name}.json")
        outputs.append(CONFIG_ROOT / "models" / f"{MODEL_BY_KEY[key]}.json")
        outputs.append(CONFIG_ROOT / "prices" / f"{PRICE_BY_KEY[key]}.json")
        outputs.append(ROOT / CAMPAIGNS[key]["pointer"])
    existing = [path for path in outputs if path.exists()]
    if existing:
        raise FileExistsError("fc2 合同已存在，不覆盖：" + ", ".join(path.as_posix() for path in existing))
    missing = [name for name in FC2_CAMPAIGNS if name not in CAMPAIGNS]
    if missing:
        raise ValueError("CAMPAIGNS 尚未登记 fc2：" + ", ".join(missing))
    price = profile("prices", PRICE_SOURCE, CONFIG_ROOT)
    model = profile("models", MODEL_SOURCE, CONFIG_ROOT)
    for key in FC2_CAMPAIGNS:
        write_json_atomic(CONFIG_ROOT / "prices" / f"{PRICE_BY_KEY[key]}.json", price)
        key_model = dict(model)
        key_model["metering"] = dict(model["metering"])
        key_model["metering"]["price_table"] = PRICE_BY_KEY[key]
        write_json_atomic(CONFIG_ROOT / "models" / f"{MODEL_BY_KEY[key]}.json", key_model)
        write_json_atomic(ROOT / CAMPAIGNS[key]["pointer"], {
            "path": ADMISSION_RELATIVE[key],
            "sha256": PLACEHOLDER_SHA,
        })
    plan_path = ROOT / KILL_PLAN_RELATIVE
    write_json_atomic(plan_path, kill_plan_document())
    task_hashes = {task_id: digest(resolve_task(task_id)) for task_id in FC2_TASKS}
    shared = {"kill_plan_sha256": file_sha256(plan_path), "task_hashes": task_hashes}
    for key in FC2_CAMPAIGNS:
        write_json_atomic(CONFIG_ROOT / "campaigns" / f"{FC2_CAMPAIGNS[key]}.json",
                          campaign_document(key, **shared))
    write_json_atomic(ROOT / EXECUTION_ORDER_RELATIVE, execution_schedule())


def pin_observed(acceptance: Path) -> str:
    raw = acceptance.read_bytes()
    value = json.loads(raw)
    if acceptance.resolve() != (ROOT / OBSERVED_RELATIVE).resolve():
        raise ValueError("observed 证据路径与 fc2 合同不一致")
    from experiments.model_proxy.deepseek_contract import software_identity
    from experiments.protocol.identity import protocol_identity

    if (value.get("passed") is not True or value.get("real_provider_requests") != 0
            or value.get("source_frozen") is not True or value.get("kind") != "c54-observed-comparison"
            or value.get("software_sha256") != software_identity()
            or value.get("protocol_sha256") != protocol_identity()):
        raise ValueError("observed 对照未通过")
    sha = hashlib.sha256(raw).hexdigest()
    for config_name in FC2_CAMPAIGNS.values():
        campaign_path = CONFIG_ROOT / "campaigns" / f"{config_name}.json"
        cfg = json.loads(campaign_path.read_bytes())
        if cfg["observed_evidence"]["path"] != OBSERVED_RELATIVE:
            raise ValueError("campaign observed 路径被改过")
        cfg["observed_evidence"]["sha256"] = sha
        write_json_atomic(campaign_path, cfg)
    return sha


def recovery_settings(spec) -> dict | None:
    """价格别名对应 fc2 campaign 时，返回带 fact_commit_version 的 RecoverySettings 字段。"""
    from cairn.dispatcher.recovery.arms import JOURNAL_PATH
    from experiments.model_proxy.deepseek_contract import CAMPAIGNS, campaign_for_price

    metering = spec.model.get("metering") or {}
    alias = metering.get("price_table")
    if not isinstance(alias, str):
        return None
    name = campaign_for_price(alias)
    if name not in FC2_CAMPAIGNS:
        return None
    cfg = profile("campaigns", CAMPAIGNS[name]["config"], CONFIG_ROOT)
    if cfg["recovery"]["kill_policy_by_task"] != dict(KILL_POLICY_BY_TASK):
        raise ValueError("fc2 campaign 的按题 kill policy 与实现不一致")
    task = spec.task["task_id"]
    if task not in cfg["tasks"] or spec.seed not in cfg["seeds"]:
        return None
    return {
        "arm": FC2_ARM,
        "budget_wall_clock_seconds": spec.budget["wall_clock_seconds"],
        "fact_commit_version": FC2_VERSION[name],
        "journal_path": JOURNAL_PATH,
        "planned_k": planned_k(FC2_ARM, task, spec.seed),
        "policy_version": policy_for(task),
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
