from __future__ import annotations

import base64
import io
import logging
from pathlib import PurePosixPath
import tarfile
import threading
import uuid

import docker
from docker.errors import APIError, DockerException, NotFound
from docker.models.containers import Container

from cairn.dispatcher.config import ContainerConfig
from cairn.dispatcher.runtime.process import ManagedProcess

LOG = logging.getLogger(__name__)


class ContainerReadError(RuntimeError):
    """容器读取的传输层失败，与文件内容损坏区分开。

    台账 store 对读到的非法文档会隔离原文件并从空文档重建；传输截断若被误判为
    文档损坏，就会把健康台账清掉。所以这里带上可判定的传输特征。
    """

    def __init__(self, container_name: str, path: str, payload: bytes, reason: str):
        self.container_name = container_name
        self.path = path
        self.payload_length = len(payload)
        self.payload_mod4 = len(payload) % 4
        self.reason = reason
        super().__init__(
            f"container read truncated or contaminated container={container_name} path={path} "
            f"bytes={self.payload_length} mod4={self.payload_mod4} reason={reason}")


class ContainerManager:
    _PREFIX = "cairn-dispatch-"

    def __init__(self, config: ContainerConfig):
        self._config = config
        self._client = docker.from_env()
        self._ensure_running_locks: dict[str, threading.Lock] = {}
        self._ensure_running_locks_guard = threading.Lock()

    def close(self) -> None:
        self._client.close()

    def container_name(self, project_id: str) -> str:
        sanitized = project_id.replace("/", "-")
        return f"{self._PREFIX}{sanitized}"

    def ensure_running(self, project_id: str) -> str:
        name = self.container_name(project_id)
        with self._ensure_running_lock(name):
            return self._ensure_running_locked(project_id, name)

    def _ensure_running_locked(self, project_id: str, name: str) -> str:
        state = self.inspect_state(name)
        if state == "running":
            LOG.debug("container already running project=%s container=%s", project_id, name)
            return name
        if state is not None:
            LOG.info("starting existing container project=%s container=%s state=%s", project_id, name, state)
            self._start_existing(name)
            return name
        LOG.info("creating container project=%s container=%s image=%s", project_id, name, self._config.image)
        try:
            self._client.containers.run(
                self._config.image,
                ["sleep", "infinity"],
                detach=True,
                name=name,
                network_mode=self._config.network_mode,
                cap_add=self._config.cap_add or None,
            )
            LOG.info("created container project=%s container=%s", project_id, name)
            return name
        except APIError as exc:
            if not self._is_name_conflict(exc):
                raise RuntimeError(f"failed to create container {name}: {exc}") from exc
        LOG.info("container name conflict, reusing existing container project=%s container=%s", project_id, name)
        state = self.inspect_state(name)
        if state == "running":
            return name
        if state is not None:
            LOG.info("starting conflicted existing container project=%s container=%s state=%s", project_id, name, state)
            self._start_existing(name)
            return name
        raise RuntimeError(f"failed to create container {name}")

    def _ensure_running_lock(self, name: str) -> threading.Lock:
        with self._ensure_running_locks_guard:
            lock = self._ensure_running_locks.get(name)
            if lock is None:
                lock = threading.Lock()
                self._ensure_running_locks[name] = lock
            return lock

    def inspect_state(self, name: str) -> str | None:
        container = self._get_container(name)
        if container is None:
            return None
        try:
            container.reload()
        except DockerException as exc:
            raise RuntimeError(f"failed to inspect container {name}: {exc}") from exc
        state = container.attrs.get("State", {}).get("Status")
        return str(state) if state else None

    def cleanup_completed(self, project_id: str) -> bool:
        name = self.container_name(project_id)
        state = self.inspect_state(name)
        if state is None:
            return True
        container = self._require_container(name)
        if self._config.completed_action == "remove":
            LOG.info("removing completed project container project=%s container=%s", project_id, name)
            try:
                container.remove(force=True)
            except NotFound:
                return True
            except DockerException as exc:
                LOG.warning("failed to remove container=%s error=%s", name, exc)
                return False
            return self.inspect_state(name) is None
        elif state == "running":
            LOG.info("stopping completed project container project=%s container=%s", project_id, name)
            try:
                container.stop(timeout=1)
            except NotFound:
                return True
            except DockerException as exc:
                LOG.warning("failed to stop container=%s error=%s", name, exc)
                return False
            return self.inspect_state(name) != "running"
        return True

    def cleanup_stopped(self, project_id: str) -> bool:
        name = self.container_name(project_id)
        state = self.inspect_state(name)
        if state != "running":
            return True
        LOG.info("stopping stopped project container project=%s container=%s", project_id, name)
        container = self._require_container(name)
        try:
            container.stop(timeout=1)
        except NotFound:
            return True
        except DockerException as exc:
            LOG.warning("failed to stop stopped project container=%s error=%s", name, exc)
            return False
        return self.inspect_state(name) != "running"

    def cleanup_orphan(self, name: str) -> bool:
        state = self.inspect_state(name)
        if state is None:
            return True
        LOG.info("removing orphan project container container=%s state=%s", name, state)
        container = self._require_container(name)
        try:
            container.remove(force=True)
        except NotFound:
            return True
        except DockerException as exc:
            LOG.warning("failed to remove orphan container=%s error=%s", name, exc)
            return False
        return self.inspect_state(name) is None

    def managed_container_names(self) -> list[str]:
        try:
            containers = self._client.containers.list(all=True)
        except DockerException as exc:
            LOG.warning("failed to list managed containers error=%s", exc)
            return []
        return sorted(container.name for container in containers if container.name.startswith(self._PREFIX))

    def needs_completed_cleanup(self, project_id: str) -> bool:
        name = self.container_name(project_id)
        state = self.inspect_state(name)
        if state is None:
            return False
        if self._config.completed_action == "remove":
            return True
        return state == "running"

    def needs_orphan_cleanup(self, name: str) -> bool:
        return self.inspect_state(name) is not None

    def needs_stopped_cleanup(self, project_id: str) -> bool:
        return self.inspect_state(self.container_name(project_id)) == "running"

    def build_exec_process(
        self,
        container_name: str,
        env: dict[str, str],
        command: list[str],
        timeout_seconds: int | None = None,
        kill_after_seconds: int = 5,
        on_stdout=None,
    ) -> ManagedProcess:
        container = self._require_container(container_name)
        argv: list[str] = []
        if timeout_seconds is not None:
            argv.extend(
                [
                    "timeout",
                    "-k",
                    f"{kill_after_seconds}s",
                    f"{timeout_seconds}s",
                ]
            )
        argv.extend(command)
        return ManagedProcess(container, argv, env, on_stdout=on_stdout)

    def write_text_file(self, container_name: str, path: str, content: str) -> None:
        archive_path, archive = self._text_file_archive(path, content)
        container = self._require_container(container_name)
        try:
            ok = container.put_archive(archive_path, archive)
        except DockerException as exc:
            raise RuntimeError(f"failed to write container file {path}: {exc}") from exc
        if not ok:
            raise RuntimeError(f"failed to write container file {path}")

    def append_bytes(self, container_name: str, path: str, payload: bytes) -> None:
        encoded = base64.b64encode(payload).decode("ascii")
        script = 'mkdir -p -- "$(dirname -- "$1")" && printf %s "$2" | base64 -d >> "$1"'
        self._exec(container_name, ["/bin/sh", "-lc", script, "sh", path, encoded])

    # worker 容器的 exec 以镜像 USER（kali, uid 1000）运行；put_archive 由 daemon
    # 以 root 落盘。要让 exec 能 rename，tar 条目必须显式标 kali 属主——否则
    # 中间目录归 root:0755，os.replace 报 EACCES（round5 pilot 首跑实测）。
    EXEC_UID = 1000
    EXEC_USER = "kali"

    def _owned_file_archive(self, path: str, content: str) -> tuple[str, bytes]:
        """kali 属主的 tar：目录与文件条目都标 uid/gid 1000，可被 exec rename。"""
        target = PurePosixPath(path)
        if not target.is_absolute() or target.name in ("", ".", ".."):
            raise ValueError(f"container file path must be absolute: {path}")
        parts = target.parts[1:]
        if not parts or any(part in ("", ".", "..") for part in parts):
            raise ValueError(f"invalid container file path: {path}")
        if len(parts) == 1:
            archive_path, archive_parts = "/", parts
        else:
            archive_path, archive_parts = f"/{parts[0]}", parts[1:]
        payload = content.encode("utf-8")
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode="w") as archive:
            parent = ""
            for part in archive_parts[:-1]:
                parent = f"{parent}/{part}" if parent else part
                # 隐藏中间目录逐级声明为 kali 属主（仅首次创建时生效，幂等）。
                info = tarfile.TarInfo(parent)
                info.type = tarfile.DIRTYPE
                info.mode = 0o755
                info.uid = info.gid = self.EXEC_UID
                info.uname = info.gname = self.EXEC_USER
                archive.addfile(info)
            file_name = "/".join(archive_parts)
            info = tarfile.TarInfo(file_name)
            info.size = len(payload)
            info.mode = 0o644
            info.uid = info.gid = self.EXEC_UID
            info.uname = info.gname = self.EXEC_USER
            archive.addfile(info, io.BytesIO(payload))
        return archive_path, stream.getvalue()

    @staticmethod
    def _replacement_temporary(path: str) -> str:
        """同一路径的并发替换各用自己的临时名，避免后一次把先一次的临时文件换走。"""
        target = PurePosixPath(path)
        return str(target.parent / f".{target.name}.{uuid.uuid4().hex}.new")

    def replace_file(self, container_name: str, path: str, content: str) -> None:
        """临时文件 + 原子 rename：读者要么看到完整旧版，要么看到完整新版。"""
        temporary = self._replacement_temporary(path)
        archive_path, archive = self._owned_file_archive(temporary, content)
        container = self._require_container(container_name)
        try:
            ok = container.put_archive(archive_path, archive)
        except DockerException as exc:
            raise RuntimeError(f"failed to write container file {temporary}: {exc}") from exc
        if not ok:
            raise RuntimeError(f"failed to write container file {temporary}")
        script = (
            'python3 -c "import os,sys;'
            "fd=os.open(sys.argv[1],os.O_RDONLY);os.fsync(fd);os.close(fd);"
            'os.replace(sys.argv[1],sys.argv[2])" "$1" "$2"'
        )
        self._exec(container_name, ["/bin/sh", "-lc", script, "sh", temporary, path])

    def move_file(self, container_name: str, source: str, destination: str) -> None:
        script = 'mkdir -p -- "$(dirname -- "$2")" && mv -- "$1" "$2"'
        self._exec(container_name, ["/bin/sh", "-lc", script, "sh", source, destination])

    def read_bytes(self, container_name: str, path: str) -> bytes:
        script = 'if [ -f "$1" ]; then base64 -w0 "$1"; printf \'\\n#END\\n\'; fi'
        output = self._exec(container_name, ["/bin/sh", "-lc", script, "sh", path])
        if not output.strip():
            return b""
        # 结束哨兵必须存在：exec attach 流被 docker-py 静默截断时，退出码仍来自
        # 另一次 exec_inspect，所以短读会伪装成成功。b64decode(validate=False)
        # 只在残余长度 ≡ 1 (mod 4) 时抛错，约四分之三的截断会静默解出一段残缺
        # JSON，进而被 store 的隔离策略当成文档损坏、把健康台账清空重建。
        payload = output.rstrip(b"\n")
        if not payload.endswith(b"#END"):
            raise ContainerReadError(
                container_name, path, payload, reason="missing terminator")
        body = payload[:-4].strip()
        try:
            return base64.b64decode(body, validate=True)
        except ValueError as exc:
            raise ContainerReadError(
                container_name, path, body, reason=f"base64: {exc}") from exc

    def _exec(self, container_name: str, command: list[str]) -> bytes:
        container = self._require_container(container_name)
        try:
            result = container.exec_run(command, stdout=True, stderr=True, demux=True)
        except DockerException as exc:
            raise RuntimeError(f"container exec failed container={container_name}: {exc}") from exc
        code = result.exit_code if hasattr(result, "exit_code") else result[0]
        output = result.output if hasattr(result, "output") else result[1]
        stdout, stderr = self._demuxed(output)
        if code not in (0, None):
            raise RuntimeError(
                f"container exec failed container={container_name} code={code}"
                f" stderr={stderr.decode('utf-8', errors='replace')[:500]}")
        return stdout

    @staticmethod
    def _demuxed(output) -> tuple[bytes, bytes]:
        if isinstance(output, tuple):
            stdout, stderr = output
        else:
            stdout, stderr = output, b""
        if isinstance(stdout, str):
            stdout = stdout.encode("utf-8")
        if isinstance(stderr, str):
            stderr = stderr.encode("utf-8")
        return stdout or b"", stderr or b""

    def _start_existing(self, name: str) -> None:
        LOG.debug("starting container=%s", name)
        container = self._require_container(name)
        try:
            container.start()
            return
        except DockerException as exc:
            if self.inspect_state(name) == "running":
                return
            raise RuntimeError(f"failed to start container {name}: {exc}") from exc

    def _get_container(self, name: str) -> Container | None:
        try:
            return self._client.containers.get(name)
        except NotFound:
            return None
        except DockerException as exc:
            raise RuntimeError(f"failed to get container {name}: {exc}") from exc

    def _require_container(self, name: str) -> Container:
        container = self._get_container(name)
        if container is None:
            raise RuntimeError(f"container not found: {name}")
        return container

    @staticmethod
    def _is_name_conflict(exc: APIError) -> bool:
        status_code = getattr(getattr(exc, "response", None), "status_code", None)
        explanation = str(getattr(exc, "explanation", "") or exc)
        return status_code == 409 or "is already in use" in explanation

    @staticmethod
    def _text_file_archive(path: str, content: str) -> tuple[str, bytes]:
        target = PurePosixPath(path)
        if not target.is_absolute() or target.name in ("", ".", ".."):
            raise ValueError(f"container file path must be absolute: {path}")
        parts = target.parts[1:]
        if not parts or any(part in ("", ".", "..") for part in parts):
            raise ValueError(f"invalid container file path: {path}")
        if len(parts) == 1:
            archive_path = "/"
            archive_parts = parts
        else:
            archive_path = f"/{parts[0]}"
            archive_parts = parts[1:]

        payload = content.encode("utf-8")
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode="w") as archive:
            parent = ""
            for part in archive_parts[:-1]:
                parent = f"{parent}/{part}" if parent else part
                info = tarfile.TarInfo(parent)
                info.type = tarfile.DIRTYPE
                info.mode = 0o755
                archive.addfile(info)

            file_name = "/".join(archive_parts)
            info = tarfile.TarInfo(file_name)
            info.size = len(payload)
            info.mode = 0o644
            archive.addfile(info, io.BytesIO(payload))
        return archive_path, stream.getvalue()
