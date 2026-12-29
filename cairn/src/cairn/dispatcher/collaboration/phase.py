"""阶段式协作。边界由代码执行，不靠模型自觉停手。

A 探索：Worker 可以写台账、领取 Intent。
B 结算分两步，不能同时关死领取和写入：
先关新领取，已经在跑的 Worker 仍可在安全边界写完；
等 Explore 退出、在途提交排空之后，再关写入、推进 phase_epoch、固定版本。
C Planner-Closer：可以写，但只在维护阶段，并且写入必须基于这份冻结快照。
D Reason：默认只读台账。正确的 phase_epoch 不能单独授权写入。只有实质性规划变化才打开领取。
E 恢复：发新的 phase_epoch 和维护水位。水位是三件事，不是一个布尔值：
当前台账版本、Planner 上次读入的版本、仍未解决的义务。
"""

from __future__ import annotations

import threading


class PhaseError(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class PhaseGate:
    def __init__(self) -> None:
        self.phase = "worker"
        self.epoch = 1
        self.writes_open = True
        self.claims_open = True
        self.reason_open = False
        self._inflight = 0
        self._lock = threading.Lock()
        self._idle = threading.Condition(self._lock)
        self.closed = threading.Event()
        self.phase_seq = 1
        self.phase_id: str | None = None
        self.last_watermark: dict | None = None
        self.frozen_revision: int | None = None
        self.planner_input_revision: int | None = None
        self.planner_output_revision: int | None = None
        self.reason_input_revision: int | None = None
        self.unresolved_obligations: list[dict] = []
        self.substantive_planning_change = False

    def inflight_count(self) -> int:
        with self._lock:
            return self._inflight

    def admit_write(self, epoch: int | None, *, role: str = "explore",
                    base_revision: int | None = None) -> str | None:
        """进入写临界区。epoch 只标明阶段，角色才决定能不能改台账。"""
        with self._lock:
            if role == "planner":
                if self.phase != "planner":
                    return "role_denied"
                if base_revision is None or base_revision != self.frozen_revision:
                    return "snapshot_mismatch"
                self._inflight += 1
                return None
            if role != "explore":
                return "role_denied"
            if not self.writes_open or self.phase not in ("worker", "draining"):
                return "phase_closed"
            if epoch != self.epoch:
                return "stale_phase_epoch"
            self._inflight += 1
            return None

    def finish_write(self) -> None:
        with self._lock:
            self._inflight -= 1
            if self._inflight <= 0:
                self._inflight = 0
                self._idle.notify_all()

    def begin_drain(self) -> str:
        """只关闭新领取。写入保持打开，直到 freeze。"""
        with self._lock:
            if self.phase == "draining" and self.phase_id:
                return self.phase_id
            if self.phase != "worker":
                raise PhaseError("not_worker")
            self.claims_open = False
            self.phase = "draining"
            self.phase_id = f"phase-{self.phase_seq}"
            return self.phase_id

    def abort_drain(self) -> bool:
        """发现仍有可执行工作，并且还没关写入时，回到 Worker 阶段。"""
        with self._lock:
            if self.phase != "draining" or not self.writes_open:
                return False
            self.phase = "worker"
            self.claims_open = True
            self.phase_id = None
            return True

    def freeze(self, load_revision) -> int:
        """在途提交已经结束后关写入，推进 epoch，固定 Worker 输入版本。"""
        with self._lock:
            if self.phase != "draining":
                raise PhaseError("not_draining")
            return self._freeze_locked(load_revision)

    def settle(self, load_revision) -> int:
        """测试和单线程调用：先关领取，再在同一把锁里冻结。调度器应分两步调用。"""
        with self._lock:
            if self.phase == "worker":
                self.claims_open = False
                self.phase = "draining"
                self.phase_id = f"phase-{self.phase_seq}"
            if self.phase != "draining":
                raise PhaseError("not_draining")
            return self._freeze_locked(load_revision)

    def _freeze_locked(self, load_revision) -> int:
        self.writes_open = False
        self.reason_open = False
        self.epoch += 1
        self.closed.set()
        while self._inflight:
            self._idle.wait()
        self.frozen_revision = int(load_revision())
        self.phase = "planner"
        self.substantive_planning_change = False
        self.planner_input_revision = None
        self.planner_output_revision = None
        self.reason_input_revision = None
        self.unresolved_obligations = []
        return self.frozen_revision

    def planner_view(self, document: dict) -> dict:
        """Planner 只能读结算后的那一版。对不上就拒绝，不另读一份。"""
        with self._lock:
            if self.phase != "planner":
                raise PhaseError("not_planner")
            revision = document.get("revision")
            if revision != self.frozen_revision:
                raise PhaseError("input_moved")
            unresolved = unresolved_obligations(document)
            self.planner_input_revision = self.frozen_revision
            self.planner_output_revision = self.frozen_revision
            self.unresolved_obligations = unresolved
            return {
                "phase": "planner",
                "input_revision": self.frozen_revision,
                "skipped": not unresolved,
                "unresolved_obligations": unresolved,
            }

    def note_planner_output(self, revision: int) -> None:
        with self._lock:
            if self.phase != "planner":
                raise PhaseError("not_planner")
            self.planner_output_revision = revision

    def note_planner_result(self, document: dict) -> None:
        """维护写完之后，水位改记输出版本和仍然 pending 的义务。"""
        with self._lock:
            if self.phase != "planner":
                raise PhaseError("not_planner")
            revision = document.get("revision")
            if not isinstance(revision, int):
                raise PhaseError("input_moved")
            self.planner_output_revision = revision
            self.unresolved_obligations = unresolved_obligations(document)

    def note_substantive(self, changed: bool) -> None:
        with self._lock:
            if self.phase != "planner":
                raise PhaseError("not_planner")
            if changed:
                self.substantive_planning_change = True

    def close_planner(self) -> None:
        with self._lock:
            if self.phase != "planner":
                raise PhaseError("not_planner")
            self.phase = "reason"

    def reason_view(self, document: dict) -> dict | None:
        """没有实质性规划变化时不打开 Reason。打开时读到的就是当前这份文档。"""
        with self._lock:
            if self.phase != "reason":
                raise PhaseError("not_reason")
            if not self.substantive_planning_change:
                self.reason_open = False
                return None
            revision = document.get("revision")
            self.reason_open = True
            self.reason_input_revision = revision if isinstance(revision, int) else None
            return {
                "phase": "reason",
                "ledger_revision": revision,
                "planner_input_revision": self.planner_input_revision,
                "planner_output_revision": self.planner_output_revision,
                "reason_input_revision": self.reason_input_revision,
                "frozen_revision": self.frozen_revision,
                "unresolved_obligations": list(self.unresolved_obligations),
            }

    def reason_claim_allowed(self) -> bool:
        with self._lock:
            return self.reason_open

    def admit_claim(self, epoch: int | None) -> str | None:
        with self._lock:
            if self.phase != "worker" or not self.claims_open:
                return "phase_closed"
            if epoch != self.epoch:
                return "stale_phase_epoch"
            return None

    def resume(self, ledger_revision: int, prompt_revision: int | None = None) -> dict:
        with self._lock:
            if self.phase not in ("planner", "reason"):
                raise PhaseError("not_resumable")
            self.phase = "worker"
            self.writes_open = True
            self.claims_open = True
            self.reason_open = False
            self.closed.clear()
            self.phase_seq += 1
            self.phase_id = None
            mark = self._watermark_locked(ledger_revision)
            mark["worker_prompt_revision"] = ledger_revision if prompt_revision is None else prompt_revision
            self.last_watermark = mark
            return mark

    def watermark(self, ledger_revision: int) -> dict:
        with self._lock:
            return self._watermark_locked(ledger_revision)

    def _watermark_locked(self, ledger_revision: int) -> dict:
        return {
            "ledger_revision": ledger_revision,
            "planner_input_revision": self.planner_input_revision,
            "unresolved_obligations": list(self.unresolved_obligations),
            "phase_epoch": self.epoch,
        }


def reason_ledger_commits(payloads: list, *, contract_valid: bool, allow_ledger: bool = False) -> list:
    """Reason 的台账块整批保留或整批丢弃。契约无效时不提交前半段。

    当前契约默认只读：即使将来打开 allow_ledger，无效规划 JSON 仍然返回空列表。
    """
    if not contract_valid or not allow_ledger:
        return []
    return list(payloads)


def unresolved_obligations(document: dict) -> list[dict]:
    """仍开着且还有 pending target 的义务。空列表表示没有待处理项，不是“已维护”。"""
    found = []
    obligations = document.get("obligations") or {}
    if not isinstance(obligations, dict):
        return found
    for obligation in obligations.values():
        if not isinstance(obligation, dict) or obligation.get("status") != "open":
            continue
        pending = [
            target.get("ref")
            for target in obligation.get("targets") or []
            if isinstance(target, dict) and target.get("state") == "pending" and target.get("ref")
        ]
        if pending:
            found.append({
                "id": obligation.get("id"),
                "status": "open",
                "pending": pending,
            })
    return found


def watermark_note(watermark: dict) -> str:
    """给 Worker 的状态，不是行为规则。"""
    pending = [
        ref
        for row in watermark.get("unresolved_obligations") or []
        for ref in row.get("pending") or []
    ]
    listed = ", ".join(pending) if pending else "none"
    return (
        f"Ledger revision {watermark.get('ledger_revision')}. "
        f"Planner-Closer last read revision {watermark.get('planner_input_revision')}. "
        f"Unresolved obligations: {listed}. "
        f"Worker prompt revision {watermark.get('worker_prompt_revision')}."
    )


_PROJECT_GATES: dict[str, PhaseGate] = {}


def bind_project_gate(project_id: str, gate: PhaseGate | None) -> None:
    if gate is None:
        _PROJECT_GATES.pop(project_id, None)
    else:
        _PROJECT_GATES[project_id] = gate


def project_gate(project_id: str) -> PhaseGate | None:
    return _PROJECT_GATES.get(project_id)
