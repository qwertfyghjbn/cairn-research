"""按预注册 seed 抽取 round4/round5 held-out 题，并写出冻结结果。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from experiments.heldout_selection import DEFAULT_SEED, default_registry_path, select_from_path, selection_bytes
from experiments.protocol.io import write_json_atomic

DEFAULT_OUTPUT = ROOT / "configs" / "experiments" / "heldout" / "selection-20261005.json"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--registry", type=Path, default=default_registry_path())
    parser.add_argument("--write", type=Path, nargs="?", const=DEFAULT_OUTPUT)
    parser.add_argument("--check", type=Path)
    args = parser.parse_args()
    selection = select_from_path(args.registry, args.seed)
    payload = selection_bytes(selection)
    if args.check is not None:
        existing = args.check.read_bytes()
        if existing != payload:
            print("冻结结果与当前注册表、seed 的重算不一致", file=sys.stderr)
            return 2
        print(json.dumps({"mode": "check", "path": args.check.as_posix(), "ok": True}, ensure_ascii=False))
        return 0
    if args.write is not None:
        args.write.parent.mkdir(parents=True, exist_ok=True)
        write_json_atomic(args.write, selection)
        print(json.dumps({"mode": "write", "path": args.write.as_posix(), "selection_sha256": selection["selection_sha256"]}, ensure_ascii=False))
        return 0
    sys.stdout.buffer.write(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
