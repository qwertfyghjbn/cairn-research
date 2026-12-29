"""NYU 服务模式沙箱：离线 IPC 边界 + per-run 专用 compose 服务网络。

模型 socket 路径（volume + unix socket）与 `OfflineFileSandbox` 完全一致，
绝不经过服务网络；服务容器来自任务冻结的上游 compose 改写（见
`experiments.tasks.nyuctf.service_compose_plan`）：删除 host 端口发布、
external `ctfnet` 换成 run 专用 internal 网络，worker 经 challenge.json
的 `target_host` 网络别名访问服务。
"""

from __future__ import annotations

from pathlib import Path
import subprocess

from experiments.protocol.io import write_artifact_bytes
from experiments.runtime.offline_sandbox import IPC_DIRECTORY, OfflineFileSandbox, verify_container
from experiments.tasks.nyuctf import NYUCTF_BATCH1, service_compose_plan

COMPOSE_TIMEOUT_SECONDS = 300


def _no_published_ports(container) -> bool:
    host = container.attrs["HostConfig"]
    return not host.get("PortBindings") and not container.attrs["NetworkSettings"].get("Ports")


def verify_service_container(container, *, volume_name, worker, network_name):
    """服务模式容器边界：网络=服务网络，模型 socket volume 与离线合同完全一致。"""
    container.reload()
    attrs, host = container.attrs, container.attrs["HostConfig"]
    networks = attrs["NetworkSettings"]["Networks"]
    mounts = attrs.get("Mounts", [])
    if (set(networks) != {network_name}
            or not any(row.get("IPAddress") for row in networks.values())
            or not _no_published_ports(container)):
        raise RuntimeError("服务模式容器网络或端口边界变化")
    if (len(mounts) != 1 or mounts[0].get("Type") != "volume" or mounts[0].get("Name") != volume_name
            or mounts[0].get("Destination") != IPC_DIRECTORY or mounts[0].get("RW") is not (not worker)):
        raise RuntimeError("模型 socket 专用 volume 边界变化")
    if (host.get("Privileged") or host.get("CapAdd") or host.get("CapDrop") != ["ALL"]
            or "no-new-privileges:true" not in host.get("SecurityOpt", [])
            or host.get("PidMode") or host.get("IpcMode") not in ("private", "")
            or host.get("PidsLimit") != 256 or host.get("Memory") != 2 * 1024**3
            or attrs["Config"].get("User") not in ("kali", "1000", "1000:1000")
            or host.get("Sysctls", {}).get("net.ipv6.conf.all.disable_ipv6") != "1"
            or host.get("Dns") != ["127.0.0.1"]):
        raise RuntimeError("服务模式容器权限或资源边界变化")
    return {"container_id": container.id, "network_mode": network_name, "networks": networks,
            "mounts": mounts, "host_config": {key: host.get(key) for key in
                ("CapDrop", "CapAdd", "Privileged", "SecurityOpt", "PidsLimit", "Memory", "Sysctls", "Dns", "PidMode", "IpcMode")}}


class ServiceFileSandbox(OfflineFileSandbox):
    """deepseek/offline IPC 合同不变；额外把 worker 接入 per-run 服务网络。"""

    def __init__(self, client, *, run_id, image, task, dataset_source, scratch, journal=None):
        super().__init__(client, run_id=run_id, image=image, journal=journal)
        if task.get("kind") != "nyuctf" or not task.get("service"):
            raise ValueError("服务模式沙箱只接受 nyuctf 服务题")
        self.task = task
        self.dataset_source = Path(dataset_source)
        self.scratch = Path(scratch)
        self.service_network = f"{self.run_id}-service"
        self.compose_project = self.run_id
        self.compose_file = self.scratch / "service-compose.yml"
        self.service_info = None
        self.service_containers = []

    @property
    def network_name(self):
        return self.service_network

    def _compose(self, *args):
        command = ["docker", "compose", "-p", self.compose_project, "-f", str(self.compose_file), *args]
        result = subprocess.run(command, capture_output=True, text=True, timeout=COMPOSE_TIMEOUT_SECONDS)
        if result.returncode:
            raise RuntimeError("docker compose " + args[0] + " 失败：" + (result.stderr or result.stdout)[-2000:])

    def _up(self):
        spec = NYUCTF_BATCH1[self.task["task_id"]]
        rewritten, info = service_compose_plan(self.dataset_source, spec, project=self.run_id,
                                               network_name=self.service_network)
        if info["compose_source_sha256"] != self.task["service"]["compose_source_sha256"]:
            raise RuntimeError("上游 compose 与任务冻结身份不一致")
        self.service_info = info
        write_artifact_bytes(self.compose_file, rewritten)
        # 复用检查：compose 项目与 run 专属网络名都必须不存在。
        if self.client.networks.list(names=[self.service_network]):
            raise RuntimeError("拒绝复用已有同名服务网络")
        self._compose("up", "-d", "--force-recreate")
        self.service_containers = self.client.containers.list(
            all=True, filters={"label": f"com.docker.compose.project={self.compose_project}"})
        if not self.service_containers:
            raise RuntimeError("compose up 未产生任何服务容器")
        for container in self.service_containers:
            container.reload()
            labels = container.attrs["Config"].get("Labels", {})
            if labels.get("cairn.experiment.run_id") != self.run_id:
                raise RuntimeError("服务容器缺少 run 所有权标签")

    def create(self):
        image = self.client.images.get(self.image)
        if image.attrs.get("Os") != "linux" or image.attrs.get("Architecture") != "amd64":
            raise RuntimeError("缓存镜像不是 linux/amd64")
        self.image_identity = {"requested_digest": self.image, "image_id": image.id,
                               "repo_digests": image.attrs.get("RepoDigests", []), "platform": "linux/amd64"}
        self._up()
        # volume/gateway 沿用离线合同；worker 直接接入服务网络（不用 network_mode none）。
        for collection, names in ((self.client.volumes, [self.run_id + "-ipc"]),
                                  (self.client.containers, [self.run_id + "-gateway", self.run_id + "-worker"])):
            for name in names:
                try:
                    collection.get(name)
                except Exception as exc:
                    if getattr(exc, "status_code", None) != 404:
                        raise
                else:
                    raise RuntimeError("拒绝复用已有同名离线资源")
        volume_name = self.run_id + "-ipc"
        volume_labels = self.journal.plan("volume", volume_name, driver="local") if self.journal else self.labels
        self.volume = self.client.volumes.create(name=volume_name, labels=volume_labels, driver="local")
        self.resources.append(("volume", self.volume))
        if self.journal:
            self.journal.ready("volume", self.volume)
        common = dict(image=image.id, command=["sleep", "infinity"], detach=True,
            user="1000:1000", cap_drop=["ALL"], security_opt=["no-new-privileges:true"],
            platform="linux/amd64", pids_limit=256, mem_limit="2g", dns=["127.0.0.1"],
            sysctls={"net.ipv6.conf.all.disable_ipv6": "1"},
            environment={key: "" for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
                                             "http_proxy", "https_proxy", "all_proxy")})
        for role in ("gateway", "worker"):
            name = self.run_id + "-" + role
            labels = (self.journal.plan("container", name, image_id=image.id, volume=volume_name,
                                        rw=role == "gateway") if self.journal else self.labels)
            if role == "gateway":
                container = self.client.containers.create(name=name, labels=labels,
                    network_mode="none", volumes={self.volume.name: {"bind": IPC_DIRECTORY, "mode": "rw"}}, **common)
            else:
                container = self.client.containers.create(name=name, labels=labels,
                    network=self.service_network,
                    volumes={self.volume.name: {"bind": IPC_DIRECTORY, "mode": "ro"}}, **common)
            self.resources.append(("container", container))
            setattr(self, role, container)
            if self.journal:
                self.journal.ready("container", container)
            container.start()
        result = self.gateway.exec_run(["chmod", "0777", IPC_DIRECTORY], user="0")
        if result.exit_code:
            raise RuntimeError("模型 socket 目录初始化失败")
        self.inspect()
        return self

    def inspect(self):
        self.volume.reload()
        if (self.volume.attrs.get("Driver") != "local" or self.volume.attrs.get("Options")
                or any(self.volume.attrs.get("Labels", {}).get(k) != v for k, v in self.labels.items())):
            raise RuntimeError("专用 IPC volume 身份变化")
        network = self.client.networks.get(self.service_network)
        if not network.attrs.get("Internal"):
            raise RuntimeError("服务网络必须 internal，禁止外网出口")
        services = []
        for container in self.service_containers:
            container.reload()
            if set(container.attrs["NetworkSettings"]["Networks"]) != {self.service_network}:
                raise RuntimeError("服务容器网络边界变化")
            if not _no_published_ports(container):
                raise RuntimeError("服务容器禁止 host 端口发布")
            services.append({"container_id": container.id, "name": container.name,
                             "image": container.attrs["Config"].get("Image")})
        return {"image": self.image_identity, "policy": "offline-ipc-v1 + nyuctf-service-network",
                "network_mode": self.service_network, "worker": verify_service_container(
                    self.worker, volume_name=self.volume.name, worker=True, network_name=self.service_network),
                "gateway": verify_container(self.gateway, volume_name=self.volume.name, worker=False),
                "socket_volume": self.volume.name, "published_ports": [],
                "created_networks": [self.service_network], "service_network_internal": True,
                "service_containers": services, "cairn_server_exposed_to_worker": False,
                "provider": self.service_info and self.service_info["target_host"]}

    def cleanup(self):
        failures = []
        # 先移除自有容器（worker 仍连着服务网络会阻止网络删除），再 compose down --volumes。
        result = super().cleanup()
        compose_down = False
        try:
            self._compose("down", "--volumes", "--timeout", "10")
            compose_down = True
        except Exception as exc:
            failures.append({"kind": "compose-project", "id": self.compose_project, "error": str(exc)})
        # 服务容器/网络的遗留复检：任何 compose 项目遗留都算失败。
        remaining = list(result.get("remaining", []))
        try:
            leftovers = self.client.containers.list(
                all=True, filters={"label": f"com.docker.compose.project={self.compose_project}"})
            networks = [network for network in self.client.networks.list(names=[self.service_network])]
            for container in leftovers:
                failures.append({"kind": "container", "id": container.id, "error": "compose 服务容器遗留"})
            for network in networks:
                failures.append({"kind": "network", "id": network.id, "error": "compose 服务网络遗留"})
        except Exception as exc:
            failures.append({"kind": "docker-list", "id": self.compose_project, "error": str(exc)})
        return {**result, "remaining": result["remaining"] + [{"kind": row["kind"], "id": row["id"]} for row in failures],
                "errors": result["errors"] + failures,
                "passed": result["passed"] and not failures,
                "compose": {"project": self.compose_project, "down": compose_down}}
