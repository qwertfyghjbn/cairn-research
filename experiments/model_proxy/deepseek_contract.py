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
    if campaign:
        return hashlib.sha256(canonical_bytes(round1_contract())).hexdigest()
    values = {k + "/" + v: profile(k, v, CONFIG_ROOT) for k, v in (("systems", "cairn-files-deepseek-v1"),
        ("models", "deepseek-flash-c56"), ("models", "deepseek-flash-c56-fault"), ("networks", "deepseek-ipc-v1"), ("budgets", "c56-deepseek"), ("budgets", "c56-concurrent"), ("budgets", "c56-fault"))}
    return hashlib.sha256(canonical_bytes(values)).hexdigest()


def round1_contract():
    campaign = profile("campaigns", "round1-files-v1", CONFIG_ROOT)
    values = {"campaign": campaign}
    for kind, alias in (("systems", campaign["system"]), ("models", campaign["model"]),
                        ("budgets", campaign["budget"]), ("prices", "deepseek-20261004-round1"),
                        ("networks", "deepseek-ipc-v1")):
        values[kind + "/" + alias] = profile(kind, alias, CONFIG_ROOT)
    return values


def require_observed():
    cfg = profile("campaigns", "round1-files-v1", CONFIG_ROOT)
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
    return cfg["observed_evidence"]


def require_admission(campaign=False):
    pointer = ROOT / ("configs/experiments/admissions/deepseek-round1.json" if campaign
                      else "configs/experiments/admissions/deepseek-c56.json")
    value = json.loads(pointer.read_bytes())
    path = ROOT / value["path"]
    if not path.resolve().is_relative_to((ROOT / "smoke-results").resolve()):
        raise ValueError("准入证据目录越界")
    raw = path.read_bytes()
    row = json.loads(raw)
    if (hashlib.sha256(raw).hexdigest() != value["sha256"] or row["status"] != "PASSED"
            or row["software_sha256"] != software_identity() or row["endpoint"] != "https://api.deepseek.com/chat/completions"
            or row["contract_sha256"] != contract_identity(campaign)
            or set(row["checks"]) != CHECKS or not all(v is True for v in row["checks"].values())):
        raise ValueError("DeepSeek 限定 admission 未通过或软件已变化")
    if campaign:
        require_observed()
        # 已归档的官方页面 bytes 必须与被冻结的合同一致。
        cfg = round1_contract()["campaign"]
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
