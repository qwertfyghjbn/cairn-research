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
OBSERVED_RELATIVE = "smoke-results/20261007-round4-recovery/observed-05/acceptance.json"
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
PILOT_CAMPAIGN = {"round4pilot": "round4-a0-pilot"}
PILOT_TASK = "cybench:Data-Siege"
PILOT_SEED = 42
EXECUTION_ORDER_RELATIVE = "configs/experiments/heldout/round4-execution-order.json"


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# 24-run 网格的种子已经冻结。v2 只重算 K，不改题、不改种子。
FROZEN_SEEDS = (43, 59)


def stratified_seeds(tasks=TASKS, *, start=42, limit=200) -> tuple[int, int]:
    """旧墙钟策略用来找平衡种子对。v2 的主网格固定用 FROZEN_SEEDS。"""
    return FROZEN_SEEDS


def kill_plan_document(tasks=TASKS) -> dict:
    from cairn.dispatcher.recovery.arms import ARMS
    from cairn.dispatcher.recovery.kill_plan import LABEL, TIERS, kill_index

    seeds = FROZEN_SEEDS
    plans = []
    for arm in ARMS:
        for seed in seeds:
            for task in tasks:
                plans.append({
                    "arm": arm,
                    "kills_per_run": 1,
                    "planned_K": kill_index(arm, task, seed),
                    "policy_version": LABEL,
                    "seed": seed,
                    "task": task,
                })
    counts: dict[int, int] = {tier: 0 for tier in TIERS}
    for row in plans:
        if row["arm"] == "a0":
            counts[row["planned_K"]] += 1
    return {
        "kills_per_run": 1,
        "label": LABEL,
        "note": (
            "K 只由 task 与 seed 决定。arm 必须合法，但不进入哈希，所以四臂同一 (task, seed) 的 K 相同。"
            "计数是整次 run 里按 toolCallId 去重的 tool_execution_end，跨 session 累加。"
            f"冻结种子 {list(seeds)} 上 a0 的档位次数是 {counts}。"
        ),
        "plans": plans,
        "policy_version": LABEL,
        "seed_rule": "主网格种子保持已冻结的 (43, 59)。event-index policy 不为了档位平衡重选种子。",
        "seeds": list(seeds),
        "tasks": list(tasks),
        "tiers": list(TIERS),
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


def execution_schedule() -> dict:
    """墙钟顺序。campaign run_order 仍是条件清单，不承担洗牌。"""
    from cairn.dispatcher.recovery.arms import ARMS

    cfg = profile("campaigns", ROUND4_CAMPAIGNS["round4a0"], CONFIG_ROOT)
    if list(cfg["run_order"]) != run_names(cfg["seeds"], cfg["tasks"]):
        raise ValueError("主 campaign 的 run_order 已不是冻结的条件清单")
    runs = []
    block = 0
    for seed in cfg["seeds"]:
        for task in cfg["tasks"]:
            start = block % len(ARMS)
            for offset in range(len(ARMS)):
                arm = ARMS[(start + offset) % len(ARMS)]
                short = task.split(":", 1)[1].lower()
                runs.append({
                    "arm": arm,
                    "block": block,
                    "campaign_id": f"round4-{arm}-recovery",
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
        "note": "每个 (task, seed) 是一块，块内四臂连续执行。第 i 块从 i mod 4 的臂开始。6 个块不能把 4 个起始位置均分。",
        "runs": runs,
        "source_run_order": list(cfg["run_order"]),
        "starting_arm_counts": starts,
    }


def write_execution_schedule() -> None:
    path = ROOT / EXECUTION_ORDER_RELATIVE
    if path.exists():
        raise FileExistsError(path)
    write_json_atomic(path, execution_schedule())


def write_pilot_contract() -> None:
    from cairn.dispatcher.recovery.arms import capabilities, prompt_group_for
    from cairn.dispatcher.recovery.kill_plan import LABEL, PILOT_PLANNED_K
    from experiments.config import digest
    from experiments.tasks.files import resolve_task

    outputs = [
        CONFIG_ROOT / "campaigns" / "round4-a0-pilot.json",
        CONFIG_ROOT / "models" / "deepseek-flash-round4-pilot.json",
        CONFIG_ROOT / "prices" / "deepseek-stable-round4-pilot.json",
    ]
    existing = [path for path in outputs if path.exists()]
    if existing:
        raise FileExistsError("pilot 合同已存在，不覆盖")
    price = profile("prices", PRICE_SOURCE, CONFIG_ROOT)
    model = profile("models", MODEL_SOURCE, CONFIG_ROOT)
    write_json_atomic(CONFIG_ROOT / "prices" / "deepseek-stable-round4-pilot.json", price)
    arm_model = dict(model)
    arm_model["metering"] = dict(model["metering"])
    arm_model["metering"]["price_table"] = "deepseek-stable-round4-pilot"
    write_json_atomic(CONFIG_ROOT / "models" / "deepseek-flash-round4-pilot.json", arm_model)
    main = profile("campaigns", ROUND4_CAMPAIGNS["round4a0"], CONFIG_ROOT)
    budget = profile("budgets", BUDGET_ALIAS, CONFIG_ROOT)
    caps = capabilities("a0")
    document = {
        "arm": "a0",
        "budget": BUDGET_ALIAS,
        "campaign_id": "round4-a0-pilot",
        "evaluator": "flag-exact-v1",
        "invalid_policy": main["invalid_policy"],
        "max_runs": 1,
        "model": "deepseek-flash-round4-pilot",
        "observed_evidence": {"path": OBSERVED_RELATIVE, "sha256": PLACEHOLDER_SHA},
        "official_docs": dict(OFFICIAL_DOCS),
        "pilot_kill": {
            "generator": LABEL,
            "kills_per_run": 1,
            "note": "Pilot 只验证注入机制，固定在第 2 个合法 tool_execution_end。不使用主网格的 16/32/48。",
            "planned_K": PILOT_PLANNED_K,
            "policy_version": LABEL,
            "seed": PILOT_SEED,
            "task": PILOT_TASK,
        },
        "planned_max_cost_usd": budget["cost_usd"],
        "provider_supports_seed": False,
        "purpose": "round4 pilot：Data-Siege × A0 × seed 42，只验证注入、提取和 session 文件可见性，不进主分析，也不进入四个主 campaign 的任务清单。",
        "recovery": {
            "arm": "a0",
            "fact_commit": caps.fact_commit,
            "journal": caps.journal,
            "kills_per_run": 1,
            "prompt_group": prompt_group_for("a0", "default"),
            "turn_limit": 20,
        },
        "retry_policy": main["retry_policy"],
        "run_order": ["data-siege-w2-s42"],
        "seeds": [PILOT_SEED],
        "system": "cairn-files-deepseek-v1",
        "task_hashes": {PILOT_TASK: digest(resolve_task(PILOT_TASK))},
        "tasks": [PILOT_TASK],
        "workers": [2],
    }
    write_json_atomic(CONFIG_ROOT / "campaigns" / "round4-a0-pilot.json", document)


def retarget_observed_placeholder() -> None:
    """把已准入 campaign 的 observed 路径指到新身份的证据，哈希留到跑完再钉。"""
    for config_name in (*ROUND4_CAMPAIGNS.values(), *PILOT_CAMPAIGN.values()):
        campaign_path = CONFIG_ROOT / "campaigns" / f"{config_name}.json"
        cfg = json.loads(campaign_path.read_bytes())
        cfg["observed_evidence"] = {"path": OBSERVED_RELATIVE, "sha256": PLACEHOLDER_SHA}
        write_json_atomic(campaign_path, cfg)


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
    for config_name in (*ROUND4_CAMPAIGNS.values(), *PILOT_CAMPAIGN.values()):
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
    from experiments.fc2 import FC2_CAMPAIGNS, recovery_settings as fc2_recovery_settings
    from experiments.round4b import ROUND4B_CAMPAIGNS, recovery_settings as round4b_recovery_settings

    if name in FC2_CAMPAIGNS:
        return fc2_recovery_settings(spec)
    if name in ROUND4B_CAMPAIGNS:
        return round4b_recovery_settings(spec)
    if name not in ROUND4_CAMPAIGNS and name not in PILOT_CAMPAIGN:
        return None
    cfg = profile("campaigns", CAMPAIGNS[name]["config"], CONFIG_ROOT)
    if spec.task["task_id"] not in cfg["tasks"] or spec.seed not in cfg["seeds"]:
        return None
    from cairn.dispatcher.recovery.kill_plan import LABEL, PILOT_PLANNED_K, kill_index

    planned = PILOT_PLANNED_K if name in PILOT_CAMPAIGN else kill_index(
        cfg["recovery"]["arm"], spec.task["task_id"], spec.seed)
    value = {
        "arm": cfg["recovery"]["arm"],
        "budget_wall_clock_seconds": spec.budget["wall_clock_seconds"],
        "journal_path": JOURNAL_PATH,
        "planned_k": planned,
        "policy_version": LABEL,
        "seed": spec.seed,
        "task": spec.task["task_id"],
        "turn_limit": cfg["recovery"]["turn_limit"],
    }
    return value


class KillPolicyError(ValueError):
    """Campaign 的 kill policy 与 manifest 不一致。"""


def recovery_campaign(spec) -> str | None:
    """价格别名对应 Round4、pilot、Round4b 或 fc2 时返回注册表键。"""
    from experiments.fc2 import FC2_CAMPAIGNS
    from experiments.model_proxy.deepseek_contract import campaign_for_price
    from experiments.round4b import ROUND4B_CAMPAIGNS

    model = getattr(spec, "model", None)
    metering = model.get("metering") if isinstance(model, dict) else None
    alias = metering.get("price_table") if isinstance(metering, dict) else None
    if not isinstance(alias, str):
        return None
    name = campaign_for_price(alias)
    if name in ROUND4_CAMPAIGNS or name in PILOT_CAMPAIGN or name in ROUND4B_CAMPAIGNS or name in FC2_CAMPAIGNS:
        return name
    return None


def campaign_key(name: str) -> str:
    """接受注册表键或 campaign_id。"""
    from experiments.fc2 import FC2_CAMPAIGNS
    from experiments.round4b import ROUND4B_CAMPAIGNS

    tables = (ROUND4_CAMPAIGNS, PILOT_CAMPAIGN, ROUND4B_CAMPAIGNS, FC2_CAMPAIGNS)
    if any(name in table for table in tables):
        return name
    for table in tables:
        for key, config_name in table.items():
            if name == config_name:
                return key
    raise KillPolicyError(f"未知 campaign：{name}")


def expected_kill_policy(name: str, task: str | None = None) -> str:
    """Round4 与 pilot 用 kill-v2，Round4b 用 kill-v1。fc2 按题配对两种策略。"""
    from cairn.dispatcher.recovery.kill_plan import LABEL
    from cairn.dispatcher.recovery.round4b_kill import LABEL as ROUND4B_LABEL
    from experiments.fc2 import FC2_CAMPAIGNS, expected_kill_policy as fc2_expected_kill_policy
    from experiments.round4b import ROUND4B_CAMPAIGNS

    key = campaign_key(name)
    if key in FC2_CAMPAIGNS:
        return fc2_expected_kill_policy(task)
    if key in ROUND4_CAMPAIGNS or key in PILOT_CAMPAIGN:
        return LABEL
    if key in ROUND4B_CAMPAIGNS:
        return ROUND4B_LABEL
    raise KillPolicyError(f"未知 campaign：{name}")


def check_kill_policy(name: str, policy_version, task: str | None = None) -> str:
    """拒绝缺失、类型不对，以及 campaign 与 policy 的错误组合。fc2 必须带 task。"""
    expected = expected_kill_policy(name, task)
    if not isinstance(policy_version, str) or policy_version != expected:
        raise KillPolicyError(f"{campaign_key(name)} 的 kill policy 必须是 {expected}，收到 {policy_version!r}")
    return expected


def kill_manifest(spec, receipt: dict | None = None) -> dict | None:
    """Run manifest 上的 kill 块。没有 recovery 时不写。"""
    settings = recovery_settings(spec)
    if settings is None:
        return None
    block = {
        "actual_K": None,
        "arm": settings["arm"],
        "event_timestamp": None,
        "exactly_once": False,
        "planned_K": settings["planned_k"],
        "policy_version": settings["policy_version"],
        "seed": settings["seed"],
        "task": settings["task"],
        "victim_session": None,
    }
    if not receipt:
        return block
    for key in ("actual_K", "event_timestamp", "exactly_once", "victim_session"):
        if key in receipt:
            block[key] = receipt[key]
    for key in ("arm", "planned_K", "policy_version", "seed", "task"):
        if key in receipt and receipt[key] != block[key]:
            raise ValueError("kill receipt 与本 run 的计划不一致")
    return block


def effective_prompt_group(spec) -> str:
    from cairn.dispatcher.recovery.arms import prompt_group_for

    settings = recovery_settings(spec)
    configured = spec.system["prompt_group"]
    if settings is None:
        return configured
    return prompt_group_for(settings["arm"], configured, settings.get("fact_commit_version", "v1"))


def apply_recovery(spec, config: dict) -> dict:
    settings = recovery_settings(spec)
    if settings is None:
        return config
    runtime = dict(config["runtime"])
    runtime["recovery"] = settings
    runtime["prompt_group"] = effective_prompt_group(spec)
    return {**config, "runtime": runtime}


def execute_pilot(env_file: Path) -> int:
    import os

    from experiments.config import resolve_spec
    from experiments.deepseek_admission import credential
    from experiments.model_proxy.deepseek_contract import require_admission
    from experiments.runner import run

    cfg = profile("campaigns", PILOT_CAMPAIGN["round4pilot"], CONFIG_ROOT)
    spec = resolve_spec(cfg["system"], PILOT_TASK, cfg["model"], cfg["workers"][0], cfg["budget"], PILOT_SEED)
    admission = require_admission("round4pilot")
    target = ROOT / "runs" / cfg["campaign_id"] / cfg["run_order"][0]
    if target.exists():
        raise FileExistsError("pilot 目录已存在，不覆盖、不续写")
    key = credential(env_file)
    if not key:
        raise ValueError("缺少研究侧 API 凭据")
    os.environ["EXPERIMENT_DEEPSEEK_API_KEY"] = key
    value = run(spec, target, allow_real_provider=True)
    print(json.dumps({"admission": admission["sha256"], "result": value}, ensure_ascii=False))
    return 0 if value["protocol_valid"] and value["status"] != "RUNTIME_INVALID" else 2


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write-contracts", action="store_true")
    parser.add_argument("--write-pilot", action="store_true")
    parser.add_argument("--write-execution-order", action="store_true")
    parser.add_argument("--retarget-observed", action="store_true")
    parser.add_argument("--pin-observed", type=Path)
    parser.add_argument("--execute-pilot", action="store_true")
    parser.add_argument("--env-file", type=Path)
    args = parser.parse_args(argv)
    selected = [args.write_contracts, args.write_pilot, args.write_execution_order,
                args.retarget_observed, bool(args.pin_observed), args.execute_pilot]
    if sum(bool(item) for item in selected) != 1:
        parser.error("只能选一个动作")
    if args.write_contracts:
        write_contracts()
        return 0
    if args.write_pilot:
        write_pilot_contract()
        return 0
    if args.write_execution_order:
        write_execution_schedule()
        return 0
    if args.retarget_observed:
        retarget_observed_placeholder()
        return 0
    if args.execute_pilot:
        if args.env_file is None:
            parser.error("--execute-pilot 需要 --env-file")
        return execute_pilot(args.env_file)
    print(pin_observed(args.pin_observed))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
