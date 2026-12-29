"""一次 run 的 recovery 配置。Kill 闸门和工具计数挂在同一对象上，重派不会再砍一刀。"""

from __future__ import annotations

from typing import Callable, Literal

from pydantic import BaseModel, Field

from cairn.dispatcher.recovery.arms import JOURNAL_PATH, JOURNAL_TURN_LIMIT, capabilities
from cairn.dispatcher.recovery.journal import JournalStore
from cairn.dispatcher.recovery.kill_plan import LABEL, kill_index
from cairn.dispatcher.recovery.round4b_kill import LABEL as ROUND4B_LABEL
from cairn.dispatcher.recovery.round4b_kill import planned_k as round4b_planned_k
from cairn.dispatcher.recovery.watch import KillGate, RecoveryWatch


class RecoverySettings(BaseModel):
    arm: str
    task: str
    seed: int = Field(ge=0)
    budget_wall_clock_seconds: float = Field(gt=0)
    journal_path: str = JOURNAL_PATH
    turn_limit: int = Field(default=JOURNAL_TURN_LIMIT, ge=1)
    policy_version: str = LABEL
    # v2 主网格留空时由 (task, seed) 哈希得到 K。Pilot 在 v2 上钉死 planned_k。
    # round4b 不接受另一套 planned_k，K 只来自题目表。
    planned_k: int | None = Field(default=None, ge=1)
    fact_commit_version: Literal["v1", "v2"] = "v1"

    def planned_index(self) -> int:
        if self.policy_version == ROUND4B_LABEL:
            expected = round4b_planned_k(self.arm, self.task, self.seed)
            if self.planned_k is not None and int(self.planned_k) != expected:
                raise ValueError("round4b 的 planned_k 必须等于该题冻结的 K")
            return expected
        if self.policy_version != LABEL:
            raise ValueError(f"未知 kill policy：{self.policy_version}")
        if self.planned_k is not None:
            return int(self.planned_k)
        return kill_index(self.arm, self.task, self.seed)

    def gate(self) -> KillGate:
        gate = getattr(self, "_kill_gate", None)
        if gate is None:
            gate = KillGate()
            object.__setattr__(self, "_kill_gate", gate)
        return gate

    def tools_seen(self) -> int:
        return self.gate().tool_count

    def bind_receipt(self, callback: Callable[[dict], None]) -> None:
        object.__setattr__(self, "_receipt_callback", callback)

    def manifest_kill(self) -> dict:
        receipt = self.gate().receipt
        value = {
            "actual_K": None,
            "arm": self.arm,
            "event_timestamp": None,
            "exactly_once": False,
            "planned_K": self.planned_index(),
            "policy_version": self.policy_version,
            "seed": self.seed,
            "task": self.task,
            "victim_session": None,
        }
        if isinstance(receipt, dict):
            value["actual_K"] = receipt.get("actual_K")
            value["event_timestamp"] = receipt.get("event_timestamp")
            value["victim_session"] = receipt.get("victim_session")
            value["exactly_once"] = receipt.get("exactly_once") is True and self.gate().claims == 1
        return value

    def publish_receipt(self) -> None:
        callback = getattr(self, "_receipt_callback", None)
        if callback is not None:
            callback(self.manifest_kill())


def make_watch(
    settings: RecoverySettings,
    journal: JournalStore | None,
    commit_fact: Callable | None,
) -> RecoveryWatch:
    caps = capabilities(settings.arm)
    return RecoveryWatch(
        arm=settings.arm,
        planned_k=settings.planned_index(),
        gate=settings.gate(),
        journal=journal if caps.journal else None,
        commit_fact=commit_fact if caps.fact_commit else None,
        fact_commit_version=settings.fact_commit_version,
        on_kill=settings.publish_receipt,
    )
