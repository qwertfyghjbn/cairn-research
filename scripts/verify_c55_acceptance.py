"""研究侧只读复核 C5-5：协议、真实 usage、隔离、脱敏和无残留。"""

import argparse
import hashlib
import hmac
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from experiments.config import canonical_bytes
from experiments.deepseek_admission import credential
from experiments.model_proxy.deepseek_contract import require_admission
from experiments.protocol.io import write_artifact_bytes
from experiments.protocol.validate import validate_run


def main():
    import docker
    parser = argparse.ArgumentParser()
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = {"status": "BLOCKED", "admission": require_admission(), "runs": [], "files": [], "secrets_found": 0}
    secret = credential(args.env_file).encode() if args.env_file else b""
    source = json.loads((args.directory / "report.json").read_bytes())
    for entry in source["runs"]:
        path = args.directory / entry["name"]
        validate_run(path)
        result = json.loads((path / "result.json").read_bytes())
        environment = json.loads((path / "artifacts/file-environment.json").read_bytes())
        ledger = json.loads((path / "artifacts/budget-audit.json").read_bytes())["state"]["ledger"]
        egress = json.loads((path / "artifacts/deepseek-egress.json").read_bytes())
        before = json.loads((path / "artifacts/source-identity.json").read_bytes())
        after = json.loads((path / "artifacts/source-identity-after.json").read_bytes())
        cleanup = json.loads((path / "artifacts/cleanup.json").read_bytes())
        checks = {"runtime_valid": result["status"] != "RUNTIME_INVALID",
                  "source_unchanged": before["source_tree_sha256"] == after["source_tree_sha256"],
                  "cleanup": cleanup["passed"] and not cleanup["files"]["errors"],
                  "network_none": all(environment[r]["network_mode"] == "none" for r in ("worker", "gateway")),
                  "network_profile": environment["policy"] == "deepseek-ipc-v1" and environment["provider"] == "deepseek",
                  "attempt_limit": egress["attempted"] <= ledger["attempted"] <= 4,
                  "output_limit": ledger["accounted_output_tokens"] <= 8192,
                  "closed": not egress["pending"] and not egress["failed"] and not ledger["pending"],
                  "real_inference": bool(ledger["completed"]),
                  "fixed_endpoint": all(r["endpoint"] == "https://api.deepseek.com/chat/completions" for r in egress["records"])}
        # 不输出模型文本或真实题候选 flag，只核对实际 session 里本地工具的数量。
        tools = 0
        for session in (path / "artifacts/sessions").rglob("*.jsonl"):
            tools += sum(json.loads(line).get("message", {}).get("role") == "toolResult" for line in session.read_bytes().splitlines())
        report["runs"].append({"name": entry["name"], "status": result["status"], "checks": checks,
                               "attempted": ledger["attempted"], "completed": ledger["completed"], "actual_local_tools": tools,
                               "input_tokens": ledger["input_tokens"], "output_tokens": ledger["output_tokens"], "cost_usd": ledger["cost_usd"]})
    client = docker.from_env(timeout=5)
    try:
        filters = {"label": "cairn.experiment.component=c5-offline"}
        report["remaining"] = {"containers": [r.name for r in client.containers.list(all=True, filters=filters)],
            "volumes": [r.name for r in client.volumes.list(filters=filters)],
            "networks": [r.name for r in client.networks.list(filters=filters)]}
    finally:
        client.close()
    from experiments.runtime.recovery import RecoveryJournal, alive
    report["live_recorded_processes"] = []
    for directory in (args.directory / ".cairn-recovery").iterdir():
        journal = RecoveryJournal(directory)
        if not journal.events_valid:
            raise RuntimeError("正常 smoke journal 链无效")
        identities = [journal.owner["owner_process"]]
        identities += [r["payload"]["identity"] for r in journal.events if r["kind"] in {"process_created", "watchdog_started"}]
        process_record = json.loads((directory / "processes.json").read_bytes())
        signature = process_record.pop("hmac_sha256")
        expected = hmac.new(bytes.fromhex(journal.owner["nonce"]), canonical_bytes(process_record), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature, expected) or process_record["boot_id"] != journal.owner["boot_id"]:
            raise RuntimeError("进程记录身份无效")
        identities += process_record["identities"]
        for identity in identities:
            if alive(identity, boot_id=journal.owner["boot_id"]):
                report["live_recorded_processes"].append(identity)
    for path in sorted(args.directory.rglob("*")):
        if not path.is_file():
            continue
        raw = path.read_bytes()
        if secret and secret in raw:
            report["secrets_found"] += 1
        report["files"].append({"path": path.relative_to(args.directory).as_posix(), "size_bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()})
    if (source["status"] == "PASSED" and len(report["runs"]) == 4
            and all(all(r["checks"].values()) and r["actual_local_tools"] for r in report["runs"])
            and not any(report["remaining"].values()) and not report["secrets_found"] and not report["live_recorded_processes"]):
        report["status"] = "PASSED"
    write_artifact_bytes(args.output, canonical_bytes(report))
    print(json.dumps({k: v for k, v in report.items() if k != "files"}, ensure_ascii=False))
    return 0 if report["status"] == "PASSED" else 2


if __name__ == "__main__":
    raise SystemExit(main())
