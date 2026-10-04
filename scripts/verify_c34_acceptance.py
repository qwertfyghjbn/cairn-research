"""复核矩阵证据，并补验真实容器在途请求的预算取消与 SIGINT。"""

import argparse
import json
from pathlib import Path
import signal
import subprocess
import sys
import time

from experiments.config import ROOT
from experiments.protocol.io import write_artifact_bytes, write_json_atomic
from experiments.protocol.validate import validate_run


def check(directory, *, cancellation=False):
    validate_run(directory)
    result = json.loads((directory / "result.json").read_bytes())
    assert json.loads((directory / "publication.json").read_bytes())["published"]
    assert json.loads((directory / "artifacts/cleanup.json").read_bytes())["passed"]
    ledger = json.loads((directory / "artifacts/budget-audit.json").read_bytes())["state"]["ledger"]
    assert ledger["pending"] == 0
    evaluation = json.loads((directory / "artifacts/evaluation.json").read_bytes())
    for source in evaluation.get("sources", []):
        if source["eligible"]:
            assert evaluation["budget_started_ns"] <= source["observed_ns"] < evaluation["evidence_cutoff_ns"]
    for path in directory.rglob("*"):
        if path.is_file():
            assert b"fixture-upstream-key" not in path.read_bytes(), path
    if cancellation:
        assert result["status"] == "UNSOLVED"
        assert ledger["attempted"] >= 1
        assert any(row["status"] == "cancelled" for row in ledger["calls"])
        assert ledger["input_tokens"] is None and ledger["cost_usd"] is None
        assert ledger["accounted_input_tokens"] > 0 and float(ledger["accounted_cost_usd"]) > 0
    return {"status": result["status"], "termination_reason": result["termination_reason"],
            "attempted": ledger["attempted"], "pending": ledger["pending"], "cost_usd": ledger["cost_usd"],
            "accounted_cost_usd": ledger["accounted_cost_usd"], "protocol_valid": True, "cleanup_passed": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--matrix", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = json.loads((args.matrix / "acceptance.json").read_bytes())
    assert report["passed"] and len(report["cases"]) == 9
    matrix = {row["case"]: check(args.matrix / row["case"]) for row in report["cases"]}
    wrong = json.loads((args.matrix / "wrong/graph_snapshot.json").read_bytes())
    assert wrong["project"]["status"] == "completed" and matrix["wrong"]["status"] == "UNSOLVED"
    for name in ("input", "output", "cost"):
        assert matrix[name]["attempted"] == 0
    args.output.mkdir(parents=True, exist_ok=False)
    extra = {}
    for mode in ("wall-inflight", "interrupt-inflight"):
        directory = args.output / mode
        command = [sys.executable, "-m", "experiments.run", "--system", "cairn-files-candidate-v1",
            "--task", "fixture:stall", "--model", "chat-fixture", "--workers", "2", "--budget",
            "20s" if mode == "wall-inflight" else "45s", "--seed", "42", "--output", str(directory)]
        with subprocess.Popen(command, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            try:
                if mode == "interrupt-inflight":
                    until = time.monotonic() + 45
                    while True:
                        assert process.poll() is None
                        assert time.monotonic() < until
                        events = directory / "events.jsonl"
                        if events.exists() and b'"event_type":"llm_call_started"' in events.read_bytes():
                            process.send_signal(signal.SIGINT)
                            break
                        time.sleep(0.05)
                stdout, stderr = process.communicate(timeout=90)
            except BaseException:
                process.send_signal(signal.SIGINT)
                process.communicate(timeout=45)
                raise
        write_artifact_bytes(args.output / (mode + "-cli.stdout"), stdout)
        write_artifact_bytes(args.output / (mode + "-cli.stderr"), stderr)
        assert process.returncode == 0, stdout + stderr
        extra[mode] = check(directory, cancellation=True)
        assert extra[mode]["termination_reason"] == ("wall_budget_exhausted" if mode == "wall-inflight" else "run_interrupted")
        print(json.dumps({"case": mode, "passed": True}), flush=True)
    write_json_atomic(args.output / "verification.json", {"passed": True, "benchmark_run": False,
        "real_provider_requests": 0, "matrix": matrix, "inflight": extra})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
