"""确认收尾才发现的 metering 失败同时进入 result、事件和 metrics。"""

import argparse
import json
from pathlib import Path
import subprocess
import sys

from experiments.config import ROOT
from experiments.protocol.io import write_json_atomic
from experiments.protocol.validate import validate_run


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    command = [sys.executable, "-m", "experiments.run", "--system", "cairn-files-candidate-v1",
        "--task", "fixture:no-usage", "--model", "chat-fixture", "--workers", "2",
        "--budget", "c34-fixture", "--seed", "42", "--output", str(args.output)]
    completed = subprocess.run(command, cwd=ROOT, capture_output=True, timeout=90)
    assert completed.returncode == 2, completed.stdout + completed.stderr
    directory = Path(json.loads(completed.stdout)["directory"])
    validate_run(directory)
    result = json.loads((directory / "result.json").read_bytes())
    assert result["runtime_invalid_reason"] == "provider_failure"
    events = [json.loads(line) for line in (directory / "events.jsonl").read_bytes().splitlines()]
    failures = [row for row in events if row["event_type"] == "runtime_error"]
    assert any(row["payload"]["category"] == "provider_failure" for row in failures)
    metrics = json.loads((directory / "metrics.json").read_bytes())["values"]
    assert metrics["runtime_failures"] == len(failures) >= 1
    assert metrics["tokens_total"] is None and metrics["cost_total_usd"] is None
    assert json.loads((directory / "artifacts/cleanup.json").read_bytes())["passed"]
    write_json_atomic(args.output.parent / (args.output.name + "-close-failure-verification.json"), {"passed": True,
        "runtime_failures": metrics["runtime_failures"], "real_provider_requests": 0})
    print("close-failure-audit: passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
