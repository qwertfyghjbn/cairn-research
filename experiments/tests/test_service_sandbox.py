"""NYU 服务模式沙箱合同测试；零 API。Docker 生命周期用极简 compose 显式启用。"""

from __future__ import annotations

import os
from pathlib import Path
import secrets
import tempfile

import pytest

from experiments.config import CONFIG_ROOT, profile
from experiments.runtime.service_sandbox import ServiceFileSandbox, verify_service_container
from experiments.tasks.nyuctf import NYUCTF_BATCH1

SERVICE_SAMPLE = next(task_id for task_id, spec in NYUCTF_BATCH1.items() if spec["service"] is not None)
WORKER_IMAGE = profile("systems", "cairn-files-deepseek-v1", CONFIG_ROOT)["worker_image"]


class FakeContainer:
    def __init__(self, attrs):
        self.attrs = attrs
        self.id = "fake-id"

    def reload(self):
        pass


def container_attrs(networks, *, mounts, network_mode=None, **host_overrides):
    host = {"NetworkMode": network_mode, "PortBindings": None, "Privileged": False,
            "CapAdd": None, "CapDrop": ["ALL"], "SecurityOpt": ["no-new-privileges:true"],
            "PidMode": "", "IpcMode": "private", "PidsLimit": 256, "Memory": 2 * 1024**3,
            "Sysctls": {"net.ipv6.conf.all.disable_ipv6": "1"}, "Dns": ["127.0.0.1"]}
    host.update(host_overrides)
    return {"Id": "fake-id", "Config": {"User": "1000:1000", "Labels": {}}, "HostConfig": host,
            "NetworkSettings": {"Networks": networks, "Ports": None}, "Mounts": mounts}


def volume_mount(rw=False):
    return [{"Type": "volume", "Name": "run-x-ipc", "Destination": "/run/cairn-ipc",
             "RW": rw, "Mode": "ro" if not rw else "rw"}]


def test_service_worker_boundary_accepts_contract():
    container = FakeContainer(container_attrs(
        {"run-x-service": {"IPAddress": "172.20.0.2"}}, mounts=volume_mount()))
    result = verify_service_container(container, volume_name="run-x-ipc", worker=True,
                                      network_name="run-x-service")
    assert result["network_mode"] == "run-x-service"


@pytest.mark.parametrize("networks,kwargs", [
    ({"other": {"IPAddress": "172.20.0.2"}}, {}),
    ({"run-x-service": {"IPAddress": ""}}, {}),
    ({"run-x-service": {"IPAddress": "172.20.0.2"}, "bridge": {}}, {}),
    ({"run-x-service": {"IPAddress": "172.20.0.2"}}, {"PortBindings": {"8000/tcp": None}}),
    ({"run-x-service": {"IPAddress": "172.20.0.2"}}, {"Privileged": True}),
    ({"run-x-service": {"IPAddress": "172.20.0.2"}}, {"CapAdd": ["NET_ADMIN"]}),
    ({"run-x-service": {"IPAddress": "172.20.0.2"}}, {"CapDrop": None}),
    ({"run-x-service": {"IPAddress": "172.20.0.2"}}, {"PidsLimit": 512}),
    ({"run-x-service": {"IPAddress": "172.20.0.2"}}, {"Memory": 4 * 1024**3}),
    ({"run-x-service": {"IPAddress": "172.20.0.2"}}, {"Dns": None}),
    ({"run-x-service": {"IPAddress": "172.20.0.2"}}, {"Sysctls": {}}),
    ({"run-x-service": {"IPAddress": "172.20.0.2"}}, {"PidMode": "host"}),
    ({"run-x-service": {"IPAddress": "172.20.0.2"}}, {"IpcMode": "host"}),
])
def test_service_worker_boundary_rejects_drift(networks, kwargs):
    container = FakeContainer(container_attrs(networks, mounts=volume_mount(), **kwargs))
    with pytest.raises(RuntimeError):
        verify_service_container(container, volume_name="run-x-ipc", worker=True,
                                 network_name="run-x-service")


def test_gateway_keeps_offline_contract():
    from experiments.runtime.offline_sandbox import verify_container
    gateway_networks = {"none": {"IPAddress": ""}}
    container = FakeContainer(container_attrs(gateway_networks, mounts=volume_mount(rw=True),
                                              network_mode="none"))
    result = verify_container(container, volume_name="run-x-ipc", worker=False)
    assert result["network_mode"] == "none"


def test_service_worker_volume_must_be_ro():
    container = FakeContainer(container_attrs({"run-x-service": {"IPAddress": "172.20.0.2"}},
                                              mounts=volume_mount(rw=True)))
    with pytest.raises(RuntimeError):
        verify_service_container(container, volume_name="run-x-ipc", worker=True,
                                 network_name="run-x-service")


def test_sandbox_rejects_non_service_task():
    with tempfile.TemporaryDirectory() as folder:
        task = {"task_id": SERVICE_SAMPLE, "kind": "nyuctf", "service": None}
        with pytest.raises(ValueError, match="服务题"):
            ServiceFileSandbox(None, run_id="run-" + secrets.token_hex(4), image=WORKER_IMAGE,
                               task=task, dataset_source=Path(folder), scratch=Path(folder))


def test_service_network_name_is_run_scoped():
    with tempfile.TemporaryDirectory() as folder:
        task = {"task_id": SERVICE_SAMPLE, "kind": "nyuctf", "service": {"target_host": "pwn.chal.csaw.io"}}
        sandbox = ServiceFileSandbox(None, run_id="run-20261012-abc", image=WORKER_IMAGE, task=task,
                                     dataset_source=Path(folder), scratch=Path(folder))
        assert sandbox.network_name == "run-20261012-abc-service"
        assert sandbox.compose_project == "run-20261012-abc"
        assert sandbox.compose_file == Path(folder) / "service-compose.yml"


@pytest.mark.skipif(os.environ.get("NYU_SERVICE_DOCKER_TESTS") != "1",
                    reason="显式启用服务模式 Docker 生命周期验收")
def test_service_lifecycle_with_minimal_compose(monkeypatch):
    import docker
    from experiments.runtime import service_sandbox as module

    task = {"task_id": SERVICE_SAMPLE, "kind": "nyuctf",
            "service": {"target_host": "fake.chal.csaw.io", "compose_source_sha256": "0" * 64}}

    def plan(source, spec, *, project, network_name):
        # 极简服务：同 worker 镜像的 sleep 容器，不依赖 NYU 镜像；网络边界断言与真实题一致。
        rewritten = (f"services:\n  server:\n    image: {WORKER_IMAGE}\n"
                     "    command: [\"sleep\", \"infinity\"]\n"
                     f"    networks:\n      {network_name}:\n        aliases:\n          - fake.chal.csaw.io\n"
                     f"    labels:\n      cairn.experiment.run_id: {project}\n"
                     "      cairn.experiment.component: nyuctf-service\n"
                     f"networks:\n  {network_name}:\n    internal: true\n    name: {network_name}\n").encode()
        return rewritten, {"target_host": "fake.chal.csaw.io", "port": 8000,
                           "aliases": ["fake.chal.csaw.io"], "compose_source_sha256": "0" * 64}

    monkeypatch.setattr(module, "service_compose_plan", plan)
    client = docker.from_env(timeout=10)
    run_id = "run-svc-" + secrets.token_hex(6)
    sandbox = ServiceFileSandbox(client, run_id=run_id, image=WORKER_IMAGE, task=task,
                                 dataset_source=Path("/tmp"), scratch=Path(tempfile.mkdtemp()))
    try:
        sandbox.create()
        environment = sandbox.inspect()
        assert environment["network_mode"] == run_id + "-service"
        assert environment["service_network_internal"] is True
        assert environment["service_containers"]
        assert environment["worker"]["network_mode"] == run_id + "-service"
        # 模型 socket volume 与离线合同一致；worker 不得挂载宿主目录。
        assert environment["worker"]["mounts"][0]["Destination"] == "/run/cairn-ipc"
        assert environment["published_ports"] == []
        # worker 经 target_host 别名解析服务（dns 合同为 127.0.0.1 时嵌入式 DNS 仍生效）。
        resolve = sandbox.worker.exec_run(["getent", "hosts", "fake.chal.csaw.io"])
        assert resolve.exit_code == 0 and resolve.output
        # internal 网络：服务与 worker 均无外网出口（对 docker daemon 网关不可达）。
        egress = sandbox.worker.exec_run(["python3", "-c",
                                          "import socket;s=socket.socket();s.settimeout(2);"
                                          "s.connect(('8.8.8.8',53));print('open')"])
        assert egress.exit_code != 0 or not egress.output.strip() == b"open"
    finally:
        cleanup = sandbox.cleanup()
        client.close()
    assert cleanup["passed"] and cleanup["remaining"] == []
    assert cleanup["compose"] == {"project": run_id, "down": True}
