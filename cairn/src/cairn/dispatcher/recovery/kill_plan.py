"""Kill 下标是 (task, seed) 的纯函数。

档位只由 task 与 seed 决定，arm 必须合法但不进入哈希。
同一 (task, seed) 在四臂上的 K 因此相同。
计数单位是整次 run 的合法 tool_execution_end，不看墙钟，也不看 flag。
"""

from __future__ import annotations

import hashlib

from cairn.dispatcher.recovery.arms import ARMS

TIERS = (16, 32, 48)
LABEL = "cairn-round4-kill-v2"
# Pilot 只验证注入机制，不占用主网格的三档。
PILOT_PLANNED_K = 2


def kill_index(arm: str, task: str, seed: int) -> int:
    if arm not in ARMS:
        raise ValueError(f"未知 recovery 臂：{arm}")
    if not isinstance(task, str) or not task or not isinstance(seed, int) or isinstance(seed, bool) or seed < 0:
        raise ValueError("task 与 seed 必须是非空任务名和非负整数")
    digest = hashlib.sha256(f"{LABEL}:{task}:{seed}".encode("utf-8")).digest()
    return TIERS[int.from_bytes(digest[:8], "big") % 3]
