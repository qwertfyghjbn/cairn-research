"""仅任务一：迁移前后的同配置 mock；结果写本轮新证据目录。"""
import json
from pathlib import Path
import runpy
import time

from experiments.config import resolve_spec
from experiments.protocol.io import write_json_atomic
from experiments.runner import run

root = Path("runs/io-optimization-20261004")
spec = resolve_spec("cairn-mock-v1", "mock:explore", "mock-concurrent", 2, "20s", 42)
before_runner = runpy.run_path(str(root / "baseline-source/experiments/runner.py"))["run"]
started = time.perf_counter()
before = before_runner(spec, root / "task1-before")
before["smoke_wall_time"] = time.perf_counter() - started
after = run(spec, root / "task1-after")
assert before["protocol_valid"] and after["protocol_valid"]
assert before["status"] == after["status"] == "SOLVED"
assert after["directory"].startswith("/home/")
assert after["archive"]["archive_complete"]
write_json_atomic(root / "task1-path-smoke.json", {"before": before, "after": after})
print(json.dumps({"before_wall": before["smoke_wall_time"], "after": after["timings"], "directory": after["directory"]}))
