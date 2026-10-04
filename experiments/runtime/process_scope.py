"""专用 Linux run supervisor 的后代进程观测及结束后清理。

调用进程必须专用于串行运行实验：建立 scope 时只能有按身份显式豁免的归档子进程，
scope 存续期间创建的实验子进程都归本次 run。subreaper 接管退出父进程留下的孤儿，包括 setsid
后代；不靠进程名、环境变量或旧 PGID 猜测归属。不支持 Windows 或 Docker 资源。
"""

from __future__ import annotations

import ctypes
import os
import platform
from pathlib import Path
import signal
import sys
import time


def _pidfd_open(pid: int) -> int:
    if hasattr(os, "pidfd_open"):
        return os.pidfd_open(pid)
    if platform.machine() != "x86_64":
        raise RuntimeError("pidfd syscall fallback requires Linux x86_64")
    # 当前 WSL 的 Python/libc 未导出封装；编号来自本机 asm/unistd_64.h。
    libc = ctypes.CDLL(None, use_errno=True)
    fd = libc.syscall(ctypes.c_long(434), ctypes.c_int(pid), ctypes.c_uint(0))
    if fd < 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))
    return fd


def _pidfd_send_signal(fd: int, signum: int):
    if hasattr(signal, "pidfd_send_signal"):
        signal.pidfd_send_signal(fd, signum)
        return
    if platform.machine() != "x86_64":
        raise RuntimeError("pidfd syscall fallback requires Linux x86_64")
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.syscall(ctypes.c_long(424), ctypes.c_int(fd), ctypes.c_int(signum), ctypes.c_void_p(), ctypes.c_uint(0)) < 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def process_table() -> dict[int, dict]:
    records = {}
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            text = (entry / "stat").read_text()
            fields = text.rsplit(")", 1)[1].split()
            records[int(entry.name)] = {
                "pid": int(entry.name), "ppid": int(fields[1]), "pgid": int(fields[2]),
                "sid": int(fields[3]), "state": fields[0], "start_ticks": int(fields[19]),
                "comm": text.split("(", 1)[1].rsplit(")", 1)[0],
            }
        except (FileNotFoundError, ProcessLookupError, PermissionError, ValueError):
            continue
    return records


class RunProcessScope:
    def __init__(self, *, excluded_children=()):
        if sys.platform != "linux":
            raise RuntimeError("external process cleanup requires Linux with pidfd support")
        fd = _pidfd_open(os.getpid())
        os.close(fd)
        self.owner = os.getpid()
        table = process_table()
        excluded = set()
        for identity in excluded_children:
            row = table.get(identity["pid"])
            if row and row["start_ticks"] == identity["start_ticks"]:
                if row["ppid"] != self.owner:
                    raise RuntimeError("豁免进程必须是本 supervisor 的直接子进程")
                excluded.add((row["pid"], row["start_ticks"]))
        if any(row["ppid"] == self.owner and (row["pid"], row["start_ticks"]) not in excluded for row in table.values()):
            raise RuntimeError("run supervisor must start without existing children")
        self.libc = ctypes.CDLL(None, use_errno=True)
        previous = ctypes.c_int()
        if self.libc.prctl(37, ctypes.byref(previous), 0, 0, 0) != 0:
            raise OSError(ctypes.get_errno(), "PR_GET_CHILD_SUBREAPER failed")
        self.previous_subreaper = previous.value
        if self.libc.prctl(36, 1, 0, 0, 0) != 0:
            raise OSError(ctypes.get_errno(), "PR_SET_CHILD_SUBREAPER failed")
        self.known: dict[tuple[int, int], dict] = {}
        self.excluded = excluded
        self.finished = False

    def exclude_watchdog(self, pid):
        row = process_table().get(pid)
        if row is None or row["ppid"] != self.owner:
            raise RuntimeError("watchdog 必须是本 supervisor 的直接子进程")
        self.excluded.add((pid, row["start_ticks"]))

    def sample(self) -> list[dict]:
        """只观测，不发信号、不提前回收；PID 与启动时间共同标识进程。"""
        table = process_table()
        table = {pid: row for pid, row in table.items() if (pid, row["start_ticks"]) not in self.excluded}
        owned = {self.owner}
        owned.update(pid for (pid, ticks) in self.known if pid in table and table[pid]["start_ticks"] == ticks)
        while True:
            added = {pid for pid, row in table.items() if row["ppid"] in owned} - owned
            if not added:
                break
            owned.update(added)
        current = []
        for pid in sorted(owned - {self.owner}):
            row = table[pid]
            self.known[(pid, row["start_ticks"])] = row
            current.append(row)
        return current

    @staticmethod
    def _send(row: dict, signum: int) -> bool:
        try:
            fd = _pidfd_open(row["pid"])
        except ProcessLookupError:
            return False
        try:
            current = process_table().get(row["pid"])
            if current is None or current["start_ticks"] != row["start_ticks"] or current["state"] == "Z":
                return False
            _pidfd_send_signal(fd, signum)
            return True
        except ProcessLookupError:
            return False
        finally:
            os.close(fd)

    def _reap(self):
        for row in self.sample():
            if row["ppid"] == self.owner and row["state"] == "Z":
                try:
                    os.waitpid(row["pid"], os.WNOHANG)
                except ChildProcessError:
                    pass

    def cleanup(self, *, term_seconds: float = 5, kill_seconds: float = 10) -> dict:
        """仅在 run 结束后调用。固定宽限、记录信号并复核退出；可重复调用。"""
        if term_seconds < 0 or kill_seconds < 0:
            raise ValueError("cleanup grace must be nonnegative")
        began = time.monotonic()
        before = self.sample()
        signals = []
        errors = []
        for signum, grace in ((signal.SIGTERM, term_seconds), (signal.SIGKILL, kill_seconds)):
            sent = set()
            deadline = time.monotonic() + grace
            while True:
                self._reap()
                current = self.sample()
                if not current:
                    break
                for row in current:
                    identity = (row["pid"], row["start_ticks"])
                    if row["state"] != "Z" and identity not in sent:
                        try:
                            if self._send(row, signum):
                                signals.append({**row, "signal": signum.name,
                                                "elapsed_ms": round((time.monotonic() - began) * 1000)})
                        except OSError as exc:
                            errors.append({"pid": row["pid"], "error": str(exc)})
                        sent.add(identity)
                if time.monotonic() >= deadline:
                    break
                time.sleep(min(0.05, max(0, deadline - time.monotonic())))
        self._reap()
        remaining = self.sample()
        if not remaining and not self.finished:
            if self.libc.prctl(36, self.previous_subreaper, 0, 0, 0) != 0:
                errors.append({"error": "failed to restore subreaper state"})
            else:
                self.finished = True
        return {"policy": "external-run-finalizer-v1", "observed": list(self.known.values()), "before": before, "signals": signals,
                "remaining": remaining, "errors": errors, "passed": not remaining and not errors,
                "term_seconds": term_seconds, "kill_seconds": kill_seconds,
                "duration_ms": round((time.monotonic() - began) * 1000)}
