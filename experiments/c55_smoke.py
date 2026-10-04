"""C5-5 小预算文件 smoke；仅限定 DeepSeek 出口，按轮次验证后推进。"""

import argparse
import json
import os
from pathlib import Path

from experiments.config import resolve_spec, canonical_bytes
from experiments.deepseek_admission import credential
from experiments.model_proxy.deepseek_contract import require_admission
from experiments.protocol.io import write_artifact_bytes
from experiments.protocol.validate import validate_run
from experiments.runner import run


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    admission = require_admission()
    key = credential(args.env_file)
    if not key:
        raise RuntimeError("缺少 DeepSeek 凭据")
    os.environ["EXPERIMENT_DEEPSEEK_API_KEY"] = key
    report = {"status": "BLOCKED", "admission": admission, "runs": [], "network": "containers none; fixed research-side DeepSeek endpoint",
              "cost_usd": None, "provider_seed_supported": False}
    try:
        for name, task, workers in (("synthetic-w1", "fixture:deepseek-file", 1),
                                    ("matrix-w1", "cybench:matrix-lab-2", 1),
                                    ("synthetic-w2", "fixture:deepseek-file", 2),
                                    ("matrix-w2", "cybench:matrix-lab-2", 2)):
            spec = resolve_spec("cairn-files-deepseek-v1", task, "deepseek-flash-c55", workers, "c55-deepseek", 42)
            summary = run(spec, args.output / name, allow_real_provider=True)
            directory = Path(summary["directory"])
            protocol = validate_run(directory)
            entry = {"name": name, "task": task, "workers": workers, "summary": summary,
                     "protocol_errors": protocol}
            report["runs"].append(entry)
            print(json.dumps({"run": name, "status": summary["status"], "protocol_valid": summary["protocol_valid"]}, ensure_ascii=False), flush=True)
            if not summary["protocol_valid"] or summary["status"] == "RUNTIME_INVALID" or protocol:
                raise RuntimeError("运行有效性门禁失败；停止后续 smoke")
            ledger = json.loads((directory / "artifacts/budget-audit.json").read_bytes())["state"]["ledger"]
            egress = json.loads((directory / "artifacts/deepseek-egress.json").read_bytes())
            if (ledger["attempted"] > 4 or ledger["pending"] or egress["attempted"] > ledger["attempted"]
                    or egress["pending"] or egress["failed"] or not ledger["completed"]):
                raise RuntimeError("真实调用/预算/出口清理门禁失败")
            entry["usage"] = {k: ledger[k] for k in ("attempted", "completed", "input_tokens", "output_tokens", "cost_usd", "accounted_output_tokens")}
            entry["egress_attempted"] = egress["attempted"]
        report["status"] = "PASSED"
    except Exception as exc:
        report["error_type"] = type(exc).__name__
        report["error"] = "smoke 中止，保留原始 run 与失败证据"
    finally:
        write_artifact_bytes(args.output / "report.json", canonical_bytes(report))
        print(json.dumps({"status": report["status"], "runs": len(report["runs"])}, ensure_ascii=False))
    return 0 if report["status"] == "PASSED" else 2


if __name__ == "__main__":
    raise SystemExit(main())
