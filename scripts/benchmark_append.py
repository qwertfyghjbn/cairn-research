"""旧/新 append 的同字节、顺序和吞吐比较；无需 Cairn/Provider。"""
import argparse
import hashlib
import json
from pathlib import Path
import time

from experiments.protocol.io import AppendJsonlWriter, append_jsonl, write_json_atomic


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    results = []
    for count in (10000, 50000, 100000):
        pair = []
        for mode in ("old", "new"):
            path = args.output / f"{mode}-{count}.jsonl"
            started = time.perf_counter()
            if mode == "old":
                for i in range(count):
                    append_jsonl(path, {"sequence": i + 1, "data": "中文\r\n" + "x" * 128})
                syncs = count
            else:
                with AppendJsonlWriter(path) as writer:
                    for i in range(count):
                        writer.append({"sequence": i + 1, "data": "中文\r\n" + "x" * 128})
                syncs = writer.fsync_count
            wall = time.perf_counter() - started
            raw = path.read_bytes()
            rows = [json.loads(line) for line in raw.splitlines()]
            assert len(rows) == count
            assert [row["sequence"] for row in rows] == list(range(1, count + 1))
            pair.append({"mode": mode, "count": count, "wall_time": wall,
                         "size_bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest(),
                         "fsync_count": syncs, "ordering": True, "parseability": True})
        assert pair[0]["sha256"] == pair[1]["sha256"]
        results.extend(pair)
        print(json.dumps(pair), flush=True)
    write_json_atomic(args.output / "results.json", results)


if __name__ == "__main__":
    main()
