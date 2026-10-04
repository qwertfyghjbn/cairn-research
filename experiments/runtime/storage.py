"""活动证据只写 Linux 本地文件系统；完成目录独立归档，失败可重试。"""

from __future__ import annotations

import argparse
import ctypes
import errno
import json
import os
from pathlib import Path
import shutil
import sys
import subprocess
import threading
import time
import uuid

from experiments.protocol.io import write_json_atomic
from experiments.runtime.lifecycle import RunLifecycle, recover_lifecycle

_ARCHIVES = {}
_ARCHIVE_LOCK = threading.Lock()


def background_archive_identities():
    """仅本进程实际启动的归档子进程，可豁免下一 run 的资源清理。"""
    if sys.platform != "linux":
        return []
    from experiments.runtime.process_scope import process_table
    table = process_table()
    with _ARCHIVE_LOCK:
        return [row.copy() for pid, row in _ARCHIVES.items()
                if pid in table and table[pid]["start_ticks"] == row["start_ticks"]
                and table[pid]["ppid"] == os.getpid()]


def require_native_filesystem(path: Path) -> None:
    if sys.platform != "linux":
        raise RuntimeError("活动 run 需要 Linux/WSL 本地文件系统")
    resolved = path.resolve()
    mounts = []
    for row in Path("/proc/mounts").read_text().splitlines():
        fields = row.split()
        mount = Path(fields[1].replace("\\040", " "))
        if resolved.is_relative_to(mount):
            mounts.append((len(mount.parts), fields[2]))
    filesystem = max(mounts)[1]
    if filesystem not in {"ext4", "xfs", "btrfs"}:
        raise RuntimeError(f"runtime root 必须在本地持久文件系统，实际为 {filesystem}: {resolved}")


def rename_exclusive(source: Path, target: Path) -> None:
    """原子移动且拒绝覆盖，包含对方刚创建的空目录。"""
    if sys.platform == "linux":
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.renameat2(-100, os.fsencode(source), -100, os.fsencode(target), 1) != 0:
            code = ctypes.get_errno()
            if code not in {errno.EINVAL, errno.ENOTSUP, errno.ENOSYS}:
                raise OSError(code, os.strerror(code), str(target))
            # WSL drvfs/9p 不支持 RENAME_NOREPLACE。先独占保留空目标；
            # 普通 rename 只替换本次创建的空目录，从不复用既有目录。
            target.mkdir(exist_ok=False)
            reserved = target.stat()
            try:
                os.rename(source, target)
            except OSError:
                if target.stat().st_ino == reserved.st_ino:
                    target.rmdir()  # 只移除本次创建且仍为空的 reservation。
                raise
    else:
        os.rename(source, target)  # Windows rename 自身拒绝覆盖目录。


class RunStorage:
    def __init__(self, root: Path | None = None, *, check_filesystem=True):
        self.root = Path(root or os.environ.get("CAIRN_RUNTIME_ROOT", "~/cairn-runtime")).expanduser().resolve()
        if check_filesystem:
            require_native_filesystem(self.root)
        for name in ("active-runs", "finalized-runs", "temp", "states"):
            directory = self.root / name
            if directory.is_symlink():
                raise ValueError(f"runtime 子目录不得是符号链接: {directory}")
            directory.mkdir(parents=True, exist_ok=True)
            if check_filesystem:
                require_native_filesystem(directory)

    def create(self, run_id: str, archive_target: Path) -> Path:
        if Path(run_id).name != run_id or run_id in {".", ".."}:
            raise ValueError("非法 run_id")
        if archive_target.exists() or archive_target.is_symlink():
            raise FileExistsError(f"归档目录已存在: {archive_target}")
        output = self.root / "active-runs" / run_id
        if (self.root / "finalized-runs" / run_id).exists():
            raise FileExistsError(run_id)
        output.mkdir(exist_ok=False)
        write_json_atomic(output / "storage.json", {"version": "ext4-runtime-v1", "run_id": run_id,
                          "archive_target": str(archive_target.resolve()), "runtime_root": str(self.root)})
        RunLifecycle(self.root, run_id).transition("RUNNING", directory=str(output),
            archive_target=str(archive_target.resolve()), archive={"archive_complete": False, "pending": True})
        return output

    def finalize(self, active: Path) -> Path:
        if active.resolve().parent != self.root / "active-runs":
            raise ValueError("只能 finalize 本 runtime root 的 active run")
        finalized = self.root / "finalized-runs" / active.name
        rename_exclusive(active, finalized)
        return finalized


def archive_run(finalized: Path, target: Path | None = None) -> dict:
    """源目录不改写。失败的 staging 保留；再次调用使用新的 staging。"""
    started = time.perf_counter()
    finalized = finalized.resolve()
    storage = json.loads((finalized / "storage.json").read_bytes())
    if finalized.parent != Path(storage["runtime_root"]) / "finalized-runs":
        raise ValueError("只归档 finalized run")
    if not json.loads((finalized / "validation.json").read_bytes())["protocol_valid"]:
        raise ValueError("未通过协议验证")
    target = (target or Path(storage["archive_target"])).resolve()
    if target.is_relative_to(finalized) or finalized.is_relative_to(target):
        raise ValueError("归档目标不能与源目录重叠")
    receipt = {"run_id": storage["run_id"], "source": str(finalized), "target": str(target)}
    staging = target.with_name(target.name + ".partial-" + uuid.uuid4().hex)
    try:
        if target.exists() or target.is_symlink():
            raise FileExistsError(f"归档目录已存在: {target}")
        # 不跟随证据目录中的符号链接，避免复制边界之外的文件。
        for path in finalized.rglob("*"):
            if path.is_symlink():
                raise ValueError(f"证据目录不能包含符号链接: {path}")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(finalized, staging)
        for path in finalized.rglob("*"):
            if path.is_file() and (staging / path.relative_to(finalized)).stat().st_size != path.stat().st_size:
                raise OSError("归档大小复核失败")
        rename_exclusive(staging, target)
        receipt.update(archive_complete=True, error=None)
    except (OSError, ValueError) as exc:
        receipt.update(archive_complete=False, error=str(exc), staging=str(staging))
    receipt["archive_time"] = time.perf_counter() - started
    return receipt


def archive_finalized(finalized: Path, target: Path | None = None) -> dict:
    import fcntl
    storage = json.loads((finalized / "storage.json").read_bytes())
    lock_path = Path(storage["runtime_root"]) / "states" / (storage["run_id"] + ".archive.lock")
    with lock_path.open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _archive_finalized_locked(finalized, target)


def _archive_finalized_locked(finalized: Path, target: Path | None = None) -> dict:
    retry_started = time.perf_counter()
    lifecycle = recover_lifecycle(finalized)
    current = lifecycle.read()
    # 发布成功但 receipt 未写入时可以辨认本次复制，不重复执行实验。
    actual_target = (target or Path(current["archive_target"])).resolve()
    if actual_target.exists():
        try:
            original = json.loads((finalized / "storage.json").read_bytes())
            copied = json.loads((actual_target / "storage.json").read_bytes())
            checkpoint = json.loads((actual_target / "writer-finalized.json").read_bytes())
            if (copied == original and checkpoint == json.loads((finalized / "writer-finalized.json").read_bytes())
                    and all((actual_target / path.relative_to(finalized)).is_file()
                            and (actual_target / path.relative_to(finalized)).stat().st_size == path.stat().st_size
                            for path in finalized.rglob("*") if path.is_file())):
                receipt = {"run_id": original["run_id"], "source": str(finalized), "target": str(actual_target),
                           "archive_complete": True, "archive_time": None, "recovered_receipt": True, "error": None,
                           "archive_retry_time": time.perf_counter() - retry_started,
                           "timing_note": "原复制已发布但 receipt 丢失，历史复制耗时未知；不以 0 冒充"}
                if current.get("state") == "ARCHIVE_COMPLETE" and current.get("archive", {}).get("target") == str(actual_target):
                    return current["archive"]
                lifecycle.archive_receipt(receipt)
                return receipt
        except (OSError, ValueError, KeyError):
            pass
    receipt = archive_run(finalized, target)
    lifecycle.archive_receipt(receipt)
    return receipt


def start_archive(finalized: Path) -> dict:
    """归档在独立进程完成；run 返回时无需等待 Windows 文件复制。"""
    from experiments.config import ROOT
    storage = json.loads((finalized / "storage.json").read_bytes())
    log_path = Path(storage["runtime_root"]) / "temp" / (finalized.name + "-archive-" + uuid.uuid4().hex + ".log")
    env = {key: os.environ[key] for key in ("PATH", "HOME", "LANG") if key in os.environ}
    env.update(PYTHONPATH=str(ROOT), PYTHONDONTWRITEBYTECODE="1")
    with log_path.open("xb") as log:
        process = subprocess.Popen([sys.executable, "-m", "experiments.runtime.storage", str(finalized)],
            cwd=ROOT, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    if sys.platform == "linux":
        from experiments.runtime.process_scope import process_table
        row = process_table().get(process.pid)
        if row:
            with _ARCHIVE_LOCK:
                _ARCHIVES[process.pid] = row
    def reap():
        try:
            process.wait()
        finally:
            with _ARCHIVE_LOCK:
                _ARCHIVES.pop(process.pid, None)
    threading.Thread(target=reap, name="cairn-archive-reaper", daemon=True).start()
    return {"archive_complete": False, "pending": True, "pid": process.pid, "log": str(log_path), "archive_time": None}


def main():
    parser = argparse.ArgumentParser(description="从 ext4 已完成 run 重试归档，不重新执行实验")
    parser.add_argument("finalized", type=Path)
    parser.add_argument("--target", type=Path)
    args = parser.parse_args()
    value = archive_finalized(args.finalized, args.target)
    print(json.dumps(value, ensure_ascii=False))
    return 0 if value["archive_complete"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
