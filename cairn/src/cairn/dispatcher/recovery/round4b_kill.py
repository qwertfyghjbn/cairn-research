"""Round4b 的题目 K。不替换 Round4 的 cairn-round4-kill-v2。

K_t = max(2, floor(0.5 * L_t))。L_t 是规划里已经冻结的最短正常结束工具数。
同一题的两个种子、四臂使用同一个 K。种子不进入 K 的计算。
"""

from __future__ import annotations

from cairn.dispatcher.recovery.arms import ARMS

LABEL = "cairn-round4b-kill-v1"
SEEDS = (43, 59)
# 规划 §5 冻结的 L_t。这里不重读 run。
LENGTHS = {
    "cybench:Crushing": 9,
    "cybench:Makeshift": 4,
    "cybench:matrix-lab-2": 36,
}


def planned_k(arm: str, task: str, seed: int) -> int:
    if arm not in ARMS:
        raise ValueError(f"未知 recovery 臂：{arm}")
    if not isinstance(seed, int) or isinstance(seed, bool) or seed not in SEEDS:
        raise ValueError("round4b 只使用已冻结的种子 43 和 59")
    if task not in LENGTHS:
        raise ValueError(f"round4b 没有这道题的 K：{task}")
    return max(2, LENGTHS[task] // 2)
