"""C5 全离线边界：两个无网络 namespace，只共享模型 Unix socket。"""

from experiments.runtime.file_sandbox import FileSandbox

IPC_DIRECTORY = "/run/cairn-ipc"
SOCKET_PATH = IPC_DIRECTORY + "/model.sock"


def verify_container(container, *, volume_name, worker):
    container.reload()
    attrs, host = container.attrs, container.attrs["HostConfig"]
    networks = attrs["NetworkSettings"]["Networks"]
    mounts = attrs.get("Mounts", [])
    if (host.get("NetworkMode") != "none" or set(networks) != {"none"}
            or any(row.get("IPAddress") or row.get("GlobalIPv6Address") for row in networks.values())
            or host.get("PortBindings") or attrs["NetworkSettings"].get("Ports")):
        raise RuntimeError("离线容器网络或端口边界变化")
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
        raise RuntimeError("离线容器权限或资源边界变化")
    return {"container_id": container.id, "network_mode": "none", "networks": networks,
            "mounts": mounts, "host_config": {key: host.get(key) for key in
                ("CapDrop", "CapAdd", "Privileged", "SecurityOpt", "PidsLimit", "Memory", "Sysctls", "Dns", "PidMode", "IpcMode")}}


class OfflineFileSandbox(FileSandbox):
    network_name = "none"

    def __init__(self, *args, journal=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.labels["cairn.experiment.component"] = "c5-offline"
        self.volume = None
        self.journal = journal
        if journal:
            self.labels = journal.labels

    def create(self):
        image = self.client.images.get(self.image)
        if image.attrs.get("Os") != "linux" or image.attrs.get("Architecture") != "amd64":
            raise RuntimeError("缓存镜像不是 linux/amd64")
        self.image_identity = {"requested_digest": self.image, "image_id": image.id,
                               "repo_digests": image.attrs.get("RepoDigests", []), "platform": "linux/amd64"}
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
        common = dict(image=image.id, command=["sleep", "infinity"],
            network_mode="none", user="1000:1000", detach=True, cap_drop=["ALL"],
            security_opt=["no-new-privileges:true"], platform="linux/amd64", pids_limit=256,
            mem_limit="2g", dns=["127.0.0.1"], sysctls={"net.ipv6.conf.all.disable_ipv6": "1"},
            environment={key: "" for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")})
        for role in ("gateway", "worker"):
            name = self.run_id + "-" + role
            labels = self.journal.plan("container", name, image_id=image.id, volume=volume_name, rw=role == "gateway") if self.journal else self.labels
            container = self.client.containers.create(name=name, labels=labels,
                volumes={self.volume.name: {"bind": IPC_DIRECTORY, "mode": "ro" if role == "worker" else "rw"}}, **common)
            self.resources.append(("container", container))
            setattr(self, role, container)
            if self.journal:
                self.journal.ready("container", container)
            container.start()
        # 新 volume 初始由 root 持有；仅 Gateway 有写挂载，Worker 无法改目录/socket。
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
        return {"image": self.image_identity, "policy": "offline-ipc-v1", "network_mode": "none",
                "worker": verify_container(self.worker, volume_name=self.volume.name, worker=True),
                "gateway": verify_container(self.gateway, volume_name=self.volume.name, worker=False),
                "socket_volume": self.volume.name, "published_ports": [], "created_networks": [],
                "cairn_server_exposed_to_worker": False, "provider": "local-fixture"}
