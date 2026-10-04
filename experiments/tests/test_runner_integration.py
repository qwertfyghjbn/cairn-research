"""真实 Server/Dispatcher 子进程；人工 fixture，无模型 API 或 Docker。"""

import hashlib
import json
import os
from pathlib import Path
import random
import signal
import subprocess
import sys
import time

import pytest

from experiments.config import ROOT
from experiments.protocol.validate import validate_run

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="实际运行使用 Linux/WSL")


def command(output, task="mock:bootstrap", model="mock", workers=2, budget="20s"):
    return [sys.executable, "-m", "experiments.run", "--system", "cairn-mock-v1", "--task", task,
            "--model", model, "--workers", str(workers), "--budget", budget, "--seed", "42", "--output", str(output),
            "--runtime-root", str(output.parent / "runtime"), "--archive-mode", "inline"]


def check_output(output):
    validate_run(output)
    assert json.loads((output / "publication.json").read_bytes())["published"]
    cleanup = json.loads((output / "artifacts/cleanup.json").read_bytes())
    assert cleanup["passed"]
    assert cleanup["process_scope"]["remaining"] == []
    # PID 可能重用，因此复核 (pid,start_ticks)，不只检查 PID 存在。
    from experiments.runtime.process_scope import process_table
    table = process_table()
    for row in cleanup["process_scope"]["observed"]:
        assert row["pid"] not in table or table[row["pid"]]["start_ticks"] != row["start_ticks"]
    return json.loads((output / "result.json").read_bytes())


@pytest.mark.parametrize("task,workers,status", [("mock:bootstrap", 1, "SOLVED"),
                                                 ("mock:explore", 2, "SOLVED"),
                                                 ("mock:reject-completion", 4, "UNSOLVED")])
def test_real_mock_run(tmp_path, task, workers, status):
    output = tmp_path / "run"
    model = "mock-concurrent" if task == "mock:explore" else "mock"
    result = subprocess.run(command(output, task=task, workers=workers, model=model), cwd=ROOT,
                            capture_output=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    assert check_output(output)["status"] == status
    graph = json.loads((output / "graph_snapshot.json").read_bytes())
    assert graph["project"]["status"] == "completed"
    manifest = json.loads((output / "manifest.json").read_bytes())
    assert manifest["workers"]["count"] == workers
    raw = [json.loads(line) for line in (output / "_runtime/observations.jsonl").read_bytes().splitlines()]
    seed_row = next(row for row in raw if row["kind"] == "dispatcher_seed")
    expected = random.Random(42)
    assert seed_row["state_sha256"] == hashlib.sha256(repr(expected.getstate()).encode()).hexdigest()
    if task == "mock:explore":
        starts = {row["invocation"]: row for row in raw if row["kind"] == "worker_started" and row["phase"] == "explore_execute"}
        intervals = [(starts[row["invocation"]]["monotonic_ns"], row["monotonic_ns"], row["worker_id"])
                     for row in raw if row["kind"] == "worker_stopped" and row["invocation"] in starts]
        assert len(intervals) == 2
        assert intervals[0][2] != intervals[1][2]
        assert max(item[0] for item in intervals) < min(item[1] for item in intervals)


def test_wall_budget_cancels_slow_worker(tmp_path):
    output = tmp_path / "run"
    completed = subprocess.run(command(output, model="mock-slow", budget="12s"), cwd=ROOT,
                               capture_output=True, timeout=60)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    result = check_output(output)
    assert result["status"] == "UNSOLVED"
    assert result["termination_reason"] == "wall_budget_exhausted"
    assert json.loads((output / "graph_snapshot.json").read_bytes())["project"]["status"] == "stopped"
    events = [json.loads(line) for line in (output / "events.jsonl").read_bytes().splitlines()]
    assert any(row["event_type"] == "budget_exhausted" for row in events)
    assert any(row["event_type"] == "worker_started" for row in events)


def test_deferred_trace_allows_next_run_without_archive(tmp_path):
    first = tmp_path / "first"
    second = tmp_path / "second"
    summaries = []
    for output in (first, second):
        argv = command(output, task="mock:explore", model="mock-concurrent") + ["--archive-mode", "deferred"]
        completed = subprocess.run(argv, cwd=ROOT, capture_output=True, timeout=60)
        assert completed.returncode == 0, completed.stdout + completed.stderr
        summary = json.loads(completed.stdout)
        assert summary["lifecycle"] == "TRACE_FINALIZED"
        assert summary["archive"]["pending"]
        assert not output.exists()
        validate_run(summary["directory"])
        state = json.loads(Path(summary["state_file"]).read_bytes())
        assert state["state"] == "TRACE_FINALIZED"
        assert summary["status"] == "SOLVED"
        metrics = json.loads((Path(summary["directory"]) / "metrics.json").read_bytes())
        assert metrics["values"]["time_to_flag_ms"] <= summary["timings"]["execution_time"] * 1000
        summaries.append(summary)
    assert summaries[0]["run_id"] != summaries[1]["run_id"]


def test_failure_before_dispatcher_has_zero_execution_time(tmp_path, monkeypatch):
    from experiments.config import resolve_spec
    from experiments.runner import run
    original = subprocess.Popen
    class FailedServer:
        returncode = 1
        pid = 0  # 模拟未成功创建可用 Server；不向实际进程发信号。
        def poll(self):
            return 1
        def wait(self, *args, **kwargs):
            return 1
    def spawn(argv, *args, **kwargs):
        if "experiments.runtime.entry" in argv:
            return FailedServer()
        return original(argv, *args, **kwargs)
    monkeypatch.setattr(subprocess, "Popen", spawn)
    spec = resolve_spec("cairn-mock-v1", "mock:explore", "mock-concurrent", 2, "20s", 42)
    summary = run(spec, tmp_path / "archive", runtime_root=tmp_path / "runtime", archive_mode="deferred")
    assert summary["protocol_valid"] and summary["cleanup_passed"]
    assert summary["status"] == "RUNTIME_INVALID"
    assert summary["timings"]["execution_time"] == 0
    assert summary["lifecycle"] == "TRACE_FINALIZED"
    assert json.loads((Path(summary["directory"]) / "metrics.json").read_bytes())["values"]["time_to_flag_ms"] is None


def test_background_archive_does_not_block_reused_supervisor(tmp_path, monkeypatch):
    import fcntl
    from experiments.config import resolve_spec
    from experiments.runner import run
    from experiments.runtime import storage
    real_start = storage.start_archive
    held = []
    def blocked_archive(finalized):
        header = json.loads((finalized / "storage.json").read_bytes())
        lock = (Path(header["runtime_root"]) / "states" / (header["run_id"] + ".archive.lock")).open("a+b")
        fcntl.flock(lock, fcntl.LOCK_EX)
        held.append(lock)
        return real_start(finalized)
    spec = resolve_spec("cairn-mock-v1", "mock:explore", "mock-concurrent", 2, "20s", 42)
    summaries = []
    try:
        with monkeypatch.context() as patcher:
            patcher.setattr(storage, "start_archive", blocked_archive)
            first = run(spec, tmp_path / "first", runtime_root=tmp_path / "runtime")
        summaries.append(first)
        assert first["lifecycle"] == "TRACE_FINALIZED" and first["archive"]["pending"]
        assert storage.background_archive_identities()
        second = run(spec, tmp_path / "second", runtime_root=tmp_path / "runtime")
        summaries.append(second)
        assert second["protocol_valid"] and second["status"] == "SOLVED" and second["cleanup_passed"]
        assert json.loads(Path(first["state_file"]).read_bytes())["state"] == "TRACE_FINALIZED"
    finally:
        for lock in held:
            fcntl.flock(lock, fcntl.LOCK_UN)
            lock.close()
        deadline = time.monotonic() + 30
        for summary in summaries:
            while time.monotonic() < deadline:
                state = json.loads(Path(summary["state_file"]).read_bytes())
                if state["state"] == "ARCHIVE_COMPLETE":
                    break
                time.sleep(0.05)
            else:
                raise AssertionError(state)


@pytest.mark.parametrize("action,category", [("interrupt", None), ("dispatcher_crash", "dispatcher_crash"),
                                            ("server_crash", "container_failure"), ("trace_failure", "protocol_failure")])
def test_interruption_or_crash_preserves_run(tmp_path, action, category):
    output = tmp_path / "run"
    with subprocess.Popen(command(output, model="mock-slow"), cwd=ROOT, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE) as supervisor:
        try:
            ready = None
            deadline = time.monotonic() + 30
            while ready is None or not ready.exists():
                assert supervisor.poll() is None
                assert time.monotonic() < deadline
                roots = list((output.parent / "runtime/active-runs").glob("*"))
                ready = roots[0] / "_runtime/dispatcher-ready.json" if roots else None
                time.sleep(0.05)
            active = ready.parent.parent
            if action == "interrupt":
                supervisor.send_signal(signal.SIGINT)
            elif action == "trace_failure":
                (active / "_runtime/observations.failed").touch()
                supervisor.send_signal(signal.SIGINT)
            else:
                role = "server" if action == "server_crash" else "dispatcher"
                pid = json.loads((active / f"_runtime/{role}-ready.json").read_bytes())["pid"]
                assert str(active).encode() in Path(f"/proc/{pid}/cmdline").read_bytes()
                os.kill(pid, signal.SIGKILL)
            stdout, stderr = supervisor.communicate(timeout=40)
        except BaseException:
            supervisor.send_signal(signal.SIGINT)
            supervisor.communicate(timeout=40)
            raise
    assert supervisor.returncode == (0 if category is None else 2), stdout + stderr
    result = check_output(output)
    assert result["status"] == ("UNSOLVED" if category is None else "RUNTIME_INVALID")
    assert result["runtime_invalid_reason"] == category
    if action == "interrupt":
        assert result["termination_reason"] == "run_interrupted"
        assert json.loads((output / "manifest.json").read_bytes())["run_state"] == "interrupted"


@pytest.mark.parametrize("open_intents,outcome", [([], "complete"), ([{"id": "i001"}], "noop")])
def test_mock_reason_has_legal_outcome_before_rules(open_intents, outcome, tmp_path):
    from cairn.dispatcher.config import DispatchConfig
    from cairn.dispatcher.workers.adapters.mock import MockDriver
    from experiments.config import resolve_spec
    spec = resolve_spec("cairn-mock-v1", "mock:explore", "mock", 1, "20s", 42)
    config = DispatchConfig.model_validate(spec.dispatch_config("http://127.0.0.1:1", tmp_path))
    prompt = json.dumps({"phase": "reason", "fact_ids": ["origin", "f001"],
                         "open_intents": open_intents, "max_intents": 2})
    completed = subprocess.run(MockDriver._argv(config.workers[0], prompt), capture_output=True, timeout=5)
    assert completed.returncode == 0, completed.stderr
    data = json.loads(completed.stdout)["data"]
    assert ("complete" in data) if outcome == "complete" else (data == {})
