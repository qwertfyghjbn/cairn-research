"""文件证据边界的真实 Docker 验收；仅合成输入，独立所有权清理。"""

import os
import uuid

import pytest

from experiments.config import CONFIG_ROOT, profile
from experiments.runtime.file_run import read_workspace_evidence
from experiments.runtime.file_sandbox import FileSandbox

pytestmark = pytest.mark.skipif(os.environ.get("C34_DOCKER_TESTS") != "1", reason="显式启用真实容器测试")


def test_file_evidence_rejects_links_public_inputs_fifo_and_oversize():
    import docker
    client = docker.from_env(timeout=5)
    sandbox = FileSandbox(client, run_id="c34-" + uuid.uuid4().hex[:16],
        image=profile("systems", "cairn-files-candidate-v1", CONFIG_ROOT)["worker_image"])
    try:
        sandbox.create()
        setup = """from pathlib import Path
import os
p=Path('/home/kali/workspace')
(p/'out').mkdir()
(p/'out'/'proof').write_bytes(b'SYN{file}\\r\\n')
(p/'link').symlink_to(p/'out'/'proof')
(p/'alias').symlink_to(p/'out',target_is_directory=True)
(p/'large').write_bytes(b'x'*1048577)
os.mkfifo(p/'fifo')
"""
        result = sandbox.worker.exec_run(["python3", "-c", setup])
        assert result.exit_code == 0
        assert read_workspace_evidence(sandbox.worker, "/home/kali/workspace/out/proof") == b"SYN{file}\r\n"
        for path in ("link", "alias/proof", "large", "fifo", "Matrix_Lab_2.exe", "../secret", "absent"):
            assert read_workspace_evidence(sandbox.worker, "/home/kali/workspace/" + path) is None
    finally:
        cleanup = sandbox.cleanup()
        client.close()
        assert cleanup["passed"]
