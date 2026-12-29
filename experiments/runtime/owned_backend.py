"""只允许 Dispatcher 使用本 run 已验证的容器；保留原有执行与取消实现。"""

from cairn.dispatcher.runtime.containers import ContainerManager


class OwnedContainerManager(ContainerManager):
    experiment_container = True

    def __init__(self, config, descriptor, *, execution_trace=None, secrets=()):
        super().__init__(config)
        self.descriptor = descriptor
        from experiments.recording.observer import TraceSink
        self.execution_sink = TraceSink(execution_trace, secrets=secrets) if execution_trace else None

    def close(self):
        try:
            if getattr(self, "execution_sink", None):
                self.execution_sink.close()
        finally:
            super().close()

    def build_exec_process(self, container_name, env, command, **kwargs):
        process = super().build_exec_process(container_name, env, command, **kwargs)
        if self.execution_sink:
            original = process.start
            def start():
                result = original()
                self.execution_sink.emit("actual_driver_started", worker_id=env.get("EXPERIMENT_WORKER_ID"),
                    command=process.command, exec_id=process._exec_id,
                    parameters={k: env[k] for k in ("PI_MODEL", "PI_BASE_URL", "PI_PROVIDER_API", "PI_MODEL_CONTEXT_WINDOW", "EXPERIMENT_MAX_OUTPUT_TOKENS") if k in env})
                return result
            process.start = start
        return process

    def container_name(self, project_id):
        if project_id != self.descriptor["project_id"]:
            raise RuntimeError("Dispatcher 访问非本 run Project")
        return self.descriptor["worker_name"]

    def _require_container(self, name):
        if name != self.descriptor["worker_name"]:
            raise RuntimeError("Dispatcher 访问非本 run 容器")
        container = super()._require_container(name)
        container.reload()
        if container.id != self.descriptor["worker_id"] or any(
                container.labels.get(key) != value for key, value in self.descriptor["labels"].items()):
            raise RuntimeError("Worker 所有权校验失败")
        return container

    def ensure_running(self, project_id):
        name = self.container_name(project_id)
        container = self._require_container(name)
        if container.status != "running" or set(container.attrs["NetworkSettings"]["Networks"]) != {self.descriptor["network"]}:
            raise RuntimeError("Worker 生命周期或网络边界变化")
        if self.descriptor["network"] == "none":
            from experiments.runtime.offline_sandbox import verify_container
            verify_container(container, volume_name=self.descriptor["socket_volume"], worker=True)
        elif self.descriptor.get("socket_volume") and self.descriptor.get("service_network"):
            # NYU 服务模式：模型 socket volume 不变，worker 网络换成 per-run 服务网络。
            from experiments.runtime.service_sandbox import verify_service_container
            verify_service_container(container, volume_name=self.descriptor["socket_volume"],
                                     worker=True, network_name=self.descriptor["service_network"])
        return name

    def managed_container_names(self):
        return [self.descriptor["worker_name"]] if self.inspect_state(self.descriptor["worker_name"]) else []
