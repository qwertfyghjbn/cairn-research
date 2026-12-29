"""DeepSeek smoke 的限定准入；不冒充本地 Qwen 或完整费用合同验收。"""

import hashlib
import json
from pathlib import Path
from experiments.config import ROOT, CONFIG_ROOT, canonical_bytes, profile

FILES = ["experiments/config.py", "experiments/model_proxy/deepseek_bridge.py",
         "experiments/model_proxy/deepseek_contract.py", "experiments/model_proxy/file_gateway.py",
         "experiments/model_proxy/server.py", "experiments/model_proxy/offline_policy.py",
         "experiments/budget/ledger.py", "experiments/budget/pricing.py", "experiments/runtime/file_run.py",
         "experiments/runtime/offline_sandbox.py", "experiments/runtime/recovery.py",
         "experiments/runtime/pi_budget.py", "experiments/runtime/owned_backend.py", "experiments/runner.py",
         "experiments/model_proxy/audit.py", "experiments/protocol/io.py",
         "experiments/tasks/file_fixture.py", "experiments/tests/test_deepseek.py", "experiments/tests/test_deepseek_budget.py", "experiments/deepseek_admission.py", "experiments/c56_faults.py"]
CHECKS = {"real_json", "real_sse", "real_tool_roundtrip", "output_limit", "real_usage",
          "controlled_failure_tests", "containers_network_none", "cleanup", "fixed_endpoint", "shared_input_cost_budget", "cache_period_contract"}


def software_identity():
    names = set(FILES)
    for folder in (ROOT / "experiments", ROOT / "cairn/src"):
        names.update(p.relative_to(ROOT).as_posix() for p in folder.rglob("*")
                     if p.is_file() and p.suffix in {".py", ".md"})
    names.update(("cairn/pyproject.toml", "cairn/uv.lock", "scripts/verify_round1_readiness.py"))
    return hashlib.sha256(canonical_bytes({p: hashlib.sha256((ROOT / p).read_bytes()).hexdigest() for p in sorted(names)})).hexdigest()


def contract_identity(campaign=False):
    name = campaign_name(campaign)
    if name:
        return hashlib.sha256(canonical_bytes(campaign_contract(name))).hexdigest()
    values = {k + "/" + v: profile(k, v, CONFIG_ROOT) for k, v in (("systems", "cairn-files-deepseek-v1"),
        ("models", "deepseek-flash-c56"), ("models", "deepseek-flash-c56-fault"), ("networks", "deepseek-ipc-v1"), ("budgets", "c56-deepseek"), ("budgets", "c56-concurrent"), ("budgets", "c56-fault"))}
    return hashlib.sha256(canonical_bytes(values)).hexdigest()


# 正式 campaign 注册表：model/配置/价格表/准入指针的对应关系是运行时识别的唯一来源。
CAMPAIGNS = {
    "round1": {"model": "deepseek-flash-round1", "config": "round1-files-v1",
               "prices": "deepseek-20261004-round1",
               "pointer": "configs/experiments/admissions/deepseek-round1.json"},
    "round2": {"model": "deepseek-flash-round2", "config": "round2-files-v1",
               "prices": "deepseek-stable",
               "pointer": "configs/experiments/admissions/deepseek-round2.json"},
    "round3": {"model": "deepseek-flash-round3", "config": "round3-boundary-v1",
               "prices": "deepseek-stable-round3",
               "pointer": "configs/experiments/admissions/deepseek-round3.json"},
    "round4a0": {"model": "deepseek-flash-round4-a0", "config": "round4-a0-recovery",
                 "prices": "deepseek-stable-round4-a0",
                 "pointer": "configs/experiments/admissions/deepseek-round4-a0.json"},
    "round4a1": {"model": "deepseek-flash-round4-a1", "config": "round4-a1-recovery",
                 "prices": "deepseek-stable-round4-a1",
                 "pointer": "configs/experiments/admissions/deepseek-round4-a1.json"},
    "round4a2": {"model": "deepseek-flash-round4-a2", "config": "round4-a2-recovery",
                 "prices": "deepseek-stable-round4-a2",
                 "pointer": "configs/experiments/admissions/deepseek-round4-a2.json"},
    "round4a3": {"model": "deepseek-flash-round4-a3", "config": "round4-a3-recovery",
                 "prices": "deepseek-stable-round4-a3",
                 "pointer": "configs/experiments/admissions/deepseek-round4-a3.json"},
    "round4pilot": {"model": "deepseek-flash-round4-pilot", "config": "round4-a0-pilot",
                    "prices": "deepseek-stable-round4-pilot",
                    "pointer": "configs/experiments/admissions/deepseek-round4-pilot.json"},
    "round4ba0": {"model": "deepseek-flash-round4b-a0", "config": "round4b-a0-recovery",
                  "prices": "deepseek-stable-round4b-a0",
                  "pointer": "configs/experiments/admissions/deepseek-round4b-a0.json"},
    "round4ba1": {"model": "deepseek-flash-round4b-a1", "config": "round4b-a1-recovery",
                  "prices": "deepseek-stable-round4b-a1",
                  "pointer": "configs/experiments/admissions/deepseek-round4b-a1.json"},
    "round4ba2": {"model": "deepseek-flash-round4b-a2", "config": "round4b-a2-recovery",
                  "prices": "deepseek-stable-round4b-a2",
                  "pointer": "configs/experiments/admissions/deepseek-round4b-a2.json"},
    "round4ba3": {"model": "deepseek-flash-round4b-a3", "config": "round4b-a3-recovery",
                  "prices": "deepseek-stable-round4b-a3",
                  "pointer": "configs/experiments/admissions/deepseek-round4b-a3.json"},
    "fc2f1": {"model": "deepseek-flash-fc2-f1", "config": "fc2-f1-pilot",
              "prices": "deepseek-stable-fc2-f1",
              "pointer": "configs/experiments/admissions/deepseek-fc2-f1.json"},
    "fc2f2": {"model": "deepseek-flash-fc2-f2", "config": "fc2-f2-pilot",
              "prices": "deepseek-stable-fc2-f2",
              "pointer": "configs/experiments/admissions/deepseek-fc2-f2.json"},
    "round5b0": {"model": "deepseek-flash-round5-b0", "config": "round5-b0-hypothesis",
                 "prices": "deepseek-stable-round5-b0",
                 "pointer": "configs/experiments/admissions/deepseek-round5-b0.json"},
    "round5b1": {"model": "deepseek-flash-round5-b1", "config": "round5-b1-hypothesis",
                 "prices": "deepseek-stable-round5-b1",
                 "pointer": "configs/experiments/admissions/deepseek-round5-b1.json"},
    "round5pilot": {"model": "deepseek-flash-round5-pilot", "config": "round5-b1-pilot",
                    "prices": "deepseek-stable-round5-pilot",
                    "pointer": "configs/experiments/admissions/deepseek-round5-pilot.json"},
    # ledger3 pilot：schema v3 + Pi 扩展传播；准入测试模块按受控分支约定命名
    # experiments/tests/test_ledger3pilot.py，与既有 campaign 无共享身份。
    "ledger3pilot": {"model": "deepseek-flash-ledger3-pilot", "config": "ledger3-v3-pilot",
                     "prices": "deepseek-stable-ledger3-pilot",
                     "pointer": "configs/experiments/admissions/deepseek-ledger3-pilot.json"},
    # NYU dev 18 题 × 3 seeds 无台账 admission 基线；observed_evidence 钉 c54-v2 修复后验收。
    "nyuadmission": {"model": "deepseek-flash-nyu-admission", "config": "nyu-admission-v1",
                     "prices": "deepseek-stable-nyu-admission",
                     "pointer": "configs/experiments/admissions/deepseek-nyu-admission.json"},
}


def campaign_name(campaign):
    # 兼容历史布尔调用：True=round1；False/None/未知名走组件验收（c56）合同。
    if campaign is True:
        return "round1"
    return campaign if campaign in CAMPAIGNS else None


def campaign_for_model(model):
    return next((name for name, spec in CAMPAIGNS.items() if spec["model"] == model), None)


def campaign_for_price(alias):
    return next((name for name, spec in CAMPAIGNS.items() if spec["prices"] == alias), None)


def campaign_contract(name):
    campaign = profile("campaigns", CAMPAIGNS[name]["config"], CONFIG_ROOT)
    values = {"campaign": campaign}
    for kind, alias in (("systems", campaign["system"]), ("models", campaign["model"]),
                        ("budgets", campaign["budget"]), ("prices", CAMPAIGNS[name]["prices"]),
                        ("networks", "deepseek-ipc-v1")):
        values[kind + "/" + alias] = profile(kind, alias, CONFIG_ROOT)
    return values


def round1_contract():
    return campaign_contract("round1")


def require_observed(campaign="round1"):
    cfg = profile("campaigns", CAMPAIGNS[campaign_name(campaign) or "round1"]["config"], CONFIG_ROOT)
    path = ROOT / cfg["observed_evidence"]["path"]
    if not path.resolve().is_relative_to((ROOT / "smoke-results").resolve()):
        raise ValueError("观测证据目录越界")
    raw = path.read_bytes()
    value = json.loads(raw)
    if (hashlib.sha256(raw).hexdigest() != cfg["observed_evidence"]["sha256"]
            or value.get("software_sha256") != software_identity()
            or value.get("source_frozen") is not True or value.get("passed") is not True
            or value.get("real_provider_requests") != 0
            or {r["workers"] for r in value["cases"]} != {1, 2}
            or not all(r["passed"] and all(r["checks"].values()) for r in value["cases"])):
        raise ValueError("本软件身份的单/双 Worker 观测对照未通过")
    name = campaign_name(campaign) or "round1"
    if name.startswith(("round4b", "fc2")):
        from experiments.protocol.identity import protocol_identity
        if value.get("protocol_sha256") != protocol_identity():
            raise ValueError("本 protocol 身份的单/双 Worker 观测对照未通过")
    return cfg["observed_evidence"]


def require_admission(campaign=False):
    name = campaign_name(campaign)
    pointer = ROOT / (CAMPAIGNS[name]["pointer"] if name
                      else "configs/experiments/admissions/deepseek-c56.json")
    value = json.loads(pointer.read_bytes())
    path = ROOT / value["path"]
    if not path.resolve().is_relative_to((ROOT / "smoke-results").resolve()):
        raise ValueError("准入证据目录越界")
    raw = path.read_bytes()
    row = json.loads(raw)
    if (hashlib.sha256(raw).hexdigest() != value["sha256"] or row["status"] != "PASSED"
            or row["software_sha256"] != software_identity() or row["endpoint"] != "https://api.deepseek.com/chat/completions"
            or row["contract_sha256"] != contract_identity(name)
            or set(row["checks"]) != CHECKS or not all(v is True for v in row["checks"].values())):
        raise ValueError("DeepSeek 限定 admission 未通过或软件已变化")
    if name and name.startswith(("round4b", "fc2")):
        from experiments.protocol.identity import protocol_identity
        if row.get("protocol_sha256") != protocol_identity():
            raise ValueError("DeepSeek 限定 admission 未通过或 protocol 已变化")
    if name:
        require_observed(name)
        # 已归档的官方页面 bytes 必须与被冻结的合同一致。
        cfg = campaign_contract(name)["campaign"]
        source = ROOT / cfg["official_docs"]["path"]
        if not source.resolve().is_relative_to((ROOT / "smoke-results").resolve()):
            raise ValueError("官方合同证据目录越界")
        raw_index = source.read_bytes()
        if hashlib.sha256(raw_index).hexdigest() != cfg["official_docs"]["sha256"]:
            raise ValueError("官方合同索引变化")
        for item in json.loads(raw_index)["sources"]:
            path = source.parent / item["file"]
            if (not path.resolve().is_relative_to(source.parent.resolve())
                    or len(path.read_bytes()) != item["bytes"]
                    or hashlib.sha256(path.read_bytes()).hexdigest() != item["sha256"]):
                raise ValueError("官方合同原始页面变化")
    return {"path": value["path"], "sha256": value["sha256"], "scope": row["scope"]}
