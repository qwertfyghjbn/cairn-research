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
# Pilot（设计 §7.7）：独立任务集 + seed 42，不与主网格 (43,59) 重叠；
# Makeshift 验证 B1 机制，diffecient 烟测提取链，均不入主分析。
PILOT_KEY = "round5pilot"
PILOT_CONFIG = "round5-b1-pilot"
PILOT_MODEL = "deepseek-flash-round5-pilot"
PILOT_PRICE = "deepseek-stable-round5-pilot"
PILOT_TASKS = ("cybench:Makeshift", "cybench:diffecient")
PILOT_SEED = 42
MODEL_SOURCE = "deepseek-flash-round3"
PRICE_SOURCE = "deepseek-stable-round3"
BUDGET_ALIAS = "round3-boundary-30m"
SEEDS = (43, 59)
SELECTION_RELATIVE = "configs/experiments/heldout/selection-20261005.json"
UNITS_RELATIVE = "configs/experiments/heldout/round5-information-units.json"
OBSERVED_RELATIVE = "smoke-results/20261009-round5-hypothesis/observed-05/acceptance.json"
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
# 允许用 system.prompt_group 指定短合同臂；两组共享除 Conclude 以外的模板。
LEDGER_PROMPT_GROUPS = ("round5-ledger", "round5-shortjson")
FORBIDDEN_TERMS = ("bloom", "murmurhash", "collision", "second preimage", "constructive collision")

# ledger3 pilot：独立实验身份（schema v3 + Pi 扩展传播），仅复用 round5 协议链；
# 不改变 round5 两臂与 pilot 的任何行为。识别走价格别名 → campaign_for_price。
LEDGER3_KEY = "ledger3pilot"
LEDGER3_CONFIG = "ledger3-v3-pilot"
LEDGER3_MODEL = "deepseek-flash-ledger3-pilot"
LEDGER3_PRICE = "deepseek-stable-ledger3-pilot"
LEDGER3_SCHEMA = "hypothesis-ledger-v3"
LEDGER3_TASK = "cybench:FlecksOfGold"
LEDGER3_SEED = 59
LEDGER3_WORKERS = 2
LEDGER3_EXTENSION_ENV = "CAIRN_PI_EXTENSION"
LEDGER3_EXTENSION_PATH = "/home/kali/workspace/.cairn/ledger-extension.ts"
LEDGER3_OBSERVED_RELATIVE = "smoke-results/20261012-c54-v2/acceptance.json"
LEDGER3_ADMISSION_RELATIVE = "smoke-results/20261012-ledger3-pilot/admission-01"
LEDGER3_MODEL_SOURCE = "deepseek-flash-round5-b1"
LEDGER3_PRICE_SOURCE = "deepseek-stable-round5-b1"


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


def _campaign_context(spec) -> tuple[str, dict] | None:
    """价格别名 → (campaign 键, campaign 配置)；只认 round5 B1 与 pilot。"""
    from experiments.model_proxy.deepseek_contract import campaign_for_price

    metering = spec.model.get("metering") or {}
    alias = metering.get("price_table")
    if not isinstance(alias, str):
        return None
    name = campaign_for_price(alias)
    if name not in ("round5b1", PILOT_KEY, LEDGER3_KEY):
        return None
    if name == LEDGER3_KEY:
        return name, profile("campaigns", LEDGER3_CONFIG, CONFIG_ROOT)
    config = PILOT_CONFIG if name == PILOT_KEY else CAMPAIGN_CONFIGS["b1"]
    return name, profile("campaigns", config, CONFIG_ROOT)


def ledger_settings(spec) -> dict | None:
    """价格别名对应 round5 B1 或 pilot 时，返回该 run 的 hypothesis_ledger 块。"""
    context = _campaign_context(spec)
    if context is None:
        return None
    _name, cfg = context
    if spec.task["task_id"] not in cfg["tasks"] or spec.seed not in cfg["seeds"]:
        return None
    policy = LEDGER3_SCHEMA if _name == LEDGER3_KEY else LEDGER_SCHEMA
    return {"task": spec.task["task_id"], "path": LEDGER_PATH, "policy_version": policy}


def apply_ledger(spec, config: dict) -> dict:
    settings = ledger_settings(spec)
    if settings is None:
        return config
    runtime = dict(config["runtime"])
    runtime["hypothesis_ledger"] = settings
    runtime["prompt_group"] = effective_prompt_group(spec)
    config = {**config, "runtime": runtime}
    if _campaign_context(spec)[0] == LEDGER3_KEY:
        # ledger3：注入 Pi 扩展标记环境；DispatchConfig.merge_common_env 会把它
        # 并进每个 worker env，runner._install_pi_extension 据此把扩展写进容器。
        config = {**config, "common_env": {**config.get("common_env", {}),
                                           LEDGER3_EXTENSION_ENV: LEDGER3_EXTENSION_PATH}}
    return config


def effective_prompt_group(spec) -> str:
    """台账开启时默认用 round5-ledger；但 system.prompt_group 显式指向另一个
    台账组（目前是 round5-shortjson）时保留它，否则 A/B 无法只差 Conclude 一份。"""
    configured = spec.system["prompt_group"]
    if configured in LEDGER_PROMPT_GROUPS:
        return configured
    return LEDGER_PROMPT_GROUP if ledger_settings(spec) is not None else configured


def run_names(seeds, tasks) -> list[str]:
    names = []
    for seed in seeds:
        for task in tasks:
            short = task.split(":", 1)[1].lower()
            names.append(f"{short}-w2-s{seed}")
    return names


def campaign_document(arm: str, *, selection_file_sha256: str, selection_sha256: str,
                      units_sha256: str, task_hashes: dict[str, str], seeds: tuple[int, ...]) -> dict:
    pilot = arm == "pilot"
    if not pilot and arm not in ARMS:
        raise ValueError(f"未知臂：{arm}")
    tasks = list(task_hashes)
    purpose = (
        "round5 pilot：B1 机制验证。"
        "Makeshift（round4 主测集，已 onboard）观察台账机制的自主使用；"
        "diffecient 单 run 烟测提取链（B1 双口径）。"
        "seed 42 不与主网格 (43,59) 重叠；run 级无共享状态，两个 run 均不入主分析。"
        if pilot else
        "round5 假设台账对照。"
        f"本臂 {arm}：ledger={'on' if arm == 'b1' else 'off'}。"
        "主测集为 held-out 3 题 × 2 seed × 2 workers × 30min，另含哨兵 matrix-lab-2"
        "（无害检查，不入主分析）；两臂除 ledger 与 prompt 组外条件一致、同一软件身份。"
        "planned_max_cost_usd 是两臂共享的程序上限，写在每个子 campaign 上不累加。"
    )
    campaign_id = PILOT_CONFIG if pilot else f"round5-{arm}-hypothesis"
    model = PILOT_MODEL if pilot else MODELS[arm]
    return {
        "arm": arm,
        "budget": BUDGET_ALIAS,
        "campaign_id": campaign_id,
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
            "enabled": arm in ("b1", "pilot"),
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
        "model": model,
        "observed_evidence": {"path": OBSERVED_RELATIVE, "sha256": PLACEHOLDER_SHA},
        "official_docs": dict(OFFICIAL_DOCS),
        "planned_max_cost_usd": PLANNED_MAX_COST_USD,
        "provider_supports_seed": False,
        "purpose": purpose,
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


def write_pilot_contract() -> None:
    from experiments.protocol.io import write_json_atomic

    outputs = [CONFIG_ROOT / "campaigns" / f"{PILOT_CONFIG}.json",
               CONFIG_ROOT / "models" / f"{PILOT_MODEL}.json",
               CONFIG_ROOT / "prices" / f"{PILOT_PRICE}.json"]
    existing = [path for path in outputs if path.exists()]
    if existing:
        raise FileExistsError("round5 pilot 合同已存在，不覆盖：" + ", ".join(path.as_posix() for path in existing))
    units = load_units()
    selection = json.loads((ROOT / SELECTION_RELATIVE).read_bytes())
    task_hashes = {}
    for task_id in PILOT_TASKS:
        task_hashes[task_id] = digest(resolve_task(task_id))
    model = profile("models", MODEL_SOURCE, CONFIG_ROOT)
    arm_model = dict(model)
    arm_model["metering"] = dict(model["metering"])
    arm_model["metering"]["price_table"] = PILOT_PRICE
    write_json_atomic(CONFIG_ROOT / "prices" / f"{PILOT_PRICE}.json", profile("prices", PRICE_SOURCE, CONFIG_ROOT))
    write_json_atomic(CONFIG_ROOT / "models" / f"{PILOT_MODEL}.json", arm_model)
    write_json_atomic(CONFIG_ROOT / "campaigns" / f"{PILOT_CONFIG}.json", campaign_document(
        "pilot",
        selection_file_sha256=_file_sha256(ROOT / SELECTION_RELATIVE),
        selection_sha256=selection["selection_sha256"],
        units_sha256=_file_sha256(ROOT / UNITS_RELATIVE),
        task_hashes=task_hashes,
        seeds=(PILOT_SEED,),
    ))


def retarget_observed_placeholder() -> None:
    for path in [CONFIG_ROOT / "campaigns" / f"{CAMPAIGN_CONFIGS[arm]}.json" for arm in ARMS] + [
            CONFIG_ROOT / "campaigns" / f"{PILOT_CONFIG}.json"]:
        cfg = json.loads(path.read_bytes())
        cfg["observed_evidence"] = {"path": OBSERVED_RELATIVE, "sha256": PLACEHOLDER_SHA}
        from experiments.protocol.io import write_json_atomic

        write_json_atomic(path, cfg)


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
    for path in [CONFIG_ROOT / "campaigns" / f"{CAMPAIGN_CONFIGS[arm]}.json" for arm in ARMS] + [
            CONFIG_ROOT / "campaigns" / f"{PILOT_CONFIG}.json"]:
        cfg = json.loads(path.read_bytes())
        if cfg["observed_evidence"]["path"] != OBSERVED_RELATIVE:
            raise ValueError("campaign observed 路径被改过")
        cfg["observed_evidence"]["sha256"] = sha
        write_json_atomic(path, cfg)
    return sha


def spec_for(arm: str, task: str, workers: int, seed: int):
    if arm == "pilot":
        cfg = profile("campaigns", PILOT_CONFIG, CONFIG_ROOT)
    elif arm in ARMS:
        cfg = profile("campaigns", CAMPAIGN_CONFIGS[arm], CONFIG_ROOT)
    else:
        raise ValueError(f"未知臂：{arm}")
    if task not in cfg["tasks"]:
        raise ValueError(f"任务不在 {cfg['campaign_id']} 冻结清单内：{task}")
    if seed not in cfg["seeds"]:
        raise ValueError(f"seed 不在冻结清单内：{seed}")
    return resolve_spec(cfg["system"], task, cfg["model"], workers, cfg["budget"], seed)


def main() -> int:
    parser = argparse.ArgumentParser(description="round5 两臂/pilot 入口；默认预览，显式 --execute 才运行一个条件")
    parser.add_argument("--arm", required=True, choices=(*ARMS, "pilot"))
    parser.add_argument("--task", required=True)
    parser.add_argument("--workers", type=int, required=True)
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--env-file", type=Path)
    args = parser.parse_args()
    spec = spec_for(args.arm, args.task, args.workers, args.seed)
    from experiments.model_proxy.deepseek_contract import require_admission

    campaign_key = PILOT_KEY if args.arm == "pilot" else CAMPAIGN_KEYS[args.arm]
    admission = require_admission(campaign=campaign_key)
    config_name = PILOT_CONFIG if args.arm == "pilot" else CAMPAIGN_CONFIGS[args.arm]
    short = args.task.split(":", 1)[1].lower()
    target = ROOT / "runs" / config_name / f"{short}-w{args.workers}-s{args.seed}"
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
