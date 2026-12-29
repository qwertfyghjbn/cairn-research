import json
import sys
from pathlib import Path

sys.path.insert(0, "/mnt/d/cairn-research/research_workspace/cairn/cairn/src")

from cairn.dispatcher.config import ContainerConfig
from cairn.dispatcher.runtime.containers import ContainerManager

ROOT = Path("/mnt/d/cairn-research/research_workspace/cairn")
system = json.loads((ROOT / "configs/experiments/systems/cairn-files-deepseek-v1.json").read_text())
config = ContainerConfig(image=system["worker_image"], network_mode="none",
                         completed_action="remove", cap_add=[])
manager = ContainerManager(config)
name = manager.ensure_running("proj-replace-debug2")
print("container:", name)
try:
    path = "/home/kali/workspace/.cairn/hypothesis-ledger.json"
    manager.replace_file(name, path, '{"schema": "hypothesis-ledger-v2"}')
    print("replace ok ->", manager.read_bytes(name, path))
    print("attrs:", manager._exec(name, ["/bin/sh", "-lc",
        "stat -c '%U %a' /home/kali/workspace/.cairn /home/kali/workspace/.cairn/hypothesis-ledger.json"]))
    manager.replace_file(name, path, '{"schema": "hypothesis-ledger-v2", "revision": 1}')
    print("second replace ok ->", manager.read_bytes(name, path))
    manager.move_file(name, path, path + ".corrupt-test")
    print("move ok ->", manager.read_bytes(name, path + ".corrupt-test"))
finally:
    manager.cleanup_completed("proj-replace-debug2")
