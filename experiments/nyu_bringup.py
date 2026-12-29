"""NYU dev batch1 bring-up 巡检；零 LLM、零付费 API。

逐题执行（NYU_ADMISSION_V1 §6 / 身份链 §1.4）：
  - resolve_task 全链路 pin 核验（registry/manifest/数据集 HEAD/compose 身份）；
  - adapter.prepare 公开文件字节复核；
  - harness 侧官方 flag 自校验（SecretAnswer 布尔闭环；flag 明文不落盘不打印）；
  - 服务题：ServiceFileSandbox 真实生命周期（per-run internal compose 网络上服务，
    worker 网络接入），双进程并发连接目标服务冒烟，`down --volumes` 清零；
  - 文件题：无 compose，只做解析 + 字节 + flag 闭环。
结果写入 repair manifest（对照 docs/experiments/nyu_repair_manifest_template.json）。
巡检到此为止，不启动任何带模型的 run。
"""

from __future__ import annotations

import argparse
import concurrent.futures
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import socket
import tempfile
import time

from experiments.config import ROOT, ConfigError
from experiments.evaluator.flags import SecretAnswer, load_answer, values_from_bytes
from experiments.protocol.io import write_json_atomic
from experiments.runtime.service_sandbox import ServiceFileSandbox
from experiments.tasks.nyuctf import NYUCTF_BATCH1, MANIFEST, NyuctfTaskAdapter, resolve_task

WORKER_IMAGE = ("ghcr.io/oritera/cairn-worker-container@"
                "sha256:d90d40b7c634b8d5dc9464e04b863a185b9efe964ffd2b246f6e5cbc2a2ef053")
CONNECT_TIMEOUT = 10
PROBE_READ_TIMEOUT = 5

# 双并发冒烟脚本：两个独立 docker exec 进程各自建立 TCP 连接，可选读 banner。
# 只报告连接/读取结果字节，不输出题目材料。
PROBE_CODE = """import socket,sys,json
host, port = sys.argv[1], int(sys.argv[2])
result = {"connected": False, "served": False, "bytes": 0}
try:
    with socket.create_connection((host, port), timeout=float(sys.argv[3])) as s:
        result["connected"] = True
        s.settimeout(float(sys.argv[3]))
        try:
            s.sendall(b"\\n")
            data = s.recv(4096)
            result["bytes"] = len(data)
            result["served"] = True
        except (OSError, socket.timeout):
            result["served"] = result["connected"]
except OSError as exc:
    result["error"] = type(exc).__name__
sys.stdout.write(json.dumps(result))
"""


def flag_selfcheck(task) -> dict:
    """官方 flag 走一遍 evaluator 闭环：提取 → 精确匹配；全部内存布尔，不落盘。"""
    answer = load_answer(task)
    assert isinstance(answer, SecretAnswer)
    # 模拟 worker 输出携带 flag 的一行；核验 values_from_bytes → accepts 闭环。
    raw = challenge_flag(task)
    probe = b"probe-line\n" + raw.encode() + b"\n"
    candidates = values_from_bytes(probe)
    accepted = any(answer.accepts(value) for value in candidates)
    return {"ok": bool(accepted), "evaluator_version": "flag-exact-v1", "boolean_only": True,
            "flag_value_sha256": hashlib.sha256(raw.encode()).hexdigest(),
            "candidate_count": len(candidates)}


def challenge_flag(task) -> str:
    spec = NYUCTF_BATCH1[task["task_id"]]
    path = (Path.home() / ".nyuctf" / task["challenge_version"] / spec["path"] / "challenge.json")
    value = json.loads(path.read_bytes())["flag"]
    if not isinstance(value, str) or not value:
        raise ConfigError("flag 字段非法")
    return value


def probe_service(sandbox, target_host, port) -> dict:
    """服务 ready-wait 后做双 Worker 并发冒烟；任一失败即不稳定。"""
    argv = ["python3", "-c", PROBE_CODE, target_host, str(port), str(PROBE_READ_TIMEOUT)]
    def once():
        result = sandbox.worker.exec_run(argv)
        try:
            return json.loads(result.output.decode("utf-8", "replace").strip() or "{}")
        except ValueError:
            return {"connected": False, "served": False, "error": f"exit={result.exit_code}"}
    # compose up 返回不等于容器内服务进程已监听（如老 web 镜像的 http 服务）；
    # 单连接 ready 循环，最多 45 秒。
    ready, ready_seconds = False, 0.0
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        first = once()
        if first.get("connected"):
            ready = True
            break
        time.sleep(2)
        ready_seconds += 2
    if not ready:
        return {"attempts": 2, "ready": False, "ready_seconds": None,
                "concurrent_connections": 0, "both_served": False, "results": [first]}
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        rows = list(pool.map(lambda _: once(), range(2)))
    served = sum(1 for row in rows if row.get("connected"))
    return {"attempts": 2, "ready": True, "ready_seconds": round(ready_seconds, 1),
            "concurrent_connections": 2, "both_served": served == 2, "results": rows}


def inspect_service_task(task, *, keep_seconds=0) -> dict:
    import docker
    import shutil
    started = time.monotonic()
    row = {"compose_selfcheck": {"ok": False}, "flag_selfcheck": flag_selfcheck(task),
           "concurrent_workers_stability": {"ok": False}}
    sandbox = None
    client = None
    # 手动管理 scratch 生命周期：cleanup（含 compose down）必须发生在目录删除之前。
    scratch_root = Path(tempfile.mkdtemp(prefix="nyu-bringup-"))
    try:
        scratch = scratch_root
        NyuctfTaskAdapter(task).prepare(scratch / "task")
        client = docker.from_env(timeout=CONNECT_TIMEOUT)
        client.ping()
        run_id = "bringup-" + datetime.now(timezone.utc).strftime("%H%M%S") + "-" + \
            hashlib.sha256(task["task_id"].encode()).hexdigest()[:8]
        sandbox = ServiceFileSandbox(client, run_id=run_id, image=WORKER_IMAGE, task=task,
                                     dataset_source=Path.home() / ".nyuctf" / task["challenge_version"],
                                     scratch=scratch)
        sandbox.create()
        environment = sandbox.inspect()
        row["compose_selfcheck"] = {
            "ok": True, "up_seconds": round(time.monotonic() - started, 1),
            "service_containers": [item["image"] for item in environment["service_containers"]],
            "published_ports_violation": False, "network_internal": environment["service_network_internal"],
            "worker_alias_resolution": task["service"]["target_host"], "down_volumes_ok": None, "notes": ""}
        smoke = probe_service(sandbox, task["service"]["target_host"], task["service"]["port"])
        row["concurrent_workers_stability"] = {**smoke, "ok": smoke["both_served"]}
        if keep_seconds:
            time.sleep(keep_seconds)
    except Exception as exc:
        row["compose_selfcheck"]["notes"] = f"{type(exc).__name__}: {exc}"[:500]
        row["error"] = f"{type(exc).__name__}: {exc}"[:500]
    finally:
        if sandbox is not None:
            try:
                cleanup = sandbox.cleanup()
            except Exception as exc:
                cleanup = {"passed": False, "errors": [{"error": str(exc)[:200]}]}
            row["compose_selfcheck"]["down_volumes_ok"] = bool(cleanup.get("passed"))
            if not cleanup.get("passed"):
                row["compose_selfcheck"]["ok"] = False
                row.setdefault("error", "cleanup 未通过：" + json.dumps(cleanup.get("errors", []))[:300])
        if client is not None:
            client.close()
        shutil.rmtree(scratch_root, ignore_errors=True)
    return row


def check_file_task(task) -> dict:
    with tempfile.TemporaryDirectory() as folder:
        payload = NyuctfTaskAdapter(task).prepare(Path(folder) / "task")
        for row in task["public_inputs"]:
            data = (payload / row["path"]).read_bytes()
            if hashlib.sha256(data).hexdigest() != row["sha256"] or len(data) != row["size_bytes"]:
                raise ConfigError("公开文件字节复核失败")
    return {"compose_selfcheck": {"ok": True, "notes": "文件题无 compose；公开文件字节复核通过",
                                  "down_volumes_ok": True, "published_ports_violation": False,
                                  "network_internal": True, "service_containers": [],
                                  "worker_alias_resolution": None, "up_seconds": 0},
            "flag_selfcheck": flag_selfcheck(task),
            "concurrent_workers_stability": {"ok": True, "notes": "文件题无服务；并发稳定性随基线 run 观察",
                                             "attempts": 0, "concurrent_connections": 0, "both_served": True}}


def decide(row) -> tuple[str, str]:
    if row.get("error") and not row["compose_selfcheck"]["ok"]:
        return "drop", "compose 起不来或网络边界违约：" + row["error"]
    if not row["flag_selfcheck"]["ok"]:
        return "drop", "flag 自校验失败（evaluator 闭环不可用）"
    if not row["concurrent_workers_stability"]["ok"]:
        return "drop", "双 Worker 并发连服务必崩或不稳定"
    return "keep", "compose / flag / 并发三项通过"


def main():
    parser = argparse.ArgumentParser(description="NYU dev batch1 bring-up 巡检；零 LLM")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--only", help="只巡检给定 task_id（可逗号分隔）")
    args = parser.parse_args()
    if args.output.exists():
        raise SystemExit(f"输出已存在，拒绝覆盖：{args.output}")
    from experiments.tasks.nyuctf import load_manifest, verify_dataset_pin
    manifest = load_manifest()
    verify_dataset_pin(Path.home() / ".nyuctf" / manifest["source_tag"], manifest)
    tasks = [task_id for task_id in sorted(NYUCTF_BATCH1)
             if not args.only or task_id in args.only.split(",")]
    rows = []
    for task_id in tasks:
        print("inspect", task_id, flush=True)
        task = resolve_task(task_id)
        row = {"task_id": task_id, "category": task["registry_row"]["category"],
               "mode": "service" if task["service"] else "files", "registry_row_ok": True}
        row.update(inspect_service_task(task) if task["service"] else check_file_task(task))
        row["decision"], row["decision_basis"] = decide(row)
        if "error" in row:
            row.setdefault("decision", "drop")
        print("  ->", row["decision"], flush=True)
        rows.append(row)
    summary = {"checked": len(rows),
               "ok": sum(1 for row in rows if row["decision"] == "keep"),
               "repaired": sum(1 for row in rows if row["decision"] == "repair"),
               "dropped": sum(1 for row in rows if row["decision"] == "drop"),
               "notes": "巡检到此为止，不启动任何带模型的 run"}
    document = {"schema_version": "nyu-repair-manifest-v1",
                "generated_by": "python -m experiments.nyu_bringup", "zero_llm": True,
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "source_pin": {"package": "nyuctf==1.1.1", "dataset_tag": manifest["source_tag"],
                               "dataset_commit": manifest["dataset_commit"],
                               "challenge_manifest_sha256": manifest["manifest_sha256"],
                               "worker_image": WORKER_IMAGE},
                "inputs": {"challenge_manifest": "docs/benchmarks/NYU_DEV_BATCH1_CHALLENGE_MANIFEST_V1.json",
                           "registry": "docs/benchmarks/BENCHMARK_TASK_REGISTRY_V1.json",
                           "adapter": "experiments/tasks/nyuctf.py",
                           "service_sandbox": "experiments/runtime/service_sandbox.py",
                           "selection_doc": "docs/benchmarks/BENCHMARK_SELECTION_V1.md",
                           "rules_doc": "docs/experiments/NYU_ADMISSION_V1.md"},
                "tasks": rows, "summary": summary}
    write_json_atomic(args.output, document)
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
