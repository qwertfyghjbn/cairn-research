"""默认后台归档的真实 mock 闭环；等待 receipt 只在本验收脚本，不在 runner。"""
import json
from pathlib import Path
import time

from experiments.config import resolve_spec
from experiments.protocol.io import write_json_atomic
from experiments.protocol.validate import validate_run
from experiments.runner import run

root = Path("runs/io-optimization-20261004")
spec = resolve_spec("cairn-mock-v1", "mock:explore", "mock-concurrent", 2, "20s", 42)
summary = run(spec, root / "task5-background-smoke")
assert summary["protocol_valid"] and summary["status"] == "SOLVED" and summary["cleanup_passed"]
assert summary["lifecycle"] in {"TRACE_FINALIZED", "ARCHIVE_COMPLETE"}
assert summary["archive"].get("pending")
state_file = Path(summary["state_file"])
deadline = time.monotonic() + 60
while time.monotonic() < deadline:
    state = json.loads(state_file.read_bytes())
    if state["state"] == "ARCHIVE_COMPLETE":
        break
    if state.get("archive", {}).get("error"):
        raise RuntimeError(state["archive"]["error"])
    time.sleep(0.1)
else:
    raise RuntimeError("后台归档超时；保留 ext4 run")
validate_run(summary["directory"], mode="full")
validate_run(root / "task5-background-smoke", mode="full")
write_json_atomic(root / "task5-background-report.json", {"summary": summary, "completed_state": state})
print(json.dumps({"returned_state": summary["lifecycle"], "completed_state": state["state"],
                  "timings": state["timings"]}), flush=True)
