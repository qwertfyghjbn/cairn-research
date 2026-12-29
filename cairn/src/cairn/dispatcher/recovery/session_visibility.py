"""Session 文件在进程退出后是否还在、字节是否没变。

目录由 PiDriver._session_dir 固定。recovery 不按臂删除这些文件。
"""

from __future__ import annotations

import hashlib
from pathlib import Path


def snapshot_files(directory: Path) -> dict[str, dict[str, int | str]]:
    rows: dict[str, dict[str, int | str]] = {}
    if not directory.exists():
        return rows
    for path in sorted(directory.rglob("*")):
        if not path.is_file():
            continue
        raw = path.read_bytes()
        rows[path.relative_to(directory).as_posix()] = {
            "sha256": hashlib.sha256(raw).hexdigest(),
            "size_bytes": len(raw),
        }
    return rows


def visibility_report(before: dict[str, dict[str, int | str]], after: dict[str, dict[str, int | str]]) -> dict:
    missing = sorted(set(before) - set(after))
    changed = sorted(path for path in before if path in after and before[path] != after[path])
    return {
        "bytes_unchanged": changed == [],
        "changed": changed,
        "files": after,
        "missing": missing,
        "present_after_exit": missing == [],
    }
