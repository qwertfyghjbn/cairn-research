import json
import sys
from pathlib import Path

sys.path.insert(0, "/mnt/d/cairn-research/research_workspace/cairn/cairn/src")

from cairn.dispatcher.config import ContainerConfig
from cairn.dispatcher.runtime.containers import ContainerManager

ROOT = Path("/mnt/d/cairn-research/research_workspace/cairn")
system = json.loads((ROOT / "configs/experiments/systems/cairn-files-deepseek-v1.json").read_text())
image = system["worker_image"]
print("image:", image)

config = ContainerConfig(image=image, network_mode="none", completed_action="remove", cap_add=[])
manager = ContainerManager(config)
name = manager.ensure_running("proj-replace-debug")
print("container:", name)

try:
    manager.write_text_file(name, "/tmp/x/.target.json.new", "hello")
    direct = manager.read_bytes(name, "/tmp/x/.target.json.new")
    print("write_text_file ok, read back:", direct)
    script = (
        'python3 -c "import os,sys;'
        "fd=os.open(sys.argv[1],os.O_RDONLY);os.fsync(fd);os.close(fd);"
        'os.replace(sys.argv[1],sys.argv[2])" "$1" "$2"'
    )
    print("script repr:", repr(script))
    # 逐步复现：先试 python3 本体
    print(manager._exec(name, ["/bin/sh", "-lc", "python3 -c \"print('ok')\"", "sh"]))
    try:
        manager._exec(name, ["/bin/sh", "-lc", script, "sh",
                             "/tmp/x/.target.json.new", "/tmp/x/target.json"])
        print("replace exec ok ->", manager.read_bytes(name, "/tmp/x/target.json"))
    except Exception as exc:
        print("replace exec failed:", exc)
        # 拿 stderr：docker _exec 吞了输出，改用显式 capture 版本
        container = manager._require_container(name)
        result = container.exec_run(["/bin/sh", "-lc", script, "sh",
                                     "/tmp/x/.target.json.new", "/tmp/x/target.json"],
                                    stdout=True, stderr=True)
        print("exit:", result.exit_code, "output:", result.output[:500])
finally:
    manager.cleanup_completed("proj-replace-debug")
