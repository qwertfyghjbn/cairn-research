"""C5 持久所有权与独立恢复。原 run 不续写；只清理 nonce+plan 验证过的资源。"""

import argparse
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import signal
import subprocess
import sys
import time

from experiments.config import ROOT, canonical_bytes
from experiments.protocol.io import append_jsonl, write_artifact_bytes, write_json_atomic
from experiments.runtime.process_scope import RunProcessScope, process_table

PREFIX = "cairn.experiment."


class RecoveryJournal:
    def __init__(self, directory):
        self.directory = Path(directory).resolve()
        rows = []
        for name in ("owner.json", "owner-backup.json"):
            try:
                raw = (self.directory / name).read_bytes()
                row = json.loads(raw)
                if (row["version"] != "recovery-v1" or row["component"] != "c5-offline"
                        or len(row["nonce"]) != 64 or not all(c in "0123456789abcdef" for c in row["nonce"])
                        or row["directory"] != str(self.directory)):
                    raise ValueError("owner 合同无效")
                rows.append(row)
            except (OSError, ValueError, KeyError, TypeError):
                pass
        if not rows or any(row != rows[0] for row in rows):
            raise ValueError("没有一致的可信 owner 副本；拒绝恢复")
        self.owner = rows[0]
        self.labels = {PREFIX + "run_id": self.owner["run_id"], PREFIX + "component": "c5-offline",
                       PREFIX + "owner_nonce": self.owner["nonce"]}
        self.sequence, self.previous = 0, "0" * 64
        self.events_valid = True
        self.events = []
        try:
            for raw in (self.directory / "journal.jsonl").read_bytes().splitlines():
                row = json.loads(raw)
                checksum = row.pop("sha256")
                if (row["sequence"] != self.sequence + 1 or row["previous"] != self.previous
                        or checksum != hashlib.sha256(canonical_bytes(row)).hexdigest()):
                    raise ValueError("journal 链损坏")
                self.sequence, self.previous = row["sequence"], checksum
                self.events.append(row)
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError):
            self.events_valid = False

    @classmethod
    def create(cls, run_id, output, image):
        directory = output.parent / ".cairn-recovery" / run_id
        directory.mkdir(parents=True, mode=0o700, exist_ok=False)
        os.chmod(directory, 0o700)
        (directory / "plans").mkdir(mode=0o700)
        row = process_table()[os.getpid()]
        owner = {"version": "recovery-v1", "component": "c5-offline", "nonce": secrets.token_hex(32),
                 "run_id": run_id, "output": str(output.resolve()), "directory": str(directory.resolve()),
                 "image": image, "owner_process": row, "boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip()}
        for name in ("owner.json", "owner-backup.json"):
            write_artifact_bytes(directory / name, canonical_bytes(owner))
            os.chmod(directory / name, 0o600)
        journal = cls(directory)
        journal.append("owner_created", {})
        return journal

    def append(self, kind, payload):
        if not self.events_valid:
            raise ValueError("拒绝续写损坏 journal")
        row = {"sequence": self.sequence + 1, "previous": self.previous, "kind": kind, "payload": payload}
        checksum = hashlib.sha256(canonical_bytes(row)).hexdigest()
        append_jsonl(self.directory / "journal.jsonl", {**row, "sha256": checksum})
        self.sequence, self.previous = row["sequence"], checksum

    def plan(self, kind, name, **contract):
        if kind not in ("container", "volume") or not name.startswith(self.owner["run_id"] + "-") or "/" in name:
            raise ValueError("非法资源计划")
        row = {"kind": kind, "name": name, "run_id": self.owner["run_id"], **contract}
        raw = canonical_bytes(row)
        path = self.directory / "plans" / (kind + "-" + name + ".json")
        write_artifact_bytes(path, raw)
        os.chmod(path, 0o600)
        sha = hashlib.sha256(raw).hexdigest()
        self.append("resource_planned", {"kind": kind, "name": name, "plan_sha256": sha})
        return {**self.labels, PREFIX + "plan_sha256": sha}

    def ready(self, kind, resource):
        self.append("resource_created", {"kind": kind, "id": resource.id, "name": resource.name})

    def terminal(self, *, cleanup_passed=True):
        self.append("supervisor_cleanup_finished", {"passed": cleanup_passed})
        write_artifact_bytes(self.directory / "terminal.json", canonical_bytes({"closed": True, "cleanup_passed": cleanup_passed}))


def alive(identity, *, boot_id=None):
    if boot_id is not None and Path("/proc/sys/kernel/random/boot_id").read_text().strip() != boot_id:
        return False
    row = process_table().get(identity["pid"])
    return row is not None and row["start_ticks"] == identity["start_ticks"] and row["state"] != "Z"


def recover(directory, *, reason="manual", process_identities=(), process_record_error=None, allow_live_owner=False):
    import docker
    from experiments.runtime.file_run import read_file, put_file
    journal = RecoveryJournal(directory)
    if alive(journal.owner["owner_process"], boot_id=journal.owner["boot_id"]) and not allow_live_owner:
        raise RuntimeError("supervisor 仍存活；拒绝并发恢复")
    report_dir = journal.directory / "recoveries" / (str(time.time_ns()) + "-" + secrets.token_hex(4))
    report_dir.mkdir(parents=True, exist_ok=False, mode=0o700)
    report = {"version": "recovery-v1", "reason": reason, "run_id": journal.owner["run_id"],
              "journal_chain_valid": journal.events_valid, "original_run_modified": False,
              "removed": [], "remaining": [], "errors": [], "process_signals": [], "passed": False}
    if process_record_error:
        report["errors"].append({"process_record": process_record_error, "message": "进程记录不可信；不发送信号，不声称全部进程已清理"})
    client = docker.from_env(timeout=3)
    verified = []
    try:
        for path in sorted((journal.directory / "plans").glob("*.json")):
            try:
                raw = path.read_bytes()
                plan = json.loads(raw)
                if (plan["kind"] not in ("container", "volume") or plan["run_id"] != journal.owner["run_id"]
                        or path.name != plan["kind"] + "-" + plan["name"] + ".json"):
                    raise ValueError("资源 plan 无效")
                collection = client.containers if plan["kind"] == "container" else client.volumes
                try:
                    resource = collection.get(plan["name"])
                except Exception as exc:
                    if getattr(exc, "status_code", None) == 404:
                        continue
                    raise
                resource.reload()
                attrs = resource.attrs
                labels = attrs.get("Config", {}).get("Labels", {}) if plan["kind"] == "container" else attrs.get("Labels", {})
                expected = {**journal.labels, PREFIX + "plan_sha256": hashlib.sha256(raw).hexdigest()}
                if any(labels.get(k) != v for k, v in expected.items()):
                    raise ValueError("资源 nonce/plan 身份不符；拒绝删除")
                if resource.name != plan["name"]:
                    raise ValueError("资源名称变化")
                created = [r["payload"]["id"] for r in journal.events if r["kind"] == "resource_created"
                           and r["payload"]["kind"] == plan["kind"] and r["payload"]["name"] == plan["name"]] if journal.events_valid else []
                if created and (len(created) != 1 or created[0] != resource.id):
                    raise ValueError("持久资源 ID 与实际资源不符")
                if plan["kind"] == "container":
                    if attrs["Image"] != plan["image_id"] or attrs["HostConfig"]["NetworkMode"] != "none":
                        raise ValueError("资源镜像或网络变化")
                    mounts = attrs.get("Mounts", [])
                    if (len(mounts) != 1 or mounts[0].get("Type") != "volume" or mounts[0].get("Name") != plan["volume"]
                            or mounts[0].get("Destination") != "/run/cairn-ipc" or mounts[0].get("RW") is not plan["rw"]):
                        raise ValueError("资源挂载变化")
                elif attrs.get("Driver") != "local" or attrs.get("Options"):
                    raise ValueError("volume 配置变化")
                verified.append((plan["kind"], resource))
            except Exception as exc:
                report["errors"].append({"plan": path.name, "error": type(exc).__name__, "message": str(exc)})
        # 先关闭模型入口；归档已脱敏审计，不导出可能含秘密的任意环境/日志。
        for kind, resource in verified:
            if kind == "container" and resource.name.endswith("-gateway") and resource.status == "running":
                try:
                    put_file(resource, "/tmp/c34/stop", b"")
                    until = time.monotonic() + 2
                    while time.monotonic() < until:
                        try:
                            read_file(resource, "/tmp/c34/finished.json")
                            break
                        except Exception:
                            time.sleep(0.05)
                    for name in ("state.json", "audit/requests.jsonl"):
                        try:
                            raw = read_file(resource, "/tmp/c34/" + name)
                            write_artifact_bytes(report_dir / name.replace("/", "-"), raw)
                        except Exception:
                            pass
                except Exception:
                    pass  # 初始化未完成或 Gateway 已退出，随后删除已验证的容器。
        for identity in process_identities:
            if (identity["pid"] != journal.owner["owner_process"]["pid"]
                    and journal.owner["boot_id"] == Path("/proc/sys/kernel/random/boot_id").read_text().strip()):
                for signum, seconds in ((signal.SIGTERM, 0.5), (signal.SIGKILL, 0.5)):
                    if not alive(identity):
                        break
                    if RunProcessScope._send(identity, signum):
                        report["process_signals"].append({"pid": identity["pid"], "start_ticks": identity["start_ticks"], "signal": signum.name})
                    until = time.monotonic() + seconds
                    while alive(identity) and time.monotonic() < until:
                        time.sleep(0.02)
        for kind, resource in sorted(verified, key=lambda item: item[0] == "volume"):
            try:
                resource.reload()
                labels = resource.attrs.get("Config", {}).get("Labels", {}) if kind == "container" else resource.attrs.get("Labels", {})
                if any(labels.get(k) != v for k, v in journal.labels.items()):
                    raise RuntimeError("删除前所有权变化")
                if kind == "container":
                    resource.remove(force=True, v=True)
                else:
                    resource.remove()
                report["removed"].append({"kind": kind, "id": resource.id})
            except Exception as exc:
                if getattr(exc, "status_code", None) != 404:
                    report["errors"].append({"resource": resource.id, "error": type(exc).__name__})
        filters = {"label": [k + "=" + v for k, v in journal.labels.items()]}
        for kind, collection in (("container", client.containers), ("volume", client.volumes)):
            resources = collection.list(all=True, filters=filters) if kind == "container" else collection.list(filters=filters)
            report["remaining"].extend({"kind": kind, "id": resource.id} for resource in resources)
        report["remaining_processes"] = [r for r in process_identities if alive(r)]
        report["passed"] = not report["errors"] and not report["remaining"] and not report["remaining_processes"]
    finally:
        client.close()
        write_json_atomic(report_dir / "report.json", report)
    return {**report, "report_directory": str(report_dir)}


class RecoveryWatchdog:
    def __init__(self, journal, scope):
        self.journal = journal
        log = (journal.directory / "watchdog.log").open("xb")
        environment = {k: os.environ[k] for k in ("PATH", "HOME", "LANG") if k in os.environ}
        environment["PYTHONPATH"] = str(ROOT)
        self.process = subprocess.Popen([sys.executable, "-m", "experiments.runtime.recovery", "watch",
            "--journal", str(journal.directory)], stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
            start_new_session=True, env=environment)
        log.close()
        scope.exclude_watchdog(self.process.pid)
        journal.append("watchdog_started", {"identity": process_table()[self.process.pid]})
        until = time.monotonic() + 5
        while not (journal.directory / "watchdog-ready.json").exists():
            if self.process.poll() is not None or time.monotonic() >= until:
                raise RuntimeError("独立 watchdog 未就绪")
            time.sleep(0.02)

    def finish(self, *, cleanup_passed=True):
        self.journal.terminal(cleanup_passed=cleanup_passed)
        self.process.wait(timeout=5)
        return {"passed": self.process.returncode == 0, "journal": str(self.journal.directory)}


def watch(directory):
    journal = RecoveryJournal(directory)
    owner = journal.owner["owner_process"]
    known = {}
    write_json_atomic(journal.directory / "watchdog-ready.json", {"identity": process_table()[os.getpid()]})
    while alive(owner, boot_id=journal.owner["boot_id"]):
        if (journal.directory / "terminal.json").exists():
            return 0
        table = process_table()
        owned = {owner["pid"]}
        while True:
            added = {pid for pid, row in table.items() if row["ppid"] in owned and pid != os.getpid()} - owned
            if not added:
                break
            owned |= added
        for pid in owned - {owner["pid"]}:
            known[(pid, table[pid]["start_ticks"])] = table[pid]
        process_record = {"boot_id": journal.owner["boot_id"], "identities": list(known.values())}
        signature = hmac.new(bytes.fromhex(journal.owner["nonce"]), canonical_bytes(process_record), hashlib.sha256).hexdigest()
        write_json_atomic(journal.directory / "processes.json", {**process_record, "hmac_sha256": signature})
        time.sleep(0.05)
    if (journal.directory / "terminal.json").exists():
        return 0
    report = recover(directory, reason="supervisor_lost", process_identities=list(known.values()))
    return 0 if report["passed"] else 2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("watch", "recover"))
    parser.add_argument("--journal", type=Path, required=True)
    args = parser.parse_args()
    if args.action == "watch":
        return watch(args.journal)
    journal = RecoveryJournal(args.journal)
    if (journal.directory / "watchdog-ready.json").exists():
        identity = json.loads((journal.directory / "watchdog-ready.json").read_bytes())["identity"]
        # 手动恢复不与活跃 watchdog 并发写入；需其退出后执行。
        if alive(identity):
            raise RuntimeError("watchdog 仍在运行；拒绝并发手动恢复")
    identities, process_record_error = [], None
    try:
        processes = json.loads((journal.directory / "processes.json").read_bytes())
        signature = processes.pop("hmac_sha256")
        if (hmac.compare_digest(signature, hmac.new(bytes.fromhex(journal.owner["nonce"]), canonical_bytes(processes), hashlib.sha256).hexdigest())
                and processes["boot_id"] == journal.owner["boot_id"]):
            identities = processes["identities"]
        else:
            process_record_error = "HMAC/boot 身份校验失败"
    except (OSError, ValueError, KeyError, TypeError) as exc:
        process_record_error = type(exc).__name__
    result = recover(args.journal, process_identities=identities, process_record_error=process_record_error)
    print(canonical_bytes(result).decode())
    return 0 if result["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
