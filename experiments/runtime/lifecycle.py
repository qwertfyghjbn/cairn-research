"""可恢复的研究 runner 生命周期；只修改 runtime sidecar，不改已完成证据。"""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path

from experiments.protocol.io import write_json_atomic

STATES = {"RUNNING": 0, "EXECUTION_COMPLETE": 1, "TRACE_FINALIZED": 2, "ARCHIVE_COMPLETE": 3}


class RunLifecycle:
    def __init__(self, root: Path, run_id: str):
        self.path = root / "states" / (run_id + ".json")
        self.run_id = run_id

    def read(self):
        try:
            return json.loads(self.path.read_bytes())
        except FileNotFoundError:
            return {"run_id": self.run_id, "history": [], "timings": {}}

    def transition(self, state: str, **details):
        if state not in STATES:
            raise ValueError("未知生命周期状态")
        current = self.read()
        previous = current.get("state")
        if previous and STATES[state] < STATES[previous]:
            raise ValueError("生命周期不得倒退")
        if (previous is None and state != "RUNNING") or (previous and STATES[state] > STATES[previous] + 1):
            raise ValueError("生命周期不得跳过持久检查点")
        if previous != state:
            current["history"].append({"state": state, "at": datetime.now(timezone.utc).isoformat()})
        current.update(details, state=state, run_id=self.run_id)
        write_json_atomic(self.path, current)
        return current

    def archive_receipt(self, receipt):
        current = self.read()
        if current.get("state") not in {"TRACE_FINALIZED", "ARCHIVE_COMPLETE"}:
            raise ValueError("trace 尚未完成，不得归档")
        timings = current.get("timings", {})
        attempts = current.get("archive_attempts", []) + [receipt]
        archive_time = (sum(item["archive_time"] for item in attempts)
                        if all(item["archive_time"] is not None for item in attempts) else None)
        timings.update(archive_time=archive_time, archive_last_attempt_time=receipt["archive_time"],
                       total_finalization_time=timings.get("trace_finalization_time", 0) + archive_time
                       if archive_time is not None else None)
        return self.transition("ARCHIVE_COMPLETE" if receipt["archive_complete"] else current["state"],
                               archive=receipt, archive_attempts=attempts, timings=timings)


def recover_lifecycle(finalized: Path):
    """覆盖 rename 成功、sidecar 尚未更新时的崩溃窗口；不续写 run。"""
    storage = json.loads((finalized / "storage.json").read_bytes())
    root = Path(storage["runtime_root"])
    if finalized.resolve().parent != root / "finalized-runs":
        raise ValueError("不是 finalized run")
    validation = json.loads((finalized / "validation.json").read_bytes())
    checkpoint = json.loads((finalized / "writer-finalized.json").read_bytes())
    if not validation["protocol_valid"] or not checkpoint["closed"]:
        raise ValueError("缺少可信完成检查点")
    lifecycle = RunLifecycle(root, storage["run_id"])
    if lifecycle.read().get("state") == "EXECUTION_COMPLETE":
        timings = json.loads((finalized / "finalization.json").read_bytes())
        lifecycle.transition("TRACE_FINALIZED", directory=str(finalized), timings=timings)
    return lifecycle
