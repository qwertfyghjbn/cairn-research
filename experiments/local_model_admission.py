"""核验已有模型与隔离 runtime；缺条件输出 BLOCKED，不下载/伪造真实推理结果。"""

import argparse
import hashlib
import json
from pathlib import Path
import secrets

from experiments.config import CONFIG_ROOT, canonical_bytes, profile
from experiments.protocol.io import write_artifact_bytes, write_json_atomic
from experiments.model_proxy.local_contract import bundle_identity, validate_contract, software_identity
from experiments.runtime.offline_sandbox import OfflineFileSandbox
from experiments.runtime.process_scope import RunProcessScope
from experiments.runtime.recovery import RecoveryJournal, RecoveryWatchdog


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-directory", type=Path, required=True)
    parser.add_argument("--runtime-image", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, mode=0o700, exist_ok=False)
    identity = bundle_identity(args.model_directory)
    config = json.loads((args.model_directory / "config.json").read_bytes())
    contract = {"version": "local-transformers-v1", "model_id": "local-qwen2-candidate", "runtime_image": args.runtime_image,
                "bundle": identity, "adapter_sha256": software_identity(), "context_window": min(4096, config.get("max_position_embeddings", 4096)),
                "max_output_tokens": 64, "input_metering": "same-template-tokenizer-before-admission",
                "output_limit": "generate-max-new-tokens", "tools": "qwen-xml-local-functions-v1",
                "api_cost": None, "hardware_cost": None, "provider_supports_seed": False}
    sha = validate_contract(contract)
    write_artifact_bytes(args.output / "candidate-contract.json", canonical_bytes(contract))
    report = {"kind": "c53-local-model-admission", "status": "BLOCKED", "real_inference": False,
              "network_mode": "none", "contract_sha256": sha, "model_directory": str(args.model_directory),
              "checks": [], "api_cost_usd": None, "hardware_cost_usd": None, "weights_downloaded": False}
    import docker
    client = docker.from_env(timeout=5)
    scope = RunProcessScope()
    run_id = "c53-model-" + secrets.token_hex(6)
    journal = RecoveryJournal.create(run_id, args.output.resolve(), args.runtime_image)
    watchdog = RecoveryWatchdog(journal, scope)
    sandbox = OfflineFileSandbox(client, run_id=run_id, image=args.runtime_image, journal=journal)
    try:
        sandbox.create()
        write_artifact_bytes(args.output / "environment.json", canonical_bytes(sandbox.inspect()))
        probe = sandbox.gateway.exec_run(["python3", "-c", "import importlib.util,json; print(json.dumps({n:importlib.util.find_spec(n) is not None for n in ['torch','transformers','tokenizers','safetensors','accelerate','bitsandbytes']}))"])
        write_artifact_bytes(args.output / "runtime-probe.stdout", probe.output)
        packages = json.loads(probe.output)
        required = {"torch", "transformers", "tokenizers", "safetensors", "accelerate"}
        if config.get("quantization_config", {}).get("quant_method") == "bitsandbytes":
            required.add("bitsandbytes")
        missing = sorted(n for n in required if not packages.get(n))
        report["checks"] = [{"name": "完整公开权重 bytes 身份", "passed": True},
                            {"name": "固定 none 网络与权限", "passed": True},
                            {"name": "推理运行时已存在", "passed": not missing}]
        report["missing_runtime_packages"] = missing
        if missing:
            report["blocked_reason"] = "缓存镜像缺少推理依赖；不安装或下载，未加载权重执行真实推理"
        else:
            report["blocked_reason"] = "运行时存在，但真实模型 JSON/SSE/工具/usage/取消全合同仍需独立执行后才可签发 profile"
    except Exception as exc:
        report["blocked_reason"] = type(exc).__name__ + ": " + str(exc)
    finally:
        cleanup = sandbox.cleanup()
        write_artifact_bytes(args.output / "cleanup.json", canonical_bytes(cleanup))
        scope.cleanup(term_seconds=1, kill_seconds=1)
        watchdog.finish()
        client.close()
        report["cleanup_passed"] = cleanup["passed"]
        write_json_atomic(args.output / "admission.json", report)
    print(canonical_bytes(report).decode())
    return 2 if report["status"] != "PASSED" else 0


if __name__ == "__main__":
    raise SystemExit(main())
