"""阶段三验收推演：FailurePolicy 重放 w2-s42 的结局序列。

用真实 w2-s42 的时间线构造两种口径的任务结局序列，喂给 FailurePolicy，
对比修复前（无策略，20 次领取）与修复后（熔断介入）的 claim 数：

- 口径 A（修复前语义，全部 plain "failed"）：w2 实际发生 20 次领取/19 次放弃；
  同序列喂给新策略 → generic 家族 3 次后熔断，第 4 次领取后不再派发。
- 口径 B（修复后语义，typed）：claims 1-4 为超时 "failed"（generic），
  03:55:50 起为 "failed:budget_exhausted"（立即熔断+项目停派）。

纯本地，不调用 DeepSeek。
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "cairn" / "src"))

from cairn.dispatcher.scheduler.failure_policy import FailurePolicy  # noqa: E402

KEY = ("proj_001", "bootstrap", "i001")


class SeqClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def simulate(outcomes: list[str]) -> tuple[int, int, dict]:
    """返回 (实际派发次数, 熔断打开时的失败序号, 终态)。"""
    clock = SeqClock()
    policy = FailurePolicy(clock=clock)
    dispatched = 0
    opened_at = None
    terminal = None
    for index, outcome in enumerate(outcomes, start=1):
        if policy.blocked_circuit(KEY) is not None:
            terminal = policy.describe(KEY)
            break
        # 调度循环每 1s 轮询；退避期内跳过，窗口过后派发。
        waiting = 0
        while policy.in_backoff(KEY) is not None:
            clock.advance(1.0)
            waiting += 1
            if waiting > 600:  # 防御
                break
        dispatched += 1
        if outcome == "success":
            policy.record_success(KEY)
            continue
        event = policy.record_failure(KEY, outcome.removeprefix("failed:") if outcome.startswith("failed:") else None, "pi-001")
        clock.advance(1.0)  # 一次失败轮次至少耗时（超时类 ~150s；此处只推进时钟语义）
        if event["circuit_opened"]:
            opened_at = index
            terminal = policy.describe(KEY)
            break
    return dispatched, opened_at, terminal or {}


def main() -> None:
    # 口径 A：修复前语义 —— w2 的 19 次放弃 + 第 20 次领取全部是 plain failed。
    legacy_outcomes = ["failed"] * 20
    a_dispatched, a_opened, _ = simulate(legacy_outcomes)

    # 口径 B：修复后语义 —— 前 4 轮超时 failed，其后 budget_exhausted（typed）。
    typed_outcomes = ["failed"] * 4 + ["failed:budget_exhausted"] * 15
    b_dispatched, b_opened, b_terminal = simulate(typed_outcomes)

    print("w2-s42 重放（同一 bootstrap intent i001）")
    print(f"  修复前实际：20 次领取、19 次放弃、19m34s 零产出")
    print(f"  口径 A（plain failed ×20 + 新熔断）：领取 {a_dispatched} 次后熔断（第 {a_opened} 次失败打开）")
    print(f"  口径 B（typed，4×failed + budget_exhausted）：领取 {b_dispatched} 次后停止")
    if b_terminal:
        print(f"    终态：{b_terminal}")


    # 口径 C：typed budget_exhausted 单独出现时（无前置超时），1 次领取即熔断。
    c_dispatched, c_opened, c_terminal = simulate(["failed:budget_exhausted"] * 3)
    print(f"  口径 C（typed budget_exhausted 直接出现）：领取 {c_dispatched} 次后停止，终态 {c_terminal}")

    checks = [
        ("口径 A 熔断 ≤ 4 次领取（w2 为 20）", a_dispatched <= 4),
        ("口径 A 打开于第 4 次失败（generic 限 3）", a_opened == 4),
        ("口径 B（超时×4 后 typed）领取 ≤ 5", b_dispatched <= 5),
        ("口径 B 终态为熔断打开", any(c["circuit_opened"] for c in b_terminal)),
        ("口径 C 首个 typed budget_exhausted 即熔断", c_dispatched == 1),
        ("口径 C 终态 failure_class=budget_exhausted", any(c["failure_class"] == "budget_exhausted" for c in c_terminal)),
    ]
    failed = [name for name, ok in checks if not ok]
    for name, ok in checks:
        print(f"[{'PASS' if ok else 'FAIL'}] {name}")
    if failed:
        raise SystemExit(f"FAILED: {failed}")
    print("\n结论：即使没有阶段二的 runner 终态，仅熔断也把 w2 的 20 次领取压缩到 ≤5 次；")
    print("typed budget_exhausted 与阶段二项目停派叠加后，同一故障的空转上限为 4 次超时 + 1 次 typed 失败。")


if __name__ == "__main__":
    main()
