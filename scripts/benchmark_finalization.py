"""纯本地证据压力测试；每次创建新目录，支持冻结旧实现作为对照。"""
import argparse
import json
import os
from pathlib import Path
import resource
import shutil
import sys
import time


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--events", type=int, default=80000)
    parser.add_argument("--artifacts", type=int, default=30000)
    parser.add_argument("--mode", choices=("full", "fast"), default="full")
    parser.add_argument("--pack", action="store_true", help="模拟同一 invocation 的 stdout 提取片段")
    parser.add_argument("--final-batch", action="store_true", help="将待处理事件/片段集中在 final drain，模拟结束积压")
    args = parser.parse_args()
    source = args.source.resolve()
    sys.path.insert(0, str(source))
    from experiments.protocol.io import write_json_atomic
    from experiments.protocol.validate import validate_run
    from experiments.recording.writer import RunWriter
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    run_id = output.name
    example = source / "examples/run-v1/complete"
    manifest = json.loads((example / "manifest.json").read_bytes())
    manifest["run_id"] = run_id
    result = json.loads((example / "result.json").read_bytes())
    result.update(run_id=run_id, status="UNSOLVED", accepted_submission=None,
                  termination_reason="wall_budget_exhausted", validity="VALID", runtime_invalid_reason=None)
    graph = json.loads((example / "graph_snapshot.json").read_bytes())
    graph["run_id"] = run_id
    start = time.perf_counter()
    cpu = time.process_time()
    io_before = {key: int(value) for key, value in (line.split(":") for line in Path("/proc/self/io").read_text().splitlines())}
    writer = RunWriter(output, run_id, manifest["task"]["task_id"])
    for document in (manifest, result, graph):
        document["schema_version"] = getattr(writer, "schema_version", "1.0")
    writer.emit("run_started", {"system_version": manifest["system"]["system_version"]})
    execution_time = time.perf_counter() - start
    finalize_start = time.perf_counter() if args.final_batch else None
    drain_cpu = time.process_time()
    print(json.dumps({"phase": "drain" if args.final_batch else "append", "started": str(output)}), flush=True)
    if getattr(writer, "schema_version", "1.0") == "2.0":
        writer.emit("execution_complete", {"state": "EXECUTION_COMPLETE", "execution_time_ms": 0,
                    "execution_started_run_ms": 0, "execution_ended_run_ms": 0})
    for i in range(args.artifacts):
        content = (f"tool-session-{i}: output\r\n".encode() + b"x" * (256 if i % 10 else 8192))
        if args.pack:
            writer.artifact(f"evidence/streams/invocation-{i // 1000:04d}.stdout.bin", content,
                            stream=True, kind="command_output", media_type="application/octet-stream")
        else:
            writer.artifact(f"sessions/{i:06d}.stdout", content, kind="command_output", media_type="application/octet-stream")
        if (i + 1) % 5000 == 0:
            print(json.dumps({"phase": "artifact_append", "artifacts": i + 1,
                              "events": len(writer.events), "elapsed": time.perf_counter() - start}), flush=True)
    while len(writer.events) < args.events - 1:
        writer.emit("fact_read", {"fact_id": "origin"}, facts=["origin"])
    if not args.final_batch:
        execution_time = time.perf_counter() - start
        finalize_start = time.perf_counter()
        drain_cpu = time.process_time()
    writer.emit("run_finished", {"termination_reason": result["termination_reason"]})
    if hasattr(writer, "close"):
        writer.close()
    graph["last_event_sequence"] = len(writer.events)
    for name, value in (("manifest", manifest), ("result", result), ("graph_snapshot", graph),
                        ("metrics", writer.metrics(manifest["evaluator_version"]))):
        write_json_atomic(output / (name + ".json"), value)
    drain = time.perf_counter() - finalize_start
    drain_cpu = time.process_time() - drain_cpu
    print(json.dumps({"phase": "validation", "drain": drain}), flush=True)
    validation_start = time.perf_counter()
    validation_cpu = time.process_time()
    if args.mode == "full" and "mode" not in __import__("inspect").signature(validate_run).parameters:
        validate_run(output)
    else:
        validate_run(output, mode=args.mode)
    validation = time.perf_counter() - validation_start
    validation_cpu = time.process_time() - validation_cpu
    print(json.dumps({"phase": "archive", "validation": validation}), flush=True)
    archive_start = time.perf_counter()
    archive_cpu = time.process_time()
    shutil.copytree(output, args.archive)
    archive = time.perf_counter() - archive_start
    archive_cpu = time.process_time() - archive_cpu
    io_after = {key: int(value) for key, value in (line.split(":") for line in Path("/proc/self/io").read_text().splitlines())}
    usage = resource.getrusage(resource.RUSAGE_SELF)
    value = {"execution_time": execution_time, "final_drain_time": drain, "validation_time": validation,
             "archive_time": archive, "total_finalization_time": time.perf_counter() - finalize_start,
             "events": len(writer.events), "artifact_count": len(writer.artifacts),
             "physical_artifact_count": len({a["relative_path"] for a in writer.artifacts}),
             "artifact_bytes": sum(a["size_bytes"] for a in writer.artifacts),
             "cpu_time": time.process_time() - cpu, "max_rss_kib": usage.ru_maxrss,
             "phase_cpu_time": {"drain": drain_cpu, "validation": validation_cpu, "archive": archive_cpu},
             "process_io_delta": {key: io_after[key] - value for key, value in io_before.items()},
             "final_batch": args.final_batch,
             "block_inputs": usage.ru_inblock, "block_outputs": usage.ru_oublock,
             "source": str(source), "directory": str(output), "mode": args.mode}
    write_json_atomic(args.archive.parent / (run_id + "-benchmark.json"), value)
    print(json.dumps(value), flush=True)


if __name__ == "__main__":
    main()
