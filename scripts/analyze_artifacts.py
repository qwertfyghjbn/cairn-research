"""只读 artifact 索引与脱敏 evaluation 的来源标签；不读取原始模型/题目内容。"""
import argparse
from collections import Counter
import json
from pathlib import Path


def analyze(directory):
    types, producers, workers, sizes = Counter(), Counter(), Counter(), []
    streams = {"stdout_count": 0, "stderr_count": 0, "stdout_bytes": 0, "stderr_bytes": 0,
               "empty_stderr_count": 0}
    rows = []
    with (directory / "artifacts/index.jsonl").open("rb") as handle:
        for line in handle:
            row = json.loads(line)
            rows.append(row)
            size, path = row["size_bytes"], row["relative_path"]
            sizes.append(size)
            types[row["artifact_type"]] += 1
            parts = Path(path).parts
            producers[parts[1] if len(parts) > 2 else "run-documents"] += 1
            workers[row["producer_worker_id"] or "supervisor"] += 1
            for stream in ("stdout", "stderr"):
                if path.endswith((f"-{stream}.txt", f".{stream}")):
                    streams[stream + "_count"] += 1
                    streams[stream + "_bytes"] += size
                    if stream == "stderr" and size == 0:
                        streams["empty_stderr_count"] += 1
    sizes.sort()
    count = len(sizes)
    distribution = {label: sum(low <= size < high for size in sizes) for label, low, high in (
        ("zero", 0, 1), ("1_to_1023", 1, 1024), ("1k_to_4k", 1024, 4096),
        ("4k_to_64k", 4096, 65536), ("64k_to_1m", 65536, 1048576), ("ge_1m", 1048576, float("inf")))}
    sources = Counter()
    invocations = Counter()
    packed_ids = set()
    evaluation = directory / "artifacts/evaluation.json"
    if evaluation.exists():
        for row in json.loads(evaluation.read_bytes()).get("sources", []):
            sources[row["source"].split(":", 1)[0]] += 1
            if row["source"].startswith("worker-stdout:"):
                invocations[row["source"].split(":")[1]] += 1
                packed_ids.add(row["artifact_id"])
    return {"directory": str(directory), "artifact_count": count, "artifact_bytes": sum(sizes),
            "count_by_type": dict(types), "size_distribution": distribution,
            "size_percentiles": {str(p): sizes[min(count - 1, int(count * p / 100))] if count else None for p in (50, 90, 99)},
            "tiny_artifact_ratio_lt_1k": sum(size < 1024 for size in sizes) / count if count else 0,
            "top_producers": producers.most_common(12), "top_workers": workers.most_common(12),
            "evidence_source_counts": dict(sources), "stdout_stderr": streams,
            "packing_projection": {"stdout_evidence_chunks": len(packed_ids),
                                   "stdout_invocations": len(invocations),
                                   "projected_physical_artifacts": count - len(packed_ids) + len(invocations),
                                   "bytes_preserved": sum(row["size_bytes"] for row in rows if row["artifact_id"] in packed_ids)},
            "stream_chunk_policy": "当前 worker stdout/stderr 每次 invocation 已各一个文件；代理 SSE response 每次 request 已一个完整文件"}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("runs", nargs="+", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    results = [analyze(directory) for directory in args.runs]
    with args.output.open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(results, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
