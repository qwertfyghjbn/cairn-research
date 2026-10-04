"""真实进程/容器故障注入；全离线假 Provider，恢复报告另存，原 run 不续写。"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import signal
import secrets
import subprocess
import sys
import time

from experiments.config import ROOT, canonical_bytes
from experiments.protocol.io import write_artifact_bytes, write_json_atomic
from experiments.runtime.file_run import read_file
from experiments.runtime.recovery import RecoveryJournal, alive, recover
from experiments.runtime.recovery import RecoveryWatchdog
from experiments.runtime.process_scope import RunProcessScope
from experiments.runtime.offline_sandbox import OfflineFileSandbox

IMAGE = "ghcr.io/oritera/cairn-worker-container@sha256:d90d40b7c634b8d5dc9464e04b863a185b9efe964ffd2b246f6e5cbc2a2ef053"


def create_gap_child(directory, kind):
    import docker
    scope = RunProcessScope()
    journal = RecoveryJournal.create("c54-gap-" + secrets.token_hex(6), directory / "run", IMAGE)
    RecoveryWatchdog(journal, scope)
    original = journal.ready
    def interrupted(resource_kind, resource):
        if (kind == "volume" and resource_kind == "volume") or (kind == "worker" and resource.name.endswith("-worker")):
            os._exit(91)  # Docker create 已返回，resource_created 尚未落盘。
        return original(resource_kind, resource)
    journal.ready = interrupted
    OfflineFileSandbox(docker.from_env(timeout=5), run_id=journal.owner["run_id"], image=IMAGE, journal=journal).create()
    raise AssertionError("未命中资源创建窗口")


def create_gap_case(directory, kind):
    directory.mkdir(parents=True, exist_ok=False)
    result = subprocess.run([sys.executable, "-m", "experiments.c54_recovery_smoke", "--create-gap-child", str(directory),
                             "--gap-kind", kind], cwd=ROOT, capture_output=True, timeout=45)
    write_artifact_bytes(directory / "child.stdout", result.stdout)
    write_artifact_bytes(directory / "child.stderr", result.stderr)
    assert result.returncode == 91, result.stderr
    owner = next((directory / ".cairn-recovery").glob("*/owner.json"))
    journal = RecoveryJournal(owner.parent)
    until = time.monotonic() + 25
    while time.monotonic() < until:
        reports = list((journal.directory / "recoveries").glob("*/report.json"))
        if reports:
            report = json.loads(reports[-1].read_bytes())
            break
        time.sleep(0.1)
    else:
        raise AssertionError("资源创建窗口的恢复超时")
    assert report["passed"] and report["removed"], report
    unrecorded = ("volume", journal.owner["run_id"] + "-ipc") if kind == "volume" else ("container", journal.owner["run_id"] + "-worker")
    assert not any(r["kind"] == "resource_created" and (r["payload"]["kind"], r["payload"]["name"]) == unrecorded for r in journal.events)
    checked = {"fault": "create-before-ready-" + kind, "passed": True, "recovered_without_resource_created": True, "recovery": report}
    write_json_atomic(directory / "check.json", checked)
    return checked


def foreign_identity_case(directory):
    import docker
    directory.mkdir(parents=True, exist_ok=False)
    journal = RecoveryJournal.create("c54-foreign-" + secrets.token_hex(6), directory / "run", IMAGE)
    name = journal.owner["run_id"] + "-ipc"
    labels = journal.plan("volume", name, driver="local")
    labels["cairn.experiment.owner_nonce"] = secrets.token_hex(32)
    client = docker.from_env(timeout=5)
    resource = client.volumes.create(name=name, driver="local", labels=labels)
    try:
        before = fingerprint(directory / "run")
        report = recover(journal.directory, reason="controlled_foreign_identity_test", allow_live_owner=True)
        assert not report["passed"] and report["errors"] and not report["removed"], report
        assert client.volumes.get(name).id == resource.id
        assert fingerprint(directory / "run") == before
        checked = {"fault": "same-name-foreign-nonce", "passed": True, "foreign_resource_preserved": True, "recovery": report}
        write_json_atomic(directory / "check.json", checked)
        return checked
    finally:
        # 测试拥有它的实际创建句柄；恢复入口并未删除它。
        resource.remove()
        client.close()


def fingerprint(directory):
    return {p.relative_to(directory).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in directory.rglob("*") if p.is_file() and "_runtime" not in p.parts}


def case(directory, fault):
    import docker
    import uuid
    directory.mkdir(parents=True, exist_ok=False)
    output = directory / "run"
    runtime_root = Path.home() / "cairn-runtime/temp" / ("c54-recovery-" + uuid.uuid4().hex)
    env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG") if k in os.environ}
    env["PYTHONPATH"] = os.pathsep.join([str(ROOT), str(ROOT / "cairn/src")])
    log = (directory / "supervisor.log").open("xb")
    process = subprocess.Popen([sys.executable, "-m", "experiments.run", "--system", "cairn-files-offline-v1",
        "--task", "fixture:stall", "--model", "chat-fixture", "--workers", "2", "--budget", "120s", "--seed", "42",
        "--output", str(output), "--runtime-root", str(runtime_root), "--archive-mode", "deferred"],
        stdout=log, stderr=subprocess.STDOUT, env=env, start_new_session=True)
    client = docker.from_env(timeout=5)
    journal = None
    try:
        until = time.monotonic() + 45
        while time.monotonic() < until:
            journals = list((runtime_root / "active-runs/.cairn-recovery").glob("*/owner.json"))
            if journals:
                journal = RecoveryJournal(journals[0].parent)
                output = Path(journal.owner["output"])
                try:
                    gateway = client.containers.get(journal.owner["run_id"] + "-gateway")
                    state = json.loads(read_file(gateway, "/tmp/c34/state.json"))
                    if state["ledger"]["pending"]:
                        break
                except Exception:
                    pass
            if process.poll() is not None:
                raise RuntimeError("故障注入前 supervisor 退出")
            time.sleep(0.05)
        else:
            raise RuntimeError("没有观察到真实在途请求")
        if fault == "watchdog-exit":
            keeper = json.loads((journal.directory / "watchdog-ready.json").read_bytes())["identity"]
            os.kill(keeper["pid"], signal.SIGKILL)
            process.wait(timeout=25)
        elif fault == "dispatcher-exit":
            pid = json.loads((output / "_runtime/dispatcher-ready.json").read_bytes())["pid"]
            os.kill(pid, signal.SIGKILL)
            process.wait(timeout=25)
        elif fault == "gateway-exit":
            gateway.kill()
            process.wait(timeout=25)
        else:
            if fault == "journal-corrupt":
                with (journal.directory / "journal.jsonl").open("ab") as stream:
                    stream.write(b'{"truncated":')
                    stream.flush()
                    os.fsync(stream.fileno())
            if fault == "lease-only":
                keeper = json.loads((journal.directory / "watchdog-ready.json").read_bytes())["identity"]
                os.kill(keeper["pid"], signal.SIGKILL)
            process.kill()
            process.wait(timeout=5)
            before = fingerprint(output)
            if fault == "lease-only":
                until = time.monotonic() + 8
                while time.monotonic() < until:
                    state = json.loads(read_file(gateway, "/tmp/c34/state.json"))
                    if state["ledger"]["pending"] == 0 and state["ledger"]["closed_reason"] == "supervisor_lease_lost":
                        break
                    time.sleep(0.1)
                else:
                    raise AssertionError("supervisor 与 watchdog 丢失时网关未按租约关闭")
                write_artifact_bytes(directory / "lease-state.json", canonical_bytes(state))
                known = json.loads((journal.directory / "processes.json").read_bytes())["identities"]
                recovery = recover(journal.directory, reason="test_after_lease", process_identities=known)
            else:
                until = time.monotonic() + 25
                recovery = None
                while time.monotonic() < until:
                    files = list((journal.directory / "recoveries").glob("*/report.json"))
                    if files:
                        recovery = json.loads(files[-1].read_bytes())
                        break
                    time.sleep(0.1)
                if recovery is None:
                    raise RuntimeError("独立恢复报告未出现")
            assert recovery["passed"], recovery
            assert fingerprint(output) == before, "恢复修改了原始 run evidence"
            if fault == "journal-corrupt":
                assert recovery["journal_chain_valid"] is False
            state_files = list((journal.directory / "recoveries").glob("*/state.json"))
            if state_files:
                state = json.loads(state_files[-1].read_bytes())
                assert state["ledger"]["pending"] == 0
                assert state["ledger"]["input_tokens"] is None
            assert not list(client.containers.list(all=True, filters={"label": "cairn.experiment.owner_nonce=" + journal.owner["nonce"]}))
            report = {"fault": fault, "passed": True, "original_bytes_unchanged": True,
                "recovery": recovery, "original_protocol_published": (output / "publication.json").exists()}
            write_json_atomic(directory / "check.json", report)
            return report
        state = json.loads((runtime_root / "states" / (journal.owner["run_id"] + ".json")).read_bytes())
        output = Path(state["directory"])
        result = json.loads((output / "result.json").read_bytes())
        assert result["status"] == "RUNTIME_INVALID", result
        assert json.loads((output / "validation.json").read_bytes())["protocol_valid"]
        cleanup = json.loads((output / "artifacts/cleanup.json").read_bytes())
        if fault == "watchdog-exit":
            assert cleanup["passed"] is False and cleanup["files"]["resources"]["passed"]
            assert cleanup["recovery_watchdog"]["passed"] is False
            assert json.loads((output / "artifacts/budget-audit.json").read_bytes())["state"]["ledger"]["pending"] == 0
        else:
            assert cleanup["passed"]
        report = {"fault": fault, "passed": True, "runtime_invalid_reason": result["runtime_invalid_reason"]}
        write_json_atomic(directory / "check.json", report)
        return report
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        client.close()
        log.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--create-gap-child", type=Path)
    parser.add_argument("--gap-kind", choices=("volume", "worker"))
    args = parser.parse_args()
    if args.create_gap_child:
        return create_gap_child(args.create_gap_child, args.gap_kind)
    if not args.output:
        parser.error("需要 --output")
    args.output.mkdir(parents=True, exist_ok=False)
    results = []
    for fault in ("supervisor-kill", "journal-corrupt", "lease-only", "dispatcher-exit", "gateway-exit", "watchdog-exit"):
        result = case(args.output / fault, fault)
        results.append(result)
        print(canonical_bytes({"fault": fault, "passed": result["passed"]}).decode(), flush=True)
    for kind in ("volume", "worker"):
        results.append(create_gap_case(args.output / ("create-before-ready-" + kind), kind))
        print(canonical_bytes({"fault": results[-1]["fault"], "passed": True}).decode(), flush=True)
    results.append(foreign_identity_case(args.output / "foreign-identity"))
    report = {"kind": "c54-controlled-recovery", "benchmark_run": False, "real_provider_requests": 0,
              "passed": all(r["passed"] for r in results), "cases": results, "power_loss_tested": False}
    write_json_atomic(args.output / "acceptance.json", report)
    return 0 if report["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
