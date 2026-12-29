"""由 (arm, task, seed) 生成一次性 kill 计划。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "cairn" / "src"))

from cairn.dispatcher.recovery.kill_plan import LABEL, kill_index


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arm", required=True)
    parser.add_argument("--task", required=True)
    parser.add_argument("--seed", type=int, required=True)
    args = parser.parse_args()
    plan = {
        "arm": args.arm,
        "kills_per_run": 1,
        "planned_K": kill_index(args.arm, args.task, args.seed),
        "policy_version": LABEL,
        "seed": args.seed,
        "task": args.task,
    }
    json.dump(plan, sys.stdout, ensure_ascii=False, sort_keys=True)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
