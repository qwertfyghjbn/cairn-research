"""显式启用，仅创建 network=none 容器；不使用旧 C12/C34 的出口网络测试。"""

import os
import secrets

import pytest

from experiments.config import CONFIG_ROOT, profile
from experiments.runtime.offline_sandbox import OfflineFileSandbox

pytestmark = pytest.mark.skipif(os.environ.get("C5_DOCKER_TESTS") != "1", reason="显式启用全离线 Docker 验收")


def test_partial_create_cleans_container_and_volume(monkeypatch):
    import docker
    from docker.models.containers import ContainerCollection
    client = docker.from_env(timeout=5)
    sandbox = OfflineFileSandbox(client, run_id="c5-fault-" + secrets.token_hex(6),
        image=profile("systems", "cairn-files-offline-v1", CONFIG_ROOT)["worker_image"])
    original = ContainerCollection.create

    def injected(collection, *args, **kwargs):
        if kwargs.get("name", "").endswith("-worker"):
            raise RuntimeError("injected worker create failure")
        return original(collection, *args, **kwargs)
    monkeypatch.setattr(ContainerCollection, "create", injected)
    try:
        with pytest.raises(RuntimeError, match="injected"):
            sandbox.create()
    finally:
        cleanup = sandbox.cleanup()
        client.close()
    assert cleanup["passed"] and cleanup["remaining"] == []
    assert {row["kind"] for row in cleanup["removed"]} == {"container", "volume"}
