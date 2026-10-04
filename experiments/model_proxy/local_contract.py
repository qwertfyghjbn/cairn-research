"""本地真实模型的冻结计量合同；没有合格 admission 就不能成为可运行 profile。"""

import hashlib
import http.client
import json
from pathlib import Path
import re

from experiments.config import canonical_bytes

REQUIRED_FILES = {"config.json", "tokenizer.json", "tokenizer_config.json", "model.safetensors"}
ALLOWED_FILES = REQUIRED_FILES | {"generation_config.json", "special_tokens_map.json", "added_tokens.json", "vocab.json", "merges.txt"}
REQUIRED_CHECKS = {"real_json", "real_sse", "real_local_tool", "output_limit", "input_template_tools_usage",
                   "context_rejection", "missing_usage", "timeout", "client_disconnect", "cli_retry", "shared_budget", "offline_network"}
SOFTWARE_FILES = ["experiments/config.py", "experiments/protocol/io.py", "experiments/budget/ledger.py",
    "experiments/budget/pricing.py", "experiments/model_proxy/audit.py", "experiments/model_proxy/server.py",
    "experiments/model_proxy/offline_policy.py", "experiments/model_proxy/local_contract.py", "experiments/model_proxy/local_provider.py"]


def software_identity():
    root = Path(__file__).resolve().parents[2]
    return hashlib.sha256(canonical_bytes({name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in SOFTWARE_FILES})).hexdigest()


def bundle_identity(directory):
    directory = Path(directory).resolve()
    rows = []
    for name in sorted(ALLOWED_FILES):
        path = directory / name
        if not path.is_file():
            continue
        sha = hashlib.sha256()
        size = 0
        with path.open("rb") as stream:
            while raw := stream.read(1024 * 1024):
                sha.update(raw)
                size += len(raw)
        rows.append({"path": name, "size_bytes": size, "sha256": sha.hexdigest()})
    if not REQUIRED_FILES <= {r["path"] for r in rows}:
        raise ValueError("本地模型 bundle 不完整")
    return {"files": rows, "sha256": hashlib.sha256(canonical_bytes(rows)).hexdigest()}


def validate_contract(contract, *, admitted=False):
    fields = {"version", "model_id", "runtime_image", "bundle", "adapter_sha256", "context_window", "max_output_tokens",
              "input_metering", "output_limit", "tools", "api_cost", "hardware_cost", "provider_supports_seed"}
    if set(contract) != fields or contract["version"] != "local-transformers-v1":
        raise ValueError("未知本地计量合同")
    if not isinstance(contract["model_id"], str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", contract["model_id"]):
        raise ValueError("本地 model_id 无效")
    if not isinstance(contract["adapter_sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", contract["adapter_sha256"]):
        raise ValueError("计量/adapter 软件身份未冻结")
    if not re.fullmatch(r"[^\s@]+@sha256:[0-9a-f]{64}", contract["runtime_image"]):
        raise ValueError("本地推理镜像必须冻结 digest")
    if (contract["input_metering"] != "same-template-tokenizer-before-admission"
            or contract["output_limit"] != "generate-max-new-tokens"
            or contract["tools"] != "qwen-xml-local-functions-v1" or contract["api_cost"] is not None
            or contract["hardware_cost"] is not None or contract["provider_supports_seed"] is not False):
        raise ValueError("不能使用合成输入上界/价格或虚构本地费用")
    for key in ("context_window", "max_output_tokens"):
        if type(contract[key]) is not int or contract[key] < 1:
            raise ValueError("本地 context/output 无效")
    if contract["max_output_tokens"] >= contract["context_window"]:
        raise ValueError("本地输出上限超过 context")
    bundle = contract["bundle"]
    if (not isinstance(bundle, dict) or set(bundle) != {"files", "sha256"}
            or hashlib.sha256(canonical_bytes(bundle["files"])).hexdigest() != bundle["sha256"]
            or not REQUIRED_FILES <= {r["path"] for r in bundle["files"]}
            or len({r["path"] for r in bundle["files"]}) != len(bundle["files"])):
        raise ValueError("bundle 清单身份无效")
    for row in bundle["files"]:
        if (set(row) != {"path", "size_bytes", "sha256"} or row["path"] not in ALLOWED_FILES
                or type(row["size_bytes"]) is not int or row["size_bytes"] < 1
                or not re.fullmatch(r"[0-9a-f]{64}", row["sha256"])):
            raise ValueError("bundle 文件身份无效")
    return hashlib.sha256(canonical_bytes(contract)).hexdigest()


def require_admission(report, contract):
    identity = validate_contract(contract)
    if (report.get("kind") != "c53-local-model-admission" or report.get("status") != "PASSED"
            or report.get("real_inference") is not True or report.get("contract_sha256") != identity
            or {r.get("name") for r in report.get("checks", [])} != REQUIRED_CHECKS
            or len(report["checks"]) != len(REQUIRED_CHECKS) or not all(row.get("passed") is True for row in report["checks"])
            or report.get("network_mode") != "none"):
        raise ValueError("缺少已通过的真实全离线模型 admission，不能用假 Provider 替代")


class LocalInputCounter:
    def __init__(self, port, key, contract):
        self.port, self.key, self.contract = port, key, contract
        self.identity = validate_contract(contract)

    def __call__(self, raw, maximum):
        client = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            client.request("POST", "/cairn/count", raw, {"Authorization": "Bearer " + self.key})
            response = client.getresponse()
            body = response.read(8193)
            if response.status != 200 or len(body) > 8192:
                raise ValueError("本地 tokenizer 计量失败")
            row = json.loads(body)
            count = row["input_tokens"]
            if (row["contract_sha256"] != self.identity or row["request_sha256"] != hashlib.sha256(raw).hexdigest()
                    or type(count) is not int or count < 1 or count + maximum > self.contract["context_window"]):
                raise ValueError("本地 tokenizer/body/context 身份不符")
            return count
        finally:
            client.close()
