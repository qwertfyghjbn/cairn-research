"""显式启用的 Docker 验收；不访问真实 Provider 或评测答案。"""

import json
import os
import uuid

import pytest

from experiments.c12_smoke import smoke
from experiments.config import CONFIG_ROOT, profile
from experiments.runtime.file_sandbox import FileSandbox

pytestmark = pytest.mark.skipif(os.environ.get("C12_DOCKER_TESTS") != "1", reason="显式设置 C12_DOCKER_TESTS=1 才启动验收容器")


def test_original_pi_proxy_file_bytes_and_cleanup(tmp_path):
    result = smoke(tmp_path / "admission")
    assert result["passed"], result.get("failure")
    assert result["original_pi_driver_ok"]
    assert result["distribution"]["bytes_verified"]
    assert result["network_probe"]["egress_target_unreachable"]
    assert result["ledger"]["attempted"] == 2
    assert result["ledger"]["completed"] == 2
    assert result["ledger"]["input_tokens"] == 14
    assert result["cleanup"]["passed"]
    assert result["cleanup"]["remaining"] == []
    assert not result["metadata_read"] and result["real_provider_requests"] == 0


def test_failure_archives_then_cleans_owned_resources(tmp_path):
    directory = tmp_path / "failure"
    result = smoke(directory, fault="after-distribution")
    assert not result["passed"]
    assert result["failure"]["message"] == "injected after-distribution failure"
    assert result["cleanup"]["passed"]
    assert (directory / "proxy-requests.jsonl").is_file()
    assert result["ledger"]["pending"] == 0


def test_partial_create_failure_cleans_networks_and_container(monkeypatch):
    import docker
    from docker.models.networks import Network

    def fail(*_args, **_kwargs):
        raise RuntimeError("injected network connect failure")

    client = docker.from_env(timeout=20)
    sandbox = FileSandbox(client, run_id="c12-" + uuid.uuid4().hex[:16],
                          image=profile("systems", "cairn-files-candidate-v1", CONFIG_ROOT)["worker_image"])
    monkeypatch.setattr(Network, "connect", fail)
    try:
        with pytest.raises(RuntimeError, match="injected"):
            sandbox.create()
    finally:
        report = sandbox.cleanup()
        client.close()
    assert report["passed"]
    assert len(report["removed"]) == 3
