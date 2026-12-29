"""实验配置解析；dry-run 仅依赖标准库，不启动运行环境。"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import math
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
CONFIG_ROOT = ROOT / "configs" / "experiments"
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
ALIAS = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
FILE_SYSTEMS = {"cairn-files-candidate-v1", "cairn-files-offline-v1", "cairn-files-deepseek-v1"}
DEEPSEEK_POLICY = {"version": "deepseek-ipc-v1", "network_mode": "none", "transport": "unix-http",
                  "socket_path": "/run/cairn-ipc/model.sock", "worker_mount": "ro",
                  "provider": "deepseek", "hosted_tools": False,
                  "endpoint": "https://api.deepseek.com/chat/completions", "egress_owner": "research-process"}
OFFLINE_POLICY = {"version": "offline-ipc-v1", "network_mode": "none", "transport": "unix-http",
                  "socket_path": "/run/cairn-ipc/model.sock", "worker_mount": "ro",
                  "provider": "local-fixture", "hosted_tools": False}
TIMEOUTS = {"bootstrap_seconds", "bootstrap_conclude_seconds", "reason_seconds",
            "explore_seconds", "explore_conclude_seconds"}
BUDGET_KEYS = {"wall_clock_seconds", "llm_calls", "input_tokens", "output_tokens",
               "cost_usd", "price_table_version"}


class ConfigError(ValueError):
    pass


def canonical_bytes(value) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                       allow_nan=False) + "\n").encode("utf-8")


def digest(value) -> str:
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


def positive_int(value, label: str) -> None:
    if type(value) is not int or value < 1:
        raise ConfigError(f"{label} 必须是正整数")


def exact_keys(value, keys: set[str], label: str) -> None:
    if not isinstance(value, dict) or set(value) != keys:
        raise ConfigError(f"{label} 字段必须是 {sorted(keys)}")


def profile(kind: str, alias: str, root: Path) -> dict:
    if not ALIAS.fullmatch(alias):
        raise ConfigError(f"非法配置别名：{alias}")
    path = root / kind / f"{alias}.json"
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError(f"无法读取 {kind} 配置：{alias}") from exc
    if not isinstance(value, dict):
        raise ConfigError(f"{kind} 配置必须为 JSON 对象")
    return value


def resolve_budget(value: str, root: Path = CONFIG_ROOT, *, request_ledger=False, metered=False) -> dict:
    match = re.fullmatch(r"([1-9][0-9]*)(s|m|h)", value)
    if match:
        seconds = int(match[1]) * {"s": 1, "m": 60, "h": 3600}[match[2]]
        result = dict.fromkeys(BUDGET_KEYS)
        result["wall_clock_seconds"] = seconds
    else:
        result = profile("budgets", value, root)
    exact_keys(result, BUDGET_KEYS, "budget")
    positive_int(result["wall_clock_seconds"], "wall_clock_seconds")
    # A+B 没有真实模型请求，不能将 CLI invocation 冒充 LLM call。
    if request_ledger:
        if result["llm_calls"] is not None:
            positive_int(result["llm_calls"], "llm_calls")
        if not metered and any(result[key] is not None for key in BUDGET_KEYS - {"wall_clock_seconds", "llm_calls"}):
            raise ConfigError("C3 硬预算需要模型 metering 合同")
        for key in ("input_tokens", "output_tokens"):
            if result[key] is not None:
                positive_int(result[key], key)
        if result["cost_usd"] is not None and (type(result["cost_usd"]) not in (int, float) or not math.isfinite(result["cost_usd"]) or result["cost_usd"] < 0):
            raise ConfigError("费用预算必须为有限非负数")
        if result["price_table_version"] is not None and not isinstance(result["price_table_version"], str):
            raise ConfigError("价格表版本必须为字符串")
    elif any(result[key] is not None for key in BUDGET_KEYS - {"wall_clock_seconds"}):
        raise ConfigError("A+B 只支持墙钟预算；请求、token 和费用限额待真实模型代理接入")
    return result


@dataclass(frozen=True)
class RunSpec:
    system: dict
    model: dict
    task: dict
    workers: int
    budget: dict
    seed: int

    def to_dict(self) -> dict:
        return asdict(self)

    @property
    def task_hash(self) -> str:
        return digest(self.task)

    def dispatch_config(self, server: str, workspace: Path, *, proxy_url=None, worker_tokens=None,
                        network=None) -> dict:
        if self.system["system_version"] in FILE_SYSTEMS:
            t = self.system["timeouts"]
            workers = []
            for number in range(1, self.workers + 1):
                name = f"pi-{number:03d}"
                workers.append({"name": name, "type": "pi", "task_types": ["bootstrap", "reason", "explore"],
                                "priority": 0, "max_running": 1,
                                "env": {"PI_MODEL": self.model["model_id"],
                                        "PI_BASE_URL": proxy_url or ("http://127.0.0.1:8080/v1" if "network_policy" in self.system else "http://model-proxy:8080/v1"),
                                        "PI_PROVIDER_API": "openai-completions",
                                        "PI_API_KEY": worker_tokens[name] if worker_tokens else "<run-worker-token>",
                                        "EXPERIMENT_MAX_OUTPUT_TOKENS": str(self.model["parameters"]["max_output_tokens"]),
                                        "EXPERIMENT_WORKER_ID": name}})
            return {"server": server,
                    "runtime": {"execution": "container", "interval": self.system["interval"],
                                "max_workers": self.workers, "max_project_workers": self.workers,
                                "max_running_projects": 1, "worker_healthcheck": "disabled",
                                "healthcheck_timeout": 3, "prompt_group": "default"},
                    "tasks": {"bootstrap": {"timeout": t["bootstrap_seconds"], "conclude_timeout": t["bootstrap_conclude_seconds"]},
                              "reason": {"timeout": t["reason_seconds"], "max_intents": 2},
                              "explore": {"timeout": t["explore_seconds"], "conclude_timeout": t["explore_conclude_seconds"]}},
                    "container": {"image": self.system["worker_image"], "network_mode": network or ("none" if "network_policy" in self.system else "<run-internal-network>"),
                                  "completed_action": "stop", "cap_add": []}, "workers": workers}

        def phase(outcome, delay=None, choices=None, **extra):
            duration = self.model["parameters"]["delay_seconds"] if delay is None else delay
            if choices is None:
                choices = ["ok", "fail"] if outcome == "ok" else (
                    ["complete", "fact", "rejected", "invalid_json", "invalid_payload", "command_fail"]
                    if outcome == "complete" else
                    ["fact", "rejected", "invalid_json", "invalid_payload", "command_fail"])
            weights = dict.fromkeys(choices, 0)
            weights[outcome] = 1
            return json.dumps({"delay": [duration, duration], "outcomes": weights, **extra})

        env = {
            "MOCK_HEALTHCHECK": phase("ok", 0),
            "MOCK_BOOTSTRAP": phase("complete"),
            "MOCK_BOOTSTRAP_CONCLUDE": phase("fact"),
            "MOCK_REASON": phase("complete", choices=["complete", "intent", "noop", "rejected",
                                                   "invalid_json", "invalid_payload", "command_fail"], rules=[
                {"open_intents_empty": False, "force": "noop"}]),
            "MOCK_EXPLORE_EXECUTE": phase("fact"),
            "MOCK_EXPLORE_CONCLUDE": phase("fact"),
        }
        workers = [{"name": f"mock-{number:03d}", "type": "mock",
                    "task_types": ["bootstrap", "reason", "explore"], "priority": 0,
                    "max_running": 1,
                    "env": {**env, "EXPERIMENT_WORKER_ID": f"mock-{number:03d}"}}
                   for number in range(1, self.workers + 1)]
        t = self.system["timeouts"]
        return {"server": server,
                "runtime": {"execution": "local", "interval": self.system["interval"],
                            "max_workers": self.workers, "max_project_workers": self.workers,
                            "max_running_projects": 1, "worker_healthcheck": "disabled",
                            "healthcheck_timeout": 3, "prompt_group": "mock"},
                "tasks": {"bootstrap": {"timeout": t["bootstrap_seconds"],
                                         "conclude_timeout": t["bootstrap_conclude_seconds"]},
                          "reason": {"timeout": t["reason_seconds"], "max_intents": 2},
                          "explore": {"timeout": t["explore_seconds"],
                                      "conclude_timeout": t["explore_conclude_seconds"]}},
                "local": {"workspace_root": str(workspace), "completed_action": "keep"},
                "workers": workers}


def resolve_spec(system: str, task: str, model: str, workers: int, budget: str, seed: int,
                 *, config_root: Path = CONFIG_ROOT) -> RunSpec:
    from experiments.tasks.mock import resolve_task

    positive_int(workers, "workers")
    if type(seed) is not int:
        raise ConfigError("seed 必须是整数")
    sys_cfg = profile("systems", system, config_root)
    if sys_cfg.get("system_version") in FILE_SYSTEMS:
        return resolve_file_spec(sys_cfg, task, model, workers, budget, seed, config_root)
    exact_keys(sys_cfg, {"system_version", "baseline_id", "contract_version", "execution",
                         "prompt_group", "worker_type", "interval", "timeouts"}, "system")
    for key in ("system_version", "baseline_id"):
        if not isinstance(sys_cfg[key], str) or not ID.fullmatch(sys_cfg[key]):
            raise ConfigError(f"非法 {key}")
    if sys_cfg["system_version"] != "cairn-mock-v1":
        raise ConfigError("A+B 仅实现 cairn-mock-v1，不能将 mock 标记为正式 V0")
    positive_int(sys_cfg["contract_version"], "contract_version")
    positive_int(sys_cfg["interval"], "interval")
    if sys_cfg["interval"] >= 5:
        raise ConfigError("mock interval 必须小于默认 Server lease timeout")
    if (sys_cfg["execution"], sys_cfg["prompt_group"], sys_cfg["worker_type"]) != ("local", "mock", "mock"):
        raise ConfigError("A+B 仅支持 local / mock prompt / mock worker")
    exact_keys(sys_cfg["timeouts"], TIMEOUTS, "timeouts")
    for key, value in sys_cfg["timeouts"].items():
        positive_int(value, key)
    model_cfg = profile("models", model, config_root)
    exact_keys(model_cfg, {"provider", "model_id", "model_version", "endpoint_type",
                           "provider_supports_seed", "parameters"}, "model")
    if (model_cfg["provider"], model_cfg["model_id"], model_cfg["model_version"],
        model_cfg["endpoint_type"], model_cfg["provider_supports_seed"]) != (
            "mock", "cairn-mock-worker", "0.2.1", "local-process", False):
        raise ConfigError("A+B 仅支持已有 Cairn mock driver；mock 子进程不保证 seed")
    if model_cfg["provider_supports_seed"] is not False:
        raise ConfigError("provider_supports_seed 必须是布尔 false")
    exact_keys(model_cfg["parameters"], {"outcome_policy", "delay_seconds"}, "model.parameters")
    delay = model_cfg["parameters"]["delay_seconds"]
    if type(delay) not in (int, float) or not math.isfinite(delay) or delay < 0:
        raise ConfigError("delay_seconds 必须是有限非负数")
    if model_cfg["parameters"]["outcome_policy"] != "fixed-success":
        raise ConfigError("未知 mock outcome_policy")
    return RunSpec(sys_cfg, model_cfg, resolve_task(task), workers,
                   resolve_budget(budget, config_root), seed)


def resolve_chat_model(alias, root=CONFIG_ROOT):
    from urllib.parse import urlsplit
    cfg = profile("models", alias, root)
    exact_keys(cfg, {"provider", "model_id", "model_version", "endpoint_type", "provider_supports_seed",
                     "parameters", "proxy"} | ({"metering"} if "metering" in cfg else set()), "chat model")
    if cfg["endpoint_type"] != "chat-completions" or cfg["provider_supports_seed"] is not False:
        raise ConfigError("C1 仅支持 chat-completions，暂不承诺 provider seed")
    for key in ("provider", "model_id"):
        pattern = ID if key == "provider" else re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,255}\Z")
        if not isinstance(cfg[key], str) or not pattern.fullmatch(cfg[key]):
            raise ConfigError(f"非法 {key}")
    if cfg["model_version"] is not None and not isinstance(cfg["model_version"], str):
        raise ConfigError("model_version 必须是字符串或 null")
    exact_keys(cfg["parameters"], {"max_output_tokens"}, "chat parameters")
    positive_int(cfg["parameters"]["max_output_tokens"], "max_output_tokens")
    exact_keys(cfg["proxy"], {"upstream_url", "credential_env", "request_timeout_seconds"}, "proxy")
    if not isinstance(cfg["proxy"]["upstream_url"], str) or not isinstance(cfg["proxy"]["credential_env"], str):
        raise ConfigError("上游 URL 与凭据变量名必须为字符串")
    target = urlsplit(cfg["proxy"]["upstream_url"])
    if (target.scheme != "https" or not target.hostname or target.username or target.password
            or target.query or target.fragment or not target.path.endswith("/chat/completions")):
        raise ConfigError("上游必须为固定 HTTPS chat/completions URL，不能包含秘密")
    if not re.fullmatch(r"EXPERIMENT_[A-Z0-9_]+", cfg["proxy"]["credential_env"]):
        raise ConfigError("凭据环境变量必须使用 EXPERIMENT_ 前缀")
    positive_int(cfg["proxy"]["request_timeout_seconds"], "request_timeout_seconds")
    if "metering" in cfg:
        exact_keys(cfg["metering"], {"input_token_upper_bound", "output_limit_enforced", "price_table"}, "metering")
        if cfg["provider"] != "deepseek" or cfg["metering"]["input_token_upper_bound"] is not None:
            positive_int(cfg["metering"]["input_token_upper_bound"], "input_token_upper_bound")
        if cfg["metering"]["output_limit_enforced"] is not True:
            raise ConfigError("硬预算要求 Provider 强制输出上限")
        alias = cfg["metering"]["price_table"]
        if alias is not None:
            from experiments.budget.pricing import price_for
            table = profile("prices", alias, root)
            try:
                price_for(table)
            except ValueError as exc:
                raise ConfigError(str(exc)) from exc
            if table["model_id"] != cfg["model_id"]:
                raise ConfigError("价格表模型不一致")
            cfg["metering"]["resolved_price_table"] = table
    return cfg


def resolve_file_spec(sys_cfg, task, model, workers, budget, seed, root):
    from experiments.tasks.files import resolve_task
    exact_keys(sys_cfg, {"system_version", "baseline_id", "contract_version", "execution", "prompt_group",
                         "worker_type", "worker_image", "interval", "timeouts"} |
               ({"network_policy"} if sys_cfg["system_version"] in {"cairn-files-offline-v1", "cairn-files-deepseek-v1"} else set()), "file system")
    if "network_policy" in sys_cfg:
        expected = DEEPSEEK_POLICY if sys_cfg["system_version"] == "cairn-files-deepseek-v1" else OFFLINE_POLICY
        if sys_cfg["network_policy"] != expected["version"] or profile("networks", sys_cfg["network_policy"], root) != expected:
            raise ConfigError("离线 network policy 必须与冻结合同完全一致")
    if (sys_cfg["execution"], sys_cfg["prompt_group"], sys_cfg["worker_type"]) != ("container", "default", "pi"):
        raise ConfigError("C2 使用 container / default prompt / pi worker")
    if not re.fullmatch(r"[^\s@]+@sha256:[0-9a-f]{64}", sys_cfg["worker_image"]):
        raise ConfigError("Worker image 必须冻结 digest")
    if sys_cfg["baseline_id"] != "cairn-main-8e7e0ea" or type(sys_cfg["contract_version"]) is not int or sys_cfg["contract_version"] != 1:
        raise ConfigError("未知 baseline 合同")
    positive_int(sys_cfg["interval"], "interval")
    if sys_cfg["interval"] >= 5:
        raise ConfigError("interval 必须小于 Server 默认 lease timeout")
    exact_keys(sys_cfg["timeouts"], TIMEOUTS, "timeouts")
    for key, value in sys_cfg["timeouts"].items():
        positive_int(value, key)
    model_cfg = resolve_chat_model(model, root)
    cloud = sys_cfg.get("network_policy") == "deepseek-ipc-v1"
    campaign_alias = None
    if cloud:
        from experiments.model_proxy.deepseek_contract import CAMPAIGNS, campaign_for_model
        campaign_alias = campaign_for_model(model)
    campaign = campaign_alias is not None
    # pps/palo s43 的对照臂：384 是既有归档预算，192 是 2026-10-12 基线的预算。
    # 两者用同一张 deepseek 价格表，所以价格别名按任务放宽，不再绑定单一预算。
    GATE_PAIR_TASKS = {"nyuctf:2014f-msc-pps", "nyuctf:2016f-rev-palo_alto"}
    GATE_PAIR_BUDGETS = {"nyu-budget384", "nyu-admission-45m"}
    GATE_PAIR_PRICES = {"deepseek-stable-nyu-admission", "deepseek-20261003"}
    gate_pair = task in GATE_PAIR_TASKS and budget in GATE_PAIR_BUDGETS and workers == 2 and seed == 43
    if cloud:
        from experiments.model_proxy.deepseek_bridge import ENDPOINT, MODEL
        expected_price = (
            CAMPAIGNS[campaign_alias]["prices"] if campaign
            else (None if gate_pair else "deepseek-20261003")
        )
        price_ok = (
            model_cfg["metering"].get("price_table") in GATE_PAIR_PRICES
            if expected_price is None
            else model_cfg["metering"].get("price_table") == expected_price
        )
        if (model_cfg["provider"] != "deepseek" or model_cfg["model_id"] != MODEL
                or model_cfg["proxy"]["upstream_url"] != ENDPOINT
                or model_cfg["parameters"]["max_output_tokens"] > 2048
                or model_cfg.get("metering", {}).get("input_token_upper_bound") != 1048576
                or not price_ok
                or model_cfg["metering"].get("output_limit_enforced") is not True):
            raise ConfigError("受限 DeepSeek 合同不匹配")
        from experiments.model_proxy.deepseek_contract import require_admission
        try:
            require_admission(campaign=campaign_alias)
        except (OSError, ValueError, KeyError) as exc:
            raise ConfigError("DeepSeek smoke 需要当前软件的限定 admission") from exc
    elif "network_policy" in sys_cfg and (model_cfg["provider"] != "local-fixture" or not task.startswith("fixture:")):
        raise ConfigError("C5-1+C5-2 离线 profile 只允许人工文件与本地假 Provider；真实推理待 C5-3")
    budget_cfg = resolve_budget(budget, root, request_ledger=True, metered="metering" in model_cfg)
    if campaign:
        cfg = profile("campaigns", CAMPAIGNS[campaign_alias]["config"], CONFIG_ROOT)
        if (sys_cfg != profile("systems", cfg["system"], CONFIG_ROOT)
                or model_cfg != resolve_chat_model(cfg["model"], CONFIG_ROOT)
                or budget != cfg["budget"] or budget_cfg != profile("budgets", cfg["budget"], CONFIG_ROOT)
                or workers not in cfg["workers"] or seed not in cfg["seeds"]
                or task not in cfg["tasks"]):
            raise ConfigError("正式 campaign 只允许被冻结的系统/模型/任务/Worker/预算/seed 条件")
    if cloud and not campaign and not gate_pair and (budget_cfg["llm_calls"] is None or budget_cfg["llm_calls"] > 8
                  or budget_cfg["wall_clock_seconds"] > 180 or budget_cfg["output_tokens"] is None
                  or budget_cfg["output_tokens"] > 16384
                  or budget_cfg["input_tokens"] is None or budget_cfg["input_tokens"] < 1048576
                  or budget_cfg["input_tokens"] > 4194304 or budget_cfg["cost_usd"] is None
                  or not 0 < budget_cfg["cost_usd"] <= 1.27):
        raise ConfigError("DeepSeek 验收要求最多 8 次/180 秒/16384 输出/4194304 输入/$1.27，输入与费用硬预算必须启用")
    table = model_cfg.get("metering", {}).get("resolved_price_table")
    if budget_cfg["cost_usd"] is not None and (not table or budget_cfg["price_table_version"] != table["version"]):
        raise ConfigError("费用硬预算需要相同版本的冻结价格表")
    if budget_cfg["price_table_version"] is not None and (not table or budget_cfg["price_table_version"] != table["version"]):
        raise ConfigError("预算价格表版本不匹配")
    if task.startswith("fixture:"):
        from experiments.tasks.file_fixture import resolve_task as resolve_fixture
        resolved_task = resolve_fixture(task)
        if cloud and task not in {"fixture:deepseek-file", "fixture:deepseek-concurrent", "fixture:ledger-contention"}:
            raise ConfigError("真实合成验收只允许固定 DeepSeek 人工文件任务")
        if not cloud and model_cfg["provider"] != "local-fixture":
            raise ConfigError("合成文件任务只允许 local-fixture，不消耗真实 API")
    elif task.startswith("nyuctf:"):
        from experiments.tasks.nyuctf import resolve_task as resolve_nyuctf
        resolved_task = resolve_nyuctf(task)
        if model_cfg["provider"] == "local-fixture":
            raise ConfigError("不能将合成 Provider 用于真实 benchmark")
    else:
        resolved_task = resolve_task(task)
        if model_cfg["provider"] == "local-fixture":
            raise ConfigError("不能将合成 Provider 用于真实 benchmark")
    if campaign:
        # 多任务 campaign 用 task_hashes 逐题钉；单任务历史合同保留 task_hash 字段。
        expected = cfg["task_hashes"][task] if "task_hashes" in cfg else cfg["task_hash"]
        if digest(resolved_task) != expected:
            raise ConfigError("campaign 任务身份或公开输入已变化，不能使用旧准入")
    return RunSpec(sys_cfg, model_cfg, resolved_task, workers, budget_cfg, seed)
