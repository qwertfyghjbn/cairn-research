"""只读复核 C5 组件证据与全离线矩阵；报告写到新的独立文件。"""

import argparse
import hashlib
import json
from pathlib import Path

from experiments.protocol.io import write_json_atomic
from experiments.protocol.validate import validate_run


def verify(component, matrix):
    accepted = json.loads((component / "acceptance.json").read_bytes())
    assert accepted["passed"] and accepted["real_provider_requests"] == 0 and not accepted["public_network_probe_targets"]
    artifacts = [json.loads(line) for line in (component / "artifact-index.jsonl").read_bytes().splitlines()]
    for row in artifacts:
        path = (component / "artifacts" / row["path"]).resolve()
        assert path.is_relative_to((component / "artifacts").resolve()) and path.is_file()
        data = path.read_bytes()
        assert row["size_bytes"] == len(data) and row["sha256"] == hashlib.sha256(data).hexdigest(), row["path"]
    network = json.loads((component / "artifacts/network-admission.json").read_bytes())
    assert network["passed"] and all(row["passed"] for row in network["checks"])
    assert network["controlled_targets"]["selftest_counts"] == [1, 1, 1]
    assert network["controlled_targets"]["final_counts"] == [1, 1, 1]
    environment = json.loads((component / "artifacts/file-environment.json").read_bytes())
    assert environment["created_networks"] == [] and environment["published_ports"] == []
    for role in ("worker", "gateway"):
        assert environment[role]["network_mode"] == "none"
    ledger = json.loads((component / "artifacts/budget-audit.json").read_bytes())["state"]["ledger"]
    assert ledger["attempted"] == ledger["completed"] == 2 and ledger["pending"] == 0
    cleanup = json.loads((component / "artifacts/cleanup.json").read_bytes())
    assert cleanup["passed"] and not cleanup["errors"] and cleanup["resources"]["passed"] and not cleanup["resources"]["remaining"]
    tools = json.loads((component / "artifacts/toolchain-admission.json").read_bytes())
    assert tools["passed"] and not tools["real_exe_executed"] and all(row["passed"] for row in tools["checks"])
    matrix_report = json.loads((matrix / "acceptance.json").read_bytes())
    assert matrix_report["system"] == "cairn-files-offline-v1" and matrix_report["passed"]
    assert len(matrix_report["cases"]) == 9
    for row in matrix_report["cases"]:
        directory = matrix / row["case"]
        validate_run(directory)
        result = json.loads((directory / "result.json").read_bytes())
        assert result["status"] == row["expected_status"] and row["passed"]
        manifest = json.loads((directory / "manifest.json").read_bytes())
        assert manifest["system"]["system_version"] == "cairn-files-offline-v1"
        assert manifest["environment"]["network_mode"] == "none; run-owned Unix model socket"
        environment = json.loads((directory / "artifacts/file-environment.json").read_bytes())
        assert environment["created_networks"] == [] and environment["published_ports"] == []
        assert environment["worker"]["mounts"][0]["RW"] is False
        assert json.loads((directory / "artifacts/cleanup.json").read_bytes())["passed"]
        for path in directory.rglob("*"):
            if path.is_file():
                assert b"fixture-upstream-key" not in path.read_bytes(), path
    for path in component.rglob("*"):
        if path.is_file():
            assert b"fixture-upstream-key" not in path.read_bytes(), path
    return {"kind": "c5-12-evidence-verification", "passed": True, "benchmark_run": False,
            "real_provider_requests": 0, "component_artifacts_verified": len(artifacts),
            "network_checks": len(network["checks"]), "tool_checks": len(tools["checks"]), "matrix_cases": 9,
            "component": str(component), "matrix": str(matrix), "historical_python_decompile": "未验收"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--component", type=Path, required=True)
    parser.add_argument("--matrix", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    if args.report.exists():
        raise FileExistsError("复核报告不得覆盖已有证据")
    report = verify(args.component, args.matrix)
    write_json_atomic(args.report, report)
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
