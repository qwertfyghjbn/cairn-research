"""单 run supervisor：准备、执行、预算、独立评测和协议发布。"""

from __future__ import annotations

import copy
import gzip
import hashlib
import importlib
import io
import json
import os
from pathlib import Path
import platform
import shutil
import signal
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request
import uuid

from experiments.config import ROOT, RunSpec, canonical_bytes, digest
from experiments.evaluator.mock import VERSION, evaluate

# 文件任务语义（worker 容器 + flag evaluator + file sandbox）：cybench files 与 nyuctf 同路径。
FILE_KINDS = ("files", "nyuctf")
from experiments.protocol.io import write_json_atomic
from experiments.protocol.validate import ProtocolValidationError, validate_run
from experiments.recording.writer import RunWriter, utc_now
from experiments.runtime.process_scope import RunProcessScope
from experiments.tasks.mock import prepare


class RunFailure(RuntimeError):
    def __init__(self, category: str, message: str):
        self.category = category
        super().__init__(message)


def runtime_preflight() -> dict:
    if sys.platform != "linux":
        raise RunFailure("container_failure", "实际运行需要 Linux/WSL；Windows 可使用 --dry-run")
    if sys.version_info < (3, 12):
        raise RunFailure("container_failure", "运行需要 Python >= 3.12")
    for name in ("cairn", "fastapi", "uvicorn", "yaml", "requests", "pydantic"):
        try:
            importlib.import_module(name)
        except ImportError as exc:
            raise RunFailure("container_failure", f"当前解释器缺少已有依赖：{name}") from exc
    binary = shutil.which("python3")
    if not binary:
        raise RunFailure("worker_crash", "Cairn MockDriver 要求 python3 在 PATH 上")
    import cairn
    if Path(cairn.__file__).resolve().parent != (ROOT / "cairn/src/cairn").resolve():
        raise RunFailure("container_failure", "当前 Cairn 包不属于研究工作树，请使用仓库已有 venv")
    return {"platform": platform.platform(), "python": platform.python_version(),
            "interpreter": sys.executable, "mock_binary": binary}


SOURCE_SCOPE_FOLDERS = ("cairn/src", "experiments", "configs/experiments",
                        "schemas/run-v1", "schemas/run-v2")
SOURCE_SCOPE_FILES = ("cairn/pyproject.toml", "cairn/uv.lock")
SOURCE_SCOPE = SOURCE_SCOPE_FOLDERS + SOURCE_SCOPE_FILES


def source_files(capture_bytes: bool) -> tuple[dict[str, str], dict[str, bytes]]:
    """遍历指纹范围内的源码，返回 (path -> sha256, path -> bytes)。

    capture_bytes=False 时字节表为空：运行结束的漂移复核只比对树哈希。
    """
    hashes: dict[str, str] = {}
    blobs: dict[str, bytes] = {}

    def take(path: Path) -> None:
        name = path.relative_to(ROOT).as_posix()
        data = path.read_bytes()
        hashes[name] = hashlib.sha256(data).hexdigest()
        if capture_bytes:
            blobs[name] = data

    for folder in SOURCE_SCOPE_FOLDERS:
        for path in sorted((ROOT / folder).rglob("*")):
            if path.is_file() and path.suffix in (".py", ".md", ".json"):
                take(path)
    for name in SOURCE_SCOPE_FILES:
        take(ROOT / name)
    return hashes, blobs


def source_identity(capture_bytes: bool = True) -> tuple[dict, dict[str, bytes]]:
    """返回 (可序列化身份, 源码字节)。dirty run 靠源码字节打包快照。"""
    def git(*argv):
        return subprocess.check_output(["git", "-C", str(ROOT), *argv], stderr=subprocess.DEVNULL)

    files, blobs = source_files(capture_bytes)
    commit = git("rev-parse", "HEAD").decode("ascii").strip()
    dirty = bool(git("status", "--porcelain"))
    # git diff 覆盖不了未跟踪文件，而被指纹的源码里正好有未跟踪的新模块；
    # 快照保存的是实际字节，比 diff 更完整，所以这里只列出未跟踪路径供核对。
    untracked = git("ls-files", "--others", "--exclude-standard", "--", *SOURCE_SCOPE).decode("utf-8")
    identity = {
        "git_commit": commit,
        "dirty": dirty,
        "source_tree_sha256": digest(files),
        "files": files,
        "untracked_in_scope": sorted(name for name in untracked.split("\n") if name in files),
        "identity_policy": ("实际工作树字节指纹；dirty run 不能声称仅由 Git commit 复现，"
                            "复现依据是 source_tree_sha256 加同 run 的源码快照"),
    }
    return identity, blobs


def source_snapshot(blobs: dict[str, bytes]) -> bytes:
    """把被指纹的源码字节原样打包，dirty run 由此可复原实际使用的代码。

    直接用指纹阶段读到的字节，不再回读一遍：慢速挂载上重读几百个文件要数秒，
    而这段时间压在 dispatcher 启动之前，会吃掉集成测试的调度预算。
    mtime/uid/排序全部固定：同一棵工作树总是得到同一份字节，快照可被独立复核。
    """
    buffer = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buffer, mtime=0) as compressed:
        with tarfile.open(fileobj=compressed, mode="w", format=tarfile.GNU_FORMAT) as archive:
            for name in sorted(blobs):
                data = blobs[name]
                info = tarfile.TarInfo(name)
                info.size = len(data)
                info.mtime = 0
                info.mode = 0o644
                info.uid = info.gid = 0
                info.uname = info.gname = ""
                info.type = tarfile.REGTYPE
                archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def child_environment() -> dict:
    # Mock 不使用 API 凭据；不将宿主的秘密或代理配置带入子进程。
    env = {key: os.environ[key] for key in ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR") if key in os.environ}
    env.update(PYTHONPATH=os.pathsep.join((str(ROOT), str(ROOT / "cairn" / "src"))),
               PYTHONUNBUFFERED="1", PYTHONDONTWRITEBYTECODE="1")
    for key in ("CAIRN_FLUSH_EVENTS", "CAIRN_FLUSH_SECONDS", "CAIRN_FSYNC_EVENTS", "CAIRN_FSYNC_SECONDS", "CAIRN_REVIEW_LOG"):
        if key in os.environ:
            env[key] = os.environ[key]
    return env


class TraceReader:
    def __init__(self, path: Path, writer: RunWriter):
        self.path, self.writer = path, writer
        self.offset = 0
        self.records = []
        self.starts = {}
        self.claimed = set()
        self.errors = []
        self.file_run = None

    def error(self, message):
        if message not in self.errors:
            self.errors.append(message)
            self.writer.emit("runtime_error", {"category": "protocol_failure", "message": message,
                                                "retryable": False})

    def drain(self, *, final=False):
        if not self.path.exists():
            return
        with self.path.open("rb") as stream:
            stream.seek(self.offset)
            while True:
                line = stream.readline()
                if not line:
                    break
                if not line.endswith(b"\n"):
                    if final:
                        self.error("侧录尾部含未完成 JSON 行；原始字节保留")
                    break
                self.offset = stream.tell()
                try:
                    record = json.loads(line)
                    self.record(record)
                    self.records.append(record)
                except (ValueError, KeyError, TypeError):
                    self.error("侧录记录损坏或结构不完整；原始字节保留")

    def record(self, row):
        writer = self.writer
        common = {"timestamp": row["timestamp"], "source_ns": row["monotonic_ns"]}
        if row["kind"] in ("worker_started", "worker_stopped"):
            payload = {key: row[key] for key in ("invocation", "phase")}
            payload.update(worker_type=row.get("worker_type", "mock"), observation_timestamp=row["timestamp"])
            invocation = row["invocation"]
            if row["kind"] == "worker_stopped":
                payload.update({key: row[key] for key in ("returncode", "timed_out", "cancelled", "cancel_reason")})
            event = writer.emit(row["kind"], payload, worker_id=row["worker_id"],
                                parent=self.starts.get(invocation), duration_ms=row.get("duration_ms"), **common)
            if row["kind"] == "worker_started":
                self.starts[invocation] = event["event_id"]
                writer.artifact(f"workers/{invocation}-prompt.json", row["prompt"].encode("utf-8"),
                                kind="prompt", producer=event["event_id"], worker_id=row["worker_id"])
            else:
                for name in ("stdout", "stderr"):
                    writer.artifact(f"workers/{invocation}-{name}.txt", row[name].encode("utf-8"),
                                    kind="command_output", media_type="text/plain; charset=utf-8",
                                    producer=event["event_id"], worker_id=row["worker_id"], redacted=self.file_run is not None)
                if self.file_run and self.file_run.collector:
                    # Pi stdout 含 user prompt 回显；仅 assistant/tool 内容进入候选。
                    from experiments.evaluator.flags import pi_output_evidence
                    for number, data in enumerate(pi_output_evidence(row["stdout"])):
                        self.file_run.capture(data, f"worker-stdout:{invocation}:{number}", row["worker_id"])
                    tools = {}
                    for line in row["stdout"].splitlines():
                        try:
                            tool = json.loads(line)
                        except ValueError:
                            continue
                        if not isinstance(tool, dict) or tool.get("type") not in ("tool_execution_start", "tool_execution_end"):
                            continue
                        raw_id = tool.get("toolCallId")
                        name = tool.get("toolName")
                        if not isinstance(raw_id, str) or not isinstance(name, str):
                            continue
                        call_id = "tool-" + hashlib.sha256((invocation + raw_id).encode()).hexdigest()[:24]
                        kind = "tool_call_started" if tool["type"] == "tool_execution_start" else "tool_call_completed"
                        observed = writer.emit(kind, {"call_id": call_id, "tool_name": name, "pi_record": tool,
                            "capture_policy": "observed from completed Pi stdout; source execution time unavailable"},
                            worker_id=row["worker_id"], parent=tools.get(call_id, event["event_id"]))
                        if kind == "tool_call_started":
                            tools[call_id] = observed["event_id"]
        elif row["kind"] == "api":
            if not 200 <= row["status_code"] < 300:
                return  # 原始失败响应保存在 observations artifact；不推断基础设施失效。
            path, request, response = row["path"], row["request"], row["response"]
            worker = request.get("worker")
            observed = {"observation_timestamp": row["timestamp"], "api_path": path}
            if path.endswith("/conclude"):
                fact, intent = response["fact"], response["intent"]
                writer.emit("fact_created", {"fact_id": fact["id"], **observed}, worker_id=worker,
                            facts=[fact["id"]], **common)
                writer.emit("intent_completed", {"intent_id": intent["id"], **observed}, worker_id=worker,
                            intents=[intent["id"]], facts=[fact["id"]], **common)
            elif path.endswith("/intents") or path.endswith("/complete"):
                writer.emit("intent_created", {"intent_id": response["id"], **observed}, worker_id=worker,
                            intents=[response["id"]], **common)
                if path.endswith("/complete"):
                    writer.emit("intent_completed", {"intent_id": response["id"], **observed}, worker_id=worker,
                                intents=[response["id"]], facts=["goal"], **common)
            elif "/intents/" in path and path.endswith("/heartbeat"):
                key = response["id"], worker
                if key not in self.claimed:
                    self.claimed.add(key)
                    writer.emit("intent_claimed", {"intent_id": response["id"], **observed}, worker_id=worker,
                                intents=[response["id"]], **common)
            elif "/intents/" in path and path.endswith("/release"):
                key = response["id"], worker
                if key in self.claimed:
                    self.claimed.remove(key)
                    writer.emit("intent_abandoned", {"intent_id": response["id"], **observed}, worker_id=worker,
                                intents=[response["id"]], **common)
        elif row["kind"] == "capture_error":
            writer.emit("runtime_error", {"category": "protocol_failure", "message": row["message"],
                                          "retryable": False}, **common)
        elif row["kind"] == "graph_file":
            if not isinstance(row["path"], str) or type(row["created_directory"]) is not bool:
                raise ValueError("无效 graph_file 记录")


def load_dispatch(spec, *args, **kwargs):
    from experiments.round4 import apply_recovery
    from experiments.round5 import apply_ledger
    return apply_ledger(spec, apply_recovery(spec, spec.dispatch_config(*args, **kwargs)))


def dispatched_prompt_group(spec) -> str:
    """load_dispatch 写进 runtime.prompt_group 的组。"""
    return load_dispatch(spec, "http://unused", Path("."))["runtime"]["prompt_group"]


# 渲染后的提示（含台账正文和 Turn 指令）在代理请求里，不另算一套哈希。
RENDERED_REQUESTS = "artifacts/proxy/*-request.json"


def template_identity(group: str, *, root=None) -> dict:
    """静态模板身份：每个模板名对 load_prompt 最终读到的文件字节。"""
    from cairn.dispatcher.config import DEFAULT_PROMPT_REQUIRED_TOKENS, PROMPT_REQUIRED_TOKENS_BY_GROUP
    from cairn.dispatcher.prompting import resolve_prompt_file

    names = tuple(PROMPT_REQUIRED_TOKENS_BY_GROUP.get(group, DEFAULT_PROMPT_REQUIRED_TOKENS))
    hashes = {}
    sources = {}
    for name in names:
        path, source = resolve_prompt_file(group, name, root=root)
        hashes[name] = hashlib.sha256(path.read_bytes()).hexdigest()
        sources[name] = source
    return {"hashes": hashes, "template_sources": sources}


def prompt_record(spec) -> dict:
    group = dispatched_prompt_group(spec)
    return {
        "prompt_group": group,
        **template_identity(group),
        "rendered_requests": RENDERED_REQUESTS,
    }


def ledger_manifest_block(spec, file_run, scratch):
    """round5 B1 的台账观测块：三层观测中的接收与使用层（收益层在分析期）。"""
    if file_run is None or not getattr(file_run, "ledger_path", None):
        return None
    from experiments.round5 import ledger_settings

    settings = ledger_settings(spec)
    observations = []
    observations_path = scratch / "ledger-observations.jsonl"
    if observations_path.is_file():
        observations = [json.loads(line) for line in observations_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    totals, peaks, sessions = {}, {}, set()
    injections = 0
    judgments = []
    for event in observations:
        kind = event.get("kind")
        if kind == "injection":
            injections += 1
        elif kind == "closure_judgment":
            judgments.append(event)
        elif kind == "watch_delta":
            sessions.add(event.get("session_id"))
            for key, value in event.items():
                if key in ("kind", "session_id") or not isinstance(value, (int, float)):
                    continue
                if key in ("ledger_bytes_last", "ledger_bytes_max"):
                    peaks[key] = max(peaks.get(key, 0), value)
                else:
                    totals[key] = totals.get(key, 0) + value
    return {
        "archived": getattr(file_run, "ledger_archived", None),
        "injection_count": injections,
        "observation_events": len(observations),
        "observed_sessions": len(sessions),
        "settings": settings,
        "watch_totals": totals,
        "watch_bytes_peak": max(peaks.values()) if peaks else 0,
        "closures": archived_closure_outcomes(scratch),
        "closure_judgments": judgment_attempts(judgments),
    }


def archived_closure_outcomes(scratch):
    """独立义务口径：按唯一 closure_id 从归档台账原文统计结果。

    与 watch 的裁定尝试次数分开报告，两者求和方式不同，不能互相替代。
    """
    path = scratch.parent / "artifacts" / "hypothesis-ledger.json"
    if not path.is_file():
        return None
    from cairn.dispatcher.ledger.v4lite import closure_outcomes
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(document, dict):
        return None
    try:
        return closure_outcomes(document)
    except Exception:
        return None


def judgment_attempts(judgments) -> dict:
    """裁定尝试口径：一次裁定一条记录，同一 closure_id 可以被裁定多次。"""
    by_closure: dict[str, int] = {}
    complete = incomplete = rejected = 0
    sessions = set()
    for event in judgments:
        closure_id = event.get("closure_id")
        if isinstance(closure_id, str):
            by_closure[closure_id] = by_closure.get(closure_id, 0) + 1
        if event.get("complete"):
            complete += 1
        else:
            incomplete += 1
        if event.get("write_rejected"):
            rejected += 1
        sessions.add(event.get("session_id"))
    return {
        "attempts": len(judgments),
        "complete_judgments": complete,
        "incomplete_judgments": incomplete,
        "distinct_closures": len(by_closure),
        "attempts_by_closure": dict(sorted(by_closure.items())),
        "write_rejected": rejected,
        "judging_sessions": len(sessions - {None}),
    }


def manifest(spec, identity, runtime, run_id, started, finished, interrupted, kill=None, ledger=None):
    file_task = spec.task.get("kind") in FILE_KINDS
    prompts = prompt_record(spec)
    uv_path = shutil.which("uv")
    uv_version = subprocess.check_output([uv_path, "--version"], text=True).strip() if uv_path else "unavailable"
    value = {"schema_version": "2.0", "run_id": run_id, "experiment_id": "runner-c34-files" if file_task else "runner-ab-mock",
            "run_state": "interrupted" if interrupted else "finished",
            "task": {"task_id": spec.task["task_id"], "task_hash": spec.task_hash,
                     "challenge_version": spec.task["challenge_version"]},
            "system": {key: spec.system[key] for key in ("system_version", "baseline_id", "contract_version")}
                      | {"git_commit": identity["git_commit"],
                         # git_commit 单独不能标识实际运行的代码：同一 commit 的 dirty
                         # 工作树可以跑出不同的 dispatcher 行为。工作树指纹才是标识。
                         "source_tree_sha256": identity["source_tree_sha256"],
                         "source_dirty": identity["dirty"]},
            "model": {key: spec.model[key] for key in ("provider", "model_id", "model_version", "parameters", "endpoint_type", "provider_supports_seed")},
            "workers": {"count": spec.workers, "configuration": [
                {"name": f"pi-{i:03d}" if file_task else f"mock-{i:03d}", "type": "pi" if file_task else "mock", "task_types": ["bootstrap", "reason", "explore"],
                 "priority": 0, "max_running": 1, "cli_version": "0.73.0" if file_task else "builtin-0.2.1", "session_mode": "seed-session"}
                for i in range(1, spec.workers + 1)]},
            "prompts": prompts,
            "environment": {"execution_mode": "local", "os": runtime["platform"],
                            "python_version": runtime["python"], "uv_version": uv_version,
                            "container_digests": {}, "network_mode": "host; server bound to loopback",
                            "capabilities": [], "tool_permissions": ["synthetic-python-process"],
                            "public_environment": {"PROVIDER_MODE": "mock"},
                            "cleanup_policy": "external-run-finalizer-v1; TERM 5s; KILL 10s; keep evidence"},
            "budget": spec.budget, "timeouts": spec.system["timeouts"],
            "retry_policy": {"max_attempts": 1, "backoff": "none"},
            "evaluator_version": "flag-exact-v1" if file_task else VERSION, "random_seed": spec.seed,
            "started_at": started, "finished_at": finished,
            "instrumentation": {"version": "runner-c34-v1" if file_task else "runner-ab-v1", "overhead_capture": True}}
    if kill is not None:
        value["kill"] = kill
    if ledger is not None:
        value["hypothesis_ledger"] = ledger
    if file_task:
        service = spec.task.get("service")
        value["environment"].update(execution_mode="container",
            container_digests={"worker": spec.system["worker_image"].split("@")[1]},
            network_mode=("run-owned internal challenge network; worker joins per-run compose services; run-owned Unix model socket"
                          if service else
                          "none; run-owned Unix model socket" if "network_policy" in spec.system
                          else "worker internal-only; private model gateway egress"),
            tool_permissions=["pi-container-tools"],
            public_environment={"PROVIDER_MODE": spec.model["provider"]},
            cleanup_policy="owned-container-network-volume-finalizer-v1; external-process-scope-v1")
    return value


def _shutdown(process):
    if process is None:
        return {"started": False, "forced": False}
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            return {"started": True, "forced": True, "pid": process.pid}
    return {"started": True, "forced": False, "pid": process.pid, "returncode": process.returncode}


def stop_active_project(api, graph):
    if graph["project"]["status"] != "active":
        return graph
    project_id = graph["project"]["id"]
    try:
        api("PUT", f"/projects/{project_id}/status", {"status": "stopped"})
    except urllib.error.HTTPError as exc:
        # 完成与预算截止可能竞争；只接受真实 completed 引起的 409。
        if exc.code != 409:
            raise
        latest = api("GET", f"/projects/{project_id}")
        if latest["project"]["status"] != "completed":
            raise
        return latest
    return graph


def run(spec: RunSpec, output: Path | None = None, *, allow_real_provider=False, reference_unobserved=False, deepseek_fault=None, runtime_root=None, archive_mode="background") -> dict:
    if archive_mode not in {"background", "deferred", "inline"}:
        raise ValueError("archive_mode 必须为 background/deferred/inline")
    if reference_unobserved and (spec.system.get("network_policy") != "offline-ipc-v1" or not spec.task["task_id"].startswith("fixture:")):
        raise RunFailure("provider_failure", "reference 对照只允许全离线人工任务")
    if spec.task.get("kind") in FILE_KINDS and spec.model["provider"] != "local-fixture" and not allow_real_provider:
        raise RunFailure("provider_failure", "真实 Provider 运行留到 C5；需显式 --allow-real-provider")
    interrupt_pending = False
    def interrupt(_signum, _frame):
        # 不能在 fsync/index/list 更新之间抛异常；在监督循环的检查点开始收尾。
        nonlocal interrupt_pending
        interrupt_pending = True

    handlers = {sig: signal.signal(sig, interrupt) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        return _run(spec, output, allow_real_provider=allow_real_provider,
                    interrupt_requested=lambda: interrupt_pending, reference_unobserved=reference_unobserved, deepseek_fault=deepseek_fault,
                    runtime_root=runtime_root, archive_mode=archive_mode)
    finally:
        for sig, handler in handlers.items():
            signal.signal(sig, handler)


def _run(spec: RunSpec, output: Path | None = None, *, allow_real_provider=False,
         interrupt_requested=lambda: False, reference_unobserved=False, deepseek_fault=None, runtime_root=None, archive_mode="background") -> dict:
    file_task = spec.task.get("kind") in FILE_KINDS
    evaluator_version = "flag-exact-v1" if file_task else VERSION
    file_run = None
    runtime = runtime_preflight()
    from cairn.dispatcher.config import DispatchConfig, validate_prompt_resources
    preflight = load_dispatch(spec, "http://127.0.0.1:1", Path("/tmp/preflight-only"))
    DispatchConfig.model_validate(preflight)
    validate_prompt_resources(spec.system["prompt_group"])
    validate_prompt_resources(preflight["runtime"]["prompt_group"])
    identity, source_bytes = source_identity()
    run_id = f"run-{time.strftime('%Y%m%d', time.gmtime())}-{uuid.uuid4().hex[:12]}"
    from experiments.runtime.storage import RunStorage, archive_finalized, start_archive, background_archive_identities
    from experiments.runtime.lifecycle import RunLifecycle
    archive_target = output or ROOT / "runs" / run_id
    if archive_target.exists() or archive_target.is_symlink():
        raise FileExistsError(f"归档目标已存在，不能复用: {archive_target}")
    archive_target = archive_target.resolve()
    storage = RunStorage(runtime_root)
    output = storage.create(run_id, archive_target)
    lifecycle = RunLifecycle(storage.root, run_id)
    scratch = output / "_runtime"
    scratch.mkdir(mode=0o700)
    writer = RunWriter(output, run_id, spec.task["task_id"])
    started = utc_now()
    writer.emit("run_started", {"system_version": spec.system["system_version"]})
    writer.artifact("resolved-spec.json", canonical_bytes(spec.to_dict()))
    if deepseek_fault:
        if deepseek_fault not in {"before-send","timeout","client-disconnect","worker-exit","lease-lost","cli-retry"}:
            raise ValueError("未知人工故障 profile")
        writer.artifact("fault-profile.json", canonical_bytes({"name":deepseek_fault,"boundary":"owned research-side connection/relay/lifecycle only","provider_fault_injected":False}))
    identity["run_id"] = run_id
    writer.artifact("source-identity.json", canonical_bytes(identity))
    if identity["dirty"]:
        # dirty run 的代码身份不能只靠指纹：把实际使用的源码字节留在 run 里。
        # 崩溃或中断的运行也要能复盘代码，所以快照在 dispatcher 启动前就写。
        writer.artifact("source-snapshot.tar.gz", source_snapshot(source_bytes), media_type="application/gzip")
    writer.artifact("runtime-preflight.json", canonical_bytes(runtime))
    writer.artifact("observation-mode.json", canonical_bytes({"reference_unobserved": reference_unobserved,
        "scope": "original Cairn client/backend versus observer wrapper; same budget driver and owned offline backend"}))
    write_json_atomic(scratch / "resolved-spec.json", spec.to_dict())
    trace = TraceReader(scratch / "observations.jsonl", writer)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    processes, handles, scope = {}, [], None
    journal = watchdog = None
    graph, evidence_graph = None, None
    invalid, reason, interrupted = None, "project_completed_unverified", False
    budget_started_ns, deadline_ns, evidence_observed_ns = None, None, None
    acquisition = []
    cleanup = {}
    stage = "server"

    def api(method, path, body=None):
        request = urllib.request.Request(endpoint + path,
                                         data=canonical_bytes(body) if body is not None else None,
                                         headers={"Content-Type": "application/json"}, method=method)
        try:
            with opener.open(request, timeout=2) as response:
                return json.loads(response.read())
        except urllib.error.HTTPError:
            raise  # 保留协议状态码；包括 stop 与 completed 竞争的 409。
        except (urllib.error.URLError, ConnectionError, TimeoutError) as exc:
            if stage == "dispatcher":
                raise RunFailure("container_failure", f"本 run Server 无法访问：{exc}") from exc
            raise

    def spawn(role):
        log = (scratch / f"{role}.log").open("xb")
        handles.append(log)
        argv = [sys.executable, "-m", "experiments.runtime.entry", role, "--directory", str(scratch)]
        if journal:
            argv.extend(["--owner-pid", str(os.getpid())])
        if role == "dispatcher":
            argv.extend(["--seed", str(spec.seed)])
        env = child_environment()
        env["TMPDIR"] = str(scratch / "temp")
        (scratch / "temp").mkdir(exist_ok=True)
        if reference_unobserved:
            env["EXPERIMENT_REFERENCE_UNOBSERVED"] = "1"
        process = subprocess.Popen(argv, cwd=scratch, env=env, stdin=subprocess.DEVNULL,
                                   stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        processes[role] = process
        if journal:
            journal.append("process_created", {"role": role, "identity": __import__("experiments.runtime.process_scope", fromlist=["process_table"]).process_table()[process.pid]})
        return process

    try:
        scope = RunProcessScope(excluded_children=background_archive_identities())
        if spec.system.get("network_policy") in {"offline-ipc-v1", "deepseek-ipc-v1"}:
            from experiments.runtime.recovery import RecoveryJournal, RecoveryWatchdog
            journal = RecoveryJournal.create(run_id, output, spec.system["worker_image"])
            watchdog = RecoveryWatchdog(journal, scope)
            writer.artifact("recovery-owner.json", canonical_bytes({"version": "recovery-v1", "journal": str(journal.directory),
                "policy": "nonce-and-immutable-plan; gateway-lease-4s; independent-watchdog", "nonce_published": False}))
        server = spawn("server")
        ready_deadline = time.monotonic() + 20
        endpoint = None
        while True:
            if interrupt_requested():
                raise KeyboardInterrupt
            scope.sample()
            if server.poll() is not None:
                raise RunFailure("container_failure", "Server 启动失败，原始日志已保留")
            if (scratch / "server-ready.json").exists():
                port = json.loads((scratch / "server-ready.json").read_bytes())["port"]
                endpoint = f"http://127.0.0.1:{port}"
                try:
                    api("GET", "/settings")
                    break
                except OSError:
                    pass
            if time.monotonic() >= ready_deadline:
                raise RunFailure("timeout_infrastructure", "Server 健康检查超时")
            time.sleep(0.05)
        task = {**spec.task, "bootstrap_enabled": spec.task.get("bootstrap_enabled", spec.task.get("bootstrap", True)),
                "initial_intents": spec.task.get("initial_intents", [])}
        graph = prepare(task, api)
        evidence_graph = copy.deepcopy(graph)
        for fact in graph["facts"]:
            writer.emit("fact_created", {"fact_id": fact["id"], "source": "fixture-api"}, facts=[fact["id"]])
        for intent in graph["intents"]:
            writer.emit("intent_created", {"intent_id": intent["id"], "source": "fixture-api"}, intents=[intent["id"]])
        writer.artifact("initial-graph.json", canonical_bytes(graph))
        if file_task:
            from experiments.runtime.file_run import FileRun
            from experiments.round5 import ledger_settings as _ledger_settings
            stage = "file_prepare"
            _settings = _ledger_settings(spec)
            file_run = FileRun(spec, scratch, writer, run_id, allow_real_provider=allow_real_provider,
                               interrupt_requested=interrupt_requested, journal=journal, fault_profile=deepseek_fault,
                               ledger_path=_settings["path"] if _settings else None)
            file_run.prepare(graph["project"]["id"])
        config = load_dispatch(spec, endpoint, scratch / "workspaces",
            worker_tokens=file_run.tokens if file_run else None,
            network=file_run.sandbox.network_name if file_run else None)
        from cairn.dispatcher.config import DispatchConfig
        DispatchConfig.model_validate(config)
        write_json_atomic(scratch / "dispatch.json", config)
        writer.artifact("dispatch.json", file_run.safe(canonical_bytes(config)) if file_run else canonical_bytes(config), redacted=file_task)
        stage = "dispatcher"
        budget_started_ns = time.monotonic_ns()
        deadline_ns = budget_started_ns + spec.budget["wall_clock_seconds"] * 1_000_000_000
        if file_run:
            file_run.start(budget_started_ns, deadline_ns)
            trace.file_run = file_run
        dispatcher = spawn("dispatcher")
        while True:
            if interrupt_requested():
                raise KeyboardInterrupt
            scope.sample()
            trace.drain()
            if watchdog and watchdog.process.poll() is not None:
                raise RunFailure("container_failure", "独立恢复 watchdog 非预期退出")
            exhaustion = file_run.poll() if file_run else None
            if server.poll() is not None:
                raise RunFailure("container_failure", "Server 非预期退出")
            if dispatcher.poll() is not None:
                raise RunFailure("dispatcher_crash", "Dispatcher 非预期退出")
            now = time.monotonic_ns()
            if now >= deadline_ns:
                reason = "wall_budget_exhausted"
                writer.emit("budget_exhausted", {"budget_type": "wall_clock_seconds",
                            "limit": spec.budget["wall_clock_seconds"],
                            "observed": (now - budget_started_ns) / 1_000_000_000})
                break
            if exhaustion:
                if exhaustion.get("terminal") == "provider_stopped":
                    reason = "provider_failure"
                    writer.emit("provider_stopped", {
                        "category": "provider_failure",
                        "reason": exhaustion.get("budget_type") or "provider_failure",
                        "source": exhaustion.get("source", "audit_request_denied"),
                        "denied_worker_id": exhaustion.get("denied_worker_id"),
                    })
                else:
                    reason = exhaustion["budget_type"] + "_budget_exhausted"
                    writer.emit("budget_exhausted", exhaustion)
                break
            graph = api("GET", f"/projects/{graph['project']['id']}")
            observed_ns = time.monotonic_ns()
            # 截止后的响应只能进入最终快照，不进入 evaluator 的预算内证据。
            if observed_ns < deadline_ns:
                if file_run:
                    file_run.graph(graph)
                evidence_graph = copy.deepcopy(graph)
                evidence_observed_ns = observed_ns
                if graph["project"]["status"] != "active":
                    reason = "project_completed_unverified" if graph["project"]["status"] == "completed" else "project_stopped"
                    break
            time.sleep(min(0.05, max(0, (deadline_ns - time.monotonic_ns()) / 1_000_000_000)))
    except KeyboardInterrupt:
        interrupted, reason = True, "run_interrupted"
    except Exception as exc:
        invalid = getattr(exc, "category", None) or (
            "container_failure" if stage in ("server", "file_prepare") else "dispatcher_crash")
        reason = "runtime_failure"
        writer.emit("runtime_error", {"category": invalid, "message": str(exc), "retryable": False})
    finally:
        execution_ended_ns = time.monotonic_ns()
        finalization_started = time.perf_counter()
        execution_started_ns = budget_started_ns or execution_ended_ns
        execution_time = (execution_ended_ns - execution_started_ns) / 1e9
        execution_detail = {"state": "EXECUTION_COMPLETE", "termination_reason": reason,
                            "execution_time_ms": int(execution_time * 1000),
                            "execution_started_run_ms": max(0, (execution_started_ns - writer.origin_ns) // 1_000_000),
                            "execution_ended_run_ms": (execution_ended_ns - writer.origin_ns) // 1_000_000}
        try:
            writer.emit("execution_complete", execution_detail, source_ns=execution_ended_ns)
            lifecycle.transition("EXECUTION_COMPLETE", execution=execution_detail, timings={"execution_time": execution_time})
        except Exception as exc:
            invalid = invalid or "protocol_failure"
            acquisition.append({"operation": "execution_checkpoint", "error": str(exc)})
        # 已接到的中断触发收尾；后续信号不能打断证据发布与所有权清理。
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, signal.SIG_IGN)
        try:
            if file_run:
                if file_run.collector:
                    file_run.collector.cutoff_ns = min(deadline_ns, time.monotonic_ns())
                try:
                    file_run.stop()
                except Exception:
                    invalid = invalid or "protocol_failure"
            if graph is not None and endpoint:
                try:
                    graph = stop_active_project(api, graph)
                    # 给原有调度循环一次观察 stopped 并取消 Worker 的机会。
                    if processes.get("dispatcher") and processes["dispatcher"].poll() is None:
                        until = time.monotonic() + spec.system["interval"] + 0.2
                        while time.monotonic() < until:
                            if scope:
                                scope.sample()
                            trace.drain()
                            time.sleep(0.05)
                    graph = api("GET", f"/projects/{graph['project']['id']}")
                except Exception as exc:
                    acquisition.append({"operation": "final_graph", "error": str(exc)})
                    invalid = invalid or "protocol_failure"
            for role in ("dispatcher", "server"):
                try:
                    cleanup[role] = _shutdown(processes.get(role))
                except Exception as exc:
                    cleanup[role] = {"error": str(exc), "forced": True}
        finally:
            try:
                try:
                    cleanup["process_scope"] = scope.cleanup(term_seconds=5, kill_seconds=10) if scope else {
                        "passed": False, "remaining": [], "errors": ["scope 未创建"]}
                except Exception as exc:
                    cleanup["process_scope"] = {"passed": False, "remaining": [], "errors": [str(exc)]}
            finally:
                for process in processes.values():
                    if process.poll() is not None:
                        process.wait()
                for handle in handles:
                    handle.close()

    trace.drain(final=True)
    if file_run:
        cleanup["files"] = file_run.close()
        for item in cleanup["files"]["errors"]:
            invalid = invalid or item["category"]
            if not any(event["event_type"] == "runtime_error" and event["payload"]["category"] == item["category"]
                       for event in writer.events):
                writer.emit("runtime_error", {"category": item["category"], "message": "文件运行收尾审计失败：" + item["message"], "retryable": False})
        # 凭据仅暂存于未发布的 Dispatcher 配置；收尾后销毁秘密版本。
        path = scratch / "dispatch.json"
        if path.exists():
            write_json_atomic(path, json.loads(file_run.safe(path.read_bytes())))
        for role in processes:
            path = scratch / f"{role}.log"
            if path.exists():
                path.write_bytes(file_run.safe(path.read_bytes()))
    # 只清理本次实际记录的 Cairn prompt 路径，不遍历或删除其他 run 目录。
    cleanup["prompt_directories"] = []
    for row in trace.records:
        if row["kind"] != "graph_file":
            continue
        path = Path(row["path"])
        try:
            if row.get("location") == "container":
                writer.artifact(f"graphs/{path.parent.name}.yaml", row["content"].encode("utf-8"), media_type="application/yaml")
                cleanup["prompt_directories"].append({"path": row["path"], "passed": True, "scope": "owned-container"})
                continue
            resolved = path.resolve()
            if (resolved.parent.parent != Path("/tmp/cairn-prompts") or resolved.name != "graph.yaml"
                    or path.is_symlink() or path.parent.is_symlink()):
                raise ValueError("prompt 路径未通过所有权边界检查")
            if path.exists():
                writer.artifact(f"graphs/{path.parent.name}.yaml", path.read_bytes(), media_type="application/yaml")
                if row["created_directory"]:
                    path.unlink()
                    path.parent.rmdir()
            cleanup["prompt_directories"].append({"path": str(path.parent), "passed": True})
        except (OSError, ValueError) as exc:
            cleanup["prompt_directories"].append({"path": str(path.parent), "passed": False, "error": str(exc)})
    cleanup["passed"] = cleanup.get("files", {"passed": True})["passed"] and cleanup["process_scope"]["passed"] and all(
        row["passed"] for row in cleanup["prompt_directories"])
    if watchdog:
        try:
            if not cleanup["passed"]:
                from experiments.runtime.recovery import recover
                recover(journal.directory, reason="normal_cleanup_failure", allow_live_owner=True)
            cleanup["recovery_watchdog"] = watchdog.finish(cleanup_passed=cleanup["passed"])
        except Exception as exc:
            cleanup["recovery_watchdog"] = {"passed": False, "error": type(exc).__name__}
        cleanup["passed"] = cleanup["passed"] and cleanup["recovery_watchdog"]["passed"]
    if not cleanup["passed"]:
        invalid = invalid or "container_failure"
        writer.emit("runtime_error", {"category": "container_failure", "message": "run 资源未完全回收", "retryable": False})
    logs = b"".join((scratch / f"{role}.log").read_bytes() for role in processes)
    if ((scratch / "observations.failed").exists() or (scratch / "driver-commands.failed").exists() or b"EXPERIMENT_TRACE_FAILURE" in logs
            or trace.errors or any(row.get("kind") == "capture_error" for row in trace.records)):
        invalid = invalid or "protocol_failure"
        writer.emit("runtime_error", {"category": "protocol_failure", "message": "侧录失败，业务原始行为已保留", "retryable": False})
    after, _after_bytes = source_identity(capture_bytes=False)
    if after["source_tree_sha256"] != identity["source_tree_sha256"]:
        invalid = invalid or "protocol_failure"
        writer.emit("runtime_error", {"category": "protocol_failure", "message": "运行期间源码或配置字节变化", "retryable": False})
    after["run_id"] = run_id
    writer.artifact("source-identity-after.json", canonical_bytes(after))
    writer.artifact("cleanup.json", canonical_bytes(cleanup))
    for name in ("server.log", "dispatcher.log", "observations.jsonl", "driver-commands.jsonl", "cairn.db"):
        path = scratch / name
        if path.exists():
            writer.artifact(f"runtime/{name}", path.read_bytes(),
                            media_type="application/octet-stream" if name.endswith(".db") else "text/plain; charset=utf-8")
    snapshot_missing = graph is None
    if snapshot_missing:
        # run-v1 不支持 project=null，明确表示无 API 快照，而非伪造成功启动的 Project。
        graph = {"project": {"id": "unavailable", "title": "未取得 Project 快照", "status": "stopped",
                             "bootstrap_enabled": spec.task.get("bootstrap_enabled", True), "created_at": started},
                 "facts": [], "intents": [], "hints": []}
        acquisition.append({"operation": "snapshot", "error": "Project 尚未创建或无法取得"})
    writer.artifact("snapshot-acquisition.json", canonical_bytes(acquisition))
    writer.artifact("budget-evidence-graph.json", canonical_bytes(evidence_graph))
    try:
        evaluation = (file_run.collector.evaluate(file_run.answer) if file_run and file_run.collector else
                      {"accepted": False, "evaluator_version": evaluator_version}) if file_task else evaluate(spec.task, evidence_graph) if evidence_graph else {
            "accepted": False, "evidence_intent_ids": [], "evidence_fact_ids": [], "evaluator_version": VERSION}
    except Exception as exc:
        invalid = invalid or "evaluator_failure"
        writer.emit("runtime_error", {"category": "evaluator_failure", "message": str(exc), "retryable": False})
        evaluation = {"accepted": False, "evaluator_version": evaluator_version}
    evaluation.update(budget_started_ns=budget_started_ns, deadline_ns=deadline_ns,
                      evidence_observed_ns=evidence_observed_ns,
                      capture_limits=(["Provider usage 未知保持 null；取消保留预留", "未验收 V0 observed 等价性，非能力 baseline",
                                       "工具调用以 Pi 输出为原始证据；时间到答案 baseline-v1 仍为离线接受时间"] if file_task else ["mock 无模型或工具调用", "mock 子进程随机源不支持 seed",
                                      "worker 输出是原有 LocalProcess 返回的 UTF-8 文本，不声称是原始 pipe 字节",
                                      "时间到答案按 run-v1 为 evaluator 接受时间；预算资格由截止前快照判断"]),
                      overhead={"total_ms": (time.monotonic_ns() - writer.origin_ns) // 1_000_000,
                                "events_written": len(writer.events),
                                "central_write_wall_ms": writer.write_ns / 1_000_000,
                                "central_write_cpu_ms": writer.write_cpu_ns / 1_000_000,
                                "artifact_bytes": sum(item["size_bytes"] for item in writer.artifacts),
                                "scope": "截至评测前的中央事件/Artifact 写入；不含子进程侧录开销"})
    writer.artifact("evaluation.json", canonical_bytes(evaluation), kind="evaluator_output")
    accepted = None
    if evaluation["accepted"] and invalid is None:
        value_hash = evaluation["accepted_candidate"]["value_sha256"] if file_task else digest({"task": spec.task["task_id"], "facts": evaluation["evidence_fact_ids"]})
        accepted = {"submission_id": evaluation["accepted_candidate"]["submission_id"] if file_task else "submission-001", "value_sha256": value_hash, "accepted_at": utc_now()}
        for kind in (("flag_submitted", "flag_accepted") if file_task else ("flag_candidate", "flag_submitted", "flag_accepted")):
            writer.emit(kind, {"submission_id": accepted["submission_id"], "value_sha256": value_hash,
                               "evidence_source": "frozen-evidence" if file_task else "budget-evidence-graph",
                               "execution_elapsed_ms": max(0, ((evaluation["accepted_candidate"]["observed_ns"] if file_task else evidence_observed_ns) - budget_started_ns) // 1_000_000),
                               "evidence_run_monotonic_ms": max(0, ((evaluation["accepted_candidate"]["observed_ns"] if file_task else evidence_observed_ns) - writer.origin_ns) // 1_000_000)},
                        parent=evaluation["accepted_candidate"]["event_id"] if file_task else None,
                        artifacts=[evaluation["accepted_candidate"]["artifact_id"]] if file_task else [])
        if not interrupted and reason == "project_completed_unverified":
            reason = "accepted_result"
    finished = utc_now()
    result = {"schema_version": "2.0", "run_id": run_id,
              "status": "RUNTIME_INVALID" if invalid else "SOLVED" if accepted else "UNSOLVED",
              "validity": "INVALID" if invalid else "VALID", "termination_reason": reason,
              "accepted_submission": None if invalid else accepted, "runtime_invalid_reason": invalid,
              "evaluator_version": evaluator_version, "evaluated_at": finished}
    from experiments.protocol.validate import export_graph
    exported = export_graph(graph)
    snapshot = {"schema_version": "2.0", "run_id": run_id, "snapshot_id": "snapshot-final",
                "snapshot_type": "final", "captured_at": utc_now(), "last_event_sequence": len(writer.events),
                "source_schema": ("unavailable-no-api-snapshot" if snapshot_missing else
                                  "cairn-api-project-detail-v0.2.1-last-known" if acquisition else
                                  "cairn-api-project-detail-v0.2.1"),
                "project": {key: graph["project"][key] for key in ("id", "title", "status", "bootstrap_enabled", "created_at")},
                "facts": exported["facts"], "intents": exported["intents"], "hints": exported["hints"]}
    writer.emit("run_finished", {"termination_reason": reason})
    writer.close()
    write_json_atomic(output / "graph_snapshot.json", snapshot)
    write_json_atomic(output / "result.json", result)
    write_json_atomic(output / "metrics.json", writer.metrics(evaluator_version))
    from experiments.round4 import kill_manifest
    receipt_path = scratch / "kill-receipt.json"
    receipt = json.loads(receipt_path.read_bytes()) if receipt_path.is_file() else None
    written = manifest(
        spec, identity, runtime, run_id, started, finished, interrupted, kill_manifest(spec, receipt),
        ledger=ledger_manifest_block(spec, file_run, scratch))
    write_json_atomic(output / "manifest.json", written)
    final_drain_time = time.perf_counter() - finalization_started
    validation_started = time.perf_counter()
    from experiments.round4 import KillPolicyError, check_kill_policy, recovery_campaign
    try:
        validate_run(output, mode="fast")
        campaign = recovery_campaign(spec)
        if campaign is not None:
            recorded = written.get("kill") if isinstance(written, dict) else None
            policy = recorded.get("policy_version") if isinstance(recorded, dict) else None
            task = recorded.get("task") if isinstance(recorded, dict) else None
            check_kill_policy(campaign, policy, task)
        validation = {"protocol_valid": True, "errors": [], "mode": "fast", "artifact_hash_readback": False}
    except ProtocolValidationError as exc:
        validation = {"protocol_valid": False, "errors": exc.errors, "mode": "fast", "artifact_hash_readback": False}
    except KillPolicyError as exc:
        validation = {"protocol_valid": False, "errors": [str(exc)], "mode": "fast", "artifact_hash_readback": False}
    validation_time = time.perf_counter() - validation_started
    write_json_atomic(output / "validation.json", validation)
    timings = {"execution_time": execution_time,
               "final_drain_time": final_drain_time, "drain_time": final_drain_time,
               "validation_time": validation_time, "archive_time": None,
               "trace_finalization_time": time.perf_counter() - finalization_started,
               "total_finalization_time": None}
    write_json_atomic(output / "finalization.json", timings)
    write_json_atomic(output / "publication.json", {"published": validation["protocol_valid"], "published_at": utc_now(),
                      "publication_scope": "immutable ext4 trace; Windows archive has independent lifecycle"})
    archive = {"archive_complete": False, "archive_time": None, "error": "协议验证失败；活动证据保留"}
    if validation["protocol_valid"]:
        output = storage.finalize(output)
        timings["trace_finalization_time"] = time.perf_counter() - finalization_started
        lifecycle.transition("TRACE_FINALIZED", directory=str(output), timings=timings,
                             status=result["status"], protocol_valid=True)
        archive = {"archive_complete": False, "pending": True, "archive_time": None}
        if archive_mode != "deferred":
            try:
                archive = archive_finalized(output) if archive_mode == "inline" else start_archive(output)
            except (OSError, ValueError) as exc:
                archive = {"archive_complete": False, "pending": False, "archive_time": None, "error": str(exc)}
                lifecycle.transition("TRACE_FINALIZED", archive=archive)
        if archive_mode == "inline":
            timings = lifecycle.read()["timings"]
    else:
        lifecycle.transition("EXECUTION_COMPLETE", timings=timings, protocol_valid=False, validation_errors=validation["errors"])
    return {"run_id": run_id, "directory": str(output), **result, **validation,
            "cleanup_passed": cleanup["passed"], "archive": archive, "timings": timings,
            "lifecycle": lifecycle.read()["state"], "state_file": str(lifecycle.path)}
