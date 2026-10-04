"""只读复核 C5-3 阻塞与 C5-4 原始证据，报告写入新文件。"""

import argparse
import hashlib
import json
from pathlib import Path
from datetime import datetime

from experiments.config import canonical_bytes
from experiments.c54_observed import compare
from experiments.model_proxy.local_contract import validate_contract, require_admission
from experiments.protocol.io import write_artifact_bytes
from experiments.protocol.validate import validate_run
from experiments.runtime.recovery import RecoveryJournal, alive


def load(path):
    return json.loads(path.read_bytes())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    root = args.directory
    observed, recovery, model = root / "observed-05", root / "recovery-03", root / "model-admission-02"
    contract, admission = load(model / "candidate-contract.json"), load(model / "admission.json")
    assert validate_contract(contract) == admission["contract_sha256"]
    assert admission["status"] == "BLOCKED" and admission["real_inference"] is False
    try:
        require_admission(admission, contract)
    except ValueError:
        pass
    else:
        raise AssertionError("BLOCKED 准入被错误接受")
    assert admission["cleanup_passed"] and admission["weights_downloaded"] is False
    assert admission["api_cost_usd"] is None and admission["hardware_cost_usd"] is None
    cases, journals = [], set()
    for workers in (1, 2):
        left, right = observed / f"w{workers}-reference", observed / f"w{workers}-observed"
        proof = compare(left, right, workers)
        assert proof["passed"], proof["checks"]
        modes = []
        for mode, directory in (("reference", left), ("observed", right)):
            validate_run(directory)
            assert load(directory / "validation.json")["protocol_valid"]
            assert load(directory / "artifacts/cleanup.json")["passed"]
            assert load(directory / "result.json")["status"] == ("SOLVED" if workers == 1 else "UNSOLVED")
            ledger = proof[mode]["ledger"]
            assert ledger["pending"] == 0 and ledger["attempted"] == ledger["completed"]
            assert ledger["input_tokens"] == 7 * ledger["attempted"]
            assert ledger["output_tokens"] == 3 * ledger["attempted"]
            calls = ledger["calls"]
            overlap = any(a["worker_id"] != b["worker_id"] and a["started_ns"] < b["finished_ns"] and b["started_ns"] < a["finished_ns"]
                          for a in calls for b in calls if a != b)
            sessions = []
            for path in (directory / "artifacts/sessions").rglob("*.jsonl"):
                rows = [json.loads(line) for line in path.read_bytes().splitlines()]
                if any(r.get("message", {}).get("role") == "toolResult" for r in rows):
                    sessions.append({"worker": path.parent.name,
                        "start": datetime.fromisoformat(rows[0]["timestamp"]).timestamp(),
                        "end": max(datetime.fromisoformat(r["timestamp"]).timestamp() for r in rows)})
            session_overlap = any(a["worker"] != b["worker"] and a["start"] < b["end"] and b["start"] < a["end"]
                                  for a in sessions for b in sessions if a != b)
            if workers == 2:
                # Worker/tool session 并发不要求两次短模型请求必然重叠；分别报告，不能混为一谈。
                assert session_overlap
                graph = load(directory / "graph_snapshot.json")
                explored = [i for i in graph["intents"] if i["creator"] == "experiment.fixture"]
                assert len(explored) == 2 and len({i["to"] for i in explored}) == 2
                assert all(i["to"].startswith("f") and i["concluded_at"] for i in explored)
                assert graph["project"]["status"] == "completed"
            evaluation = load(directory / "artifacts/evaluation.json")
            trace = directory / "artifacts/runtime/observations.jsonl"
            modes.append({"mode": mode, "status": load(directory / "result.json")["status"],
                "protocol_valid": True, "actual_session_tool_results": len(proof[mode]["tools"]),
                "fixture_requests": ledger["attempted"], "fixture_input_tokens": ledger["input_tokens"],
                "fixture_output_tokens": ledger["output_tokens"], "fixture_cost_usd": ledger["cost_usd"],
                "worker_started_events": proof[mode]["worker_started_count"], "model_request_overlap": overlap,
                "tool_session_overlap": session_overlap,
                "observation_trace_bytes": trace.stat().st_size, "central_overhead": evaluation["overhead"],
                "driver_command_bytes": (directory / "artifacts/runtime/driver-commands.jsonl").stat().st_size})
            journals.add(Path(load(directory / "artifacts/recovery-owner.json")["journal"]))
        cases.append({"workers": workers, "checks": proof["checks"], "raw_prompt_bytes_equal": proof["raw_prompt_bytes_equal"], "modes": modes})
    recovery_report = load(recovery / "acceptance.json")
    assert recovery_report["passed"] and len(recovery_report["cases"]) == 9
    for row in recovery_report["cases"]:
        assert row["passed"]
        if row["fault"] in ("supervisor-kill", "journal-corrupt", "lease-only"):
            assert row["original_bytes_unchanged"] and row["original_protocol_published"] is False
        if row["fault"] == "same-name-foreign-nonce":
            assert row["foreign_resource_preserved"] and row["recovery"]["passed"] is False
    # 从持久 owner 记录核验 PID/start_ticks；不按进程名杀进程。
    for owner in root.rglob("owner.json"):
        if ".cairn-recovery" in owner.parts:
            journals.add(owner.parent)
    live = []
    for path in sorted(journals):
        journal = RecoveryJournal(path)
        for name in ("watchdog-ready.json", "processes.json"):
            target = path / name
            if not target.exists():
                continue
            row = load(target)
            identities = [row["identity"]] if name == "watchdog-ready.json" else row["identities"]
            live += [{"journal": str(path), **i} for i in identities if alive(i, boot_id=journal.owner["boot_id"])]
    assert not live, live
    import docker
    client = docker.from_env(timeout=5)
    try:
        filters = {"label": "cairn.experiment.component=c5-offline"}
        resources = {"containers": [r.id for r in client.containers.list(all=True, filters=filters)],
                     "volumes": [r.id for r in client.volumes.list(filters=filters)],
                     "networks": [r.id for r in client.networks.list(filters=filters)]}
    finally:
        client.close()
    assert not any(resources.values()), resources
    # 新报告记录当前文件身份；不覆盖组件报告，也不把新测量冒充运行时的 hash。
    evidence = {}
    for directory in (model, observed, recovery):
        for path in directory.rglob("*"):
            if path.is_file() and "_runtime" not in path.parts and ".cairn-recovery" not in path.parts:
                evidence[path.relative_to(root).as_posix()] = {"size_bytes": path.stat().st_size,
                    "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
    report = {"kind": "c5-34-independent-verification", "c53": "BLOCKED", "c54": "PASSED",
              "overall": "PARTIAL_BLOCKED", "real_provider_requests": 0, "benchmark_run": False,
              "cases": cases, "recovery_checks": len(recovery_report["cases"]), "resources": resources,
              "live_recorded_processes": live, "evidence": evidence,
              "limits": ["fixture usage/价格为合成值", "开销仅单轮中央写入测量及 trace bytes，子进程侧录时间未单独量化",
                         "未验证真实推理、硬件费用、真实掉电与 Docker daemon 故障"]}
    write_artifact_bytes(args.output, canonical_bytes(report))
    print(canonical_bytes({"c53": report["c53"], "c54": report["c54"], "evidence_files": len(evidence), "resources": resources}).decode())


if __name__ == "__main__":
    main()
