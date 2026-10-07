"""一次 run 的 recovery 配置。Kill 闸门和起算时钟挂在同一对象上，重派不会再砍一刀。"""

from __future__ import annotations

import time
from typing import Callable

from pydantic import BaseModel, Field

from cairn.dispatcher.recovery.arms import JOURNAL_PATH, JOURNAL_TURN_LIMIT, capabilities
from cairn.dispatcher.recovery.journal import JournalStore
from cairn.dispatcher.recovery.kill_plan import kill_seconds
from cairn.dispatcher.recovery.watch import KillGate, RecoveryWatch


class RecoverySettings(BaseModel):
    arm: str
    task: str
    seed: int = Field(ge=0)
    budget_wall_clock_seconds: float = Field(gt=0)
    journal_path: str = JOURNAL_PATH
    turn_limit: int = Field(default=JOURNAL_TURN_LIMIT, ge=1)

    def kill_at(self) -> float:
        return kill_seconds(self.arm, self.task, self.seed, self.budget_wall_clock_seconds)

    def elapsed(self) -> float:
        started = getattr(self, "_started_monotonic", None)
        if started is None:
            started = time.monotonic()
            object.__setattr__(self, "_started_monotonic", started)
        return time.monotonic() - float(started)

    def gate(self) -> KillGate:
        gate = getattr(self, "_kill_gate", None)
        if gate is None:
            gate = KillGate()
            object.__setattr__(self, "_kill_gate", gate)
        return gate


def make_watch(
    settings: RecoverySettings,
    journal: JournalStore | None,
    commit_fact: Callable[[str], str] | None,
    clock: Callable[[], float] | None = None,
) -> RecoveryWatch:
    caps = capabilities(settings.arm)
    if clock is None:
        # 第一次创建监视器时锁定整次 run 的起算点。后续 session 复用同一时钟，
        # 不把第一个 tool 边界当成零点。
        settings.elapsed()
        clock = settings.elapsed
    return RecoveryWatch(
        arm=settings.arm,
        kill_at=settings.kill_at(),
        clock=clock,
        gate=settings.gate(),
        journal=journal if caps.journal else None,
        commit_fact=commit_fact if caps.fact_commit else None,
    )
