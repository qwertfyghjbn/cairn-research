"""C3+C4 完整回归矩阵：真实 Cairn/Pi 容器，本地合成 Provider 和答案。"""

import argparse
from dataclasses import replace
from pathlib import Path

from experiments.config import canonical_bytes, resolve_spec
from experiments.protocol.io import write_json_atomic
from experiments.runner import run


CASES = [
    ("success", "fixture:file-flag", {}, "SOLVED", None),
    ("wrong", "fixture:wrong-flag", {}, "UNSOLVED", None),
    ("wall", "fixture:stall", {"wall_clock_seconds": 8}, "UNSOLVED", None),
    ("calls", "fixture:call-loop", {"llm_calls": 1}, "UNSOLVED", None),
    ("input", "fixture:file-flag", {"input_tokens": 1}, "UNSOLVED", None),
    ("output", "fixture:file-flag", {"output_tokens": 1}, "UNSOLVED", None),
    ("cost", "fixture:file-flag", {"cost_usd": 0}, "UNSOLVED", None),
    ("no-usage", "fixture:no-usage", {}, "RUNTIME_INVALID", "provider_failure"),
    ("provider-error", "fixture:provider-error", {}, "RUNTIME_INVALID", "provider_failure"),
]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--system", choices=["cairn-files-candidate-v1", "cairn-files-offline-v1"], default="cairn-files-candidate-v1")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    results = []
    for name, task, limits, status, invalid in CASES:
        spec = resolve_spec(args.system, task, "chat-fixture", 2, "c34-fixture", 42)
        spec = replace(spec, budget={**spec.budget, **limits})
        summary = run(spec, args.output / name)
        passed = summary["status"] == status and summary["runtime_invalid_reason"] == invalid and summary["protocol_valid"] and summary["cleanup_passed"]
        if name in ("wall", "calls", "input", "output", "cost"):
            expected = {"wall": "wall", "calls": "llm_calls", "input": "input_tokens", "output": "output_tokens", "cost": "cost_usd"}[name]
            passed = passed and summary["termination_reason"] == expected + "_budget_exhausted"
        results.append({"case": name, "expected_status": status, "passed": passed, "summary": summary})
        print(canonical_bytes({"case": name, "passed": passed, "status": summary["status"]}).decode(), flush=True)
    report = {"kind": "c34-synthetic-full-run-acceptance", "system": args.system, "benchmark_run": False, "real_provider_requests": 0,
              "passed": all(row["passed"] for row in results), "cases": results}
    write_json_atomic(args.output / "acceptance.json", report)
    return 0 if report["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
