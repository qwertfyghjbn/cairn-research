"""Kill 时刻是 (arm, task, seed) 的纯函数。

档位只由 task 与 seed 决定，arm 必须合法但不进入哈希。
同一 (task, seed) 在四臂上的比例因此相同，配对不被档位差开。
"""

from __future__ import annotations

import hashlib

from cairn.dispatcher.recovery.arms import ARMS

TIERS = (0.25, 0.50, 0.75)
LABEL = "cairn-round4-kill-v1"


def kill_fraction(arm: str, task: str, seed: int) -> float:
    if arm not in ARMS:
        raise ValueError(f"未知 recovery 臂：{arm}")
    if not isinstance(task, str) or not task or not isinstance(seed, int) or isinstance(seed, bool) or seed < 0:
        raise ValueError("task 与 seed 必须是非空任务名和非负整数")
    digest = hashlib.sha256(f"{LABEL}:{task}:{seed}".encode("utf-8")).digest()
    return TIERS[int.from_bytes(digest[:8], "big") % 3]


def kill_seconds(arm: str, task: str, seed: int, budget_wall_clock_seconds: float) -> float:
    if not isinstance(budget_wall_clock_seconds, (int, float)) or isinstance(budget_wall_clock_seconds, bool):
        raise ValueError("预算墙钟必须是正数")
    if budget_wall_clock_seconds <= 0:
        raise ValueError("预算墙钟必须是正数")
    return float(budget_wall_clock_seconds) * kill_fraction(arm, task, seed)
