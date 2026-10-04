"""每 run 独立 Worker 与模型网关；不挂载宿主目录、题库或 Docker socket。"""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import re
import tarfile

from experiments.tasks.files import PUBLIC_FILES, checked_file


class FileSandbox:
    @property
    def network_name(self):
        return self.internal.name

    def __init__(self, client, *, run_id, image):
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", run_id):
            raise ValueError("sandbox run_id 非法")
        if not re.fullmatch(r"[^\s@]+@sha256:[0-9a-f]{64}", image):
            raise ValueError("Worker 镜像必须固定 digest")
        self.client, self.run_id, self.image = client, run_id, image
        self.labels = {"cairn.experiment.run_id": run_id, "cairn.experiment.component": "c2"}
        self.resources = []
        self.worker = self.gateway = self.internal = self.egress = None
        self.image_identity = None

    def create(self):
        # 只使用本地缓存；没有隐式拉取、构建或依赖安装。
        image = self.client.images.get(self.image)
        if image.attrs.get("Os") != "linux" or image.attrs.get("Architecture") != "amd64":
            raise RuntimeError("缓存镜像不是 linux/amd64")
        self.image_identity = {"requested_digest": self.image, "image_id": image.id,
                               "repo_digests": image.attrs.get("RepoDigests", []), "platform": "linux/amd64"}
        for suffix in ("internal", "egress"):
            if self.client.networks.list(names=[self.run_id + "-" + suffix]):
                raise RuntimeError("拒绝复用已有同名网络")
        for suffix in ("worker", "gateway"):
            try:
                self.client.containers.get(self.run_id + "-" + suffix)
            except Exception as exc:
                if getattr(exc, "status_code", None) != 404:
                    raise
            else:
                raise RuntimeError("拒绝复用已有同名容器")
        self.internal = self.client.networks.create(self.run_id + "-internal", driver="bridge", internal=True,
                                                    labels=self.labels, check_duplicate=True)
        self.resources.append(("network", self.internal))
        self.egress = self.client.networks.create(self.run_id + "-egress", driver="bridge", internal=False,
                                                  labels=self.labels, check_duplicate=True)
        self.resources.append(("network", self.egress))
        common = dict(image=image.id, command=["sleep", "infinity"], detach=True, labels=self.labels,
                      cap_drop=["ALL"], security_opt=["no-new-privileges:true"],
                      platform="linux/amd64", pids_limit=256, mem_limit="2g")
        self.gateway = self.client.containers.create(name=self.run_id + "-gateway", network=self.egress.name, **common)
        self.resources.append(("container", self.gateway))
        self.internal.connect(self.gateway, aliases=["model-proxy"])
        self.gateway.start()
        self.worker = self.client.containers.create(name=self.run_id + "-worker", network=self.internal.name, **common)
        self.resources.append(("container", self.worker))
        self.worker.start()
        return self

    def install_files(self, payload: Path, manifest, workspace, expected=None):
        if workspace != "/home/kali/workspace":
            raise ValueError("C2 工作目录必须是固定公开输入目录")
        if expected is not None:
            # 当前任务 resolve_task 冻结的 public_inputs 精确白名单
            if [dict(row) for row in manifest] != [dict(row) for row in expected]:
                raise ValueError("公开输入清单与任务冻结白名单不一致")
        elif (len(manifest) != len(PUBLIC_FILES) or {row.get("path") for row in manifest} != set(PUBLIC_FILES)):
            raise ValueError("C2 只接受两个公开输入的精确白名单")
        if any(set(row) != {"path", "size_bytes", "sha256"} for row in manifest):
            raise ValueError("公开输入清单行形状非法")
        archive = io.BytesIO()
        with tarfile.open(fileobj=archive, mode="w") as tar:
            for row in manifest:
                path = checked_file(Path(payload), row["path"])
                data = path.read_bytes()
                if hashlib.sha256(data).hexdigest() != row["sha256"] or len(data) != row["size_bytes"]:
                    raise ValueError("准备副本已被改写")
                entry = tarfile.TarInfo(row["path"])
                entry.size, entry.mode, entry.uid, entry.gid, entry.mtime = len(data), 0o444, 1000, 1000, 0
                tar.addfile(entry, io.BytesIO(data))
        if not self.worker.put_archive(workspace, archive.getvalue()):
            raise RuntimeError("Docker 导入失败")
        verified = []
        for row in manifest:
            raw, _ = self.worker.get_archive(str(PurePosixPath(workspace) / row["path"]))
            with tarfile.open(fileobj=io.BytesIO(b"".join(raw))) as tar:
                members = tar.getmembers()
                if len(members) != 1 or not members[0].isfile():
                    raise RuntimeError("容器公开输入不是唯一普通文件")
                data = tar.extractfile(members[0]).read()
            measured = {"path": row["path"], "size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
            if measured != row:
                raise RuntimeError("导入容器后字节校验失败")
            verified.append(measured)
        return verified

    def inspect(self):
        self.worker.reload()
        self.gateway.reload()
        self.internal.reload()
        self.egress.reload()
        worker_networks = set(self.worker.attrs["NetworkSettings"]["Networks"])
        if worker_networks != {self.internal.name} or not self.internal.attrs["Internal"]:
            raise RuntimeError("Worker 网络不满足 internal-only 条件")
        for container in (self.worker, self.gateway):
            if container.attrs.get("Mounts") or container.attrs["HostConfig"].get("PortBindings"):
                raise RuntimeError("禁止宿主挂载和端口发布")
        return {"image": self.image_identity, "worker_id": self.worker.id, "gateway_id": self.gateway.id,
                "worker_networks": sorted(worker_networks), "internal_network_id": self.internal.id,
                "egress_network_id": self.egress.id, "host_mounts": [], "published_ports": [],
                "cap_drop": ["ALL"], "security_opt": ["no-new-privileges:true"],
                "cairn_server_exposed_to_worker": False}

    def cleanup(self):
        failures, removed = [], []
        for kind, resource in reversed(self.resources):
            try:
                resource.reload()
                labels = resource.attrs.get("Config", {}).get("Labels", {}) if kind == "container" else resource.attrs.get("Labels", {})
                if any(labels.get(key) != value for key, value in self.labels.items()):
                    raise RuntimeError("资源所有权标签变化，拒绝删除")
                if kind == "container":
                    resource.remove(force=True, v=True)
                else:
                    resource.remove()
                removed.append({"kind": kind, "id": resource.id})
            except Exception as exc:
                if getattr(exc, "status_code", None) != 404:
                    failures.append({"kind": kind, "id": resource.id, "error_type": type(exc).__name__})
        remaining = []
        for kind, resource in self.resources:
            try:
                collection = {"container": self.client.containers, "network": self.client.networks,
                              "volume": self.client.volumes}[kind]
                collection.get(resource.id)
                remaining.append({"kind": kind, "id": resource.id})
            except Exception as exc:
                if getattr(exc, "status_code", None) != 404:
                    failures.append({"kind": kind, "id": resource.id, "error_type": type(exc).__name__})
        return {"passed": not failures and not remaining, "removed": removed, "remaining": remaining, "errors": failures}
