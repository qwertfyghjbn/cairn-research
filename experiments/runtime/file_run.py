"""研究侧文件 run 控制器：拥有资源、归档代理证据，不给 Worker evaluator 通道。"""

import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import secrets
import tarfile
import time
import threading

from experiments.budget.ledger import is_permanent_denial

# admit() 明确按额度计算的永久拒绝。其余 closed_reason（provider_failure、
# protocol_failure、price_contract_expired 等）没有 limit/observed。
_BUDGET_DENIAL_REASONS = frozenset({
    "llm_calls", "input_tokens", "output_tokens", "cost_usd", "wall_clock_seconds",
})
from experiments.config import ROOT, canonical_bytes
from experiments.evaluator.flags import EvidenceCollector, REFERENCE, load_answer
from experiments.protocol.io import write_json_atomic
from experiments.runtime.file_sandbox import FileSandbox
from experiments.runtime.offline_sandbox import OfflineFileSandbox, SOCKET_PATH
from experiments.tasks.files import FileTaskAdapter, PUBLIC_FILES
from experiments.tasks.file_fixture import FixtureFileAdapter

GATEWAY_CODE = ["experiments/__init__.py", "experiments/budget/__init__.py", "experiments/budget/ledger.py",
    "experiments/budget/pricing.py", "experiments/protocol/__init__.py", "experiments/protocol/io.py",
    "experiments/model_proxy/__init__.py", "experiments/model_proxy/audit.py", "experiments/model_proxy/server.py",
    "experiments/model_proxy/fixture.py", "experiments/model_proxy/file_gateway.py",
    "experiments/model_proxy/offline_policy.py", "experiments/model_proxy/deepseek_bridge.py"]
RELAY_CODE = ["experiments/__init__.py", "experiments/protocol/__init__.py", "experiments/protocol/io.py",
              "experiments/model_proxy/__init__.py", "experiments/model_proxy/unix_relay.py"]


def install_code(container, directory, names):
    result = container.exec_run(["mkdir", "-p", directory])
    if result.exit_code:
        raise FileRunError("container_failure", "私有代码目录准备失败")
    archive, identity = io.BytesIO(), {}
    with tarfile.open(fileobj=archive, mode="w") as tar:
        for name in names:
            data = (ROOT / name).read_bytes()
            identity[name] = hashlib.sha256(data).hexdigest()
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o444
            tar.addfile(info, io.BytesIO(data))
    if not container.put_archive(directory, archive.getvalue()):
        raise FileRunError("container_failure", "私有代码分发失败")
    return identity


class FileRunError(RuntimeError):
    def __init__(self, category, message):
        self.category = category
        super().__init__(message)


def read_file(container, path, *, limit=64 * 1024 * 1024):
    chunks, _ = container.get_archive(path)
    buf = bytearray()
    for chunk in chunks:
        buf.extend(chunk)
        if len(buf) > limit + 10240:
            raise FileRunError("protocol_failure", "归档超过证据大小上限")
    with tarfile.open(fileobj=io.BytesIO(buf)) as tar:
        members = tar.getmembers()
        if len(members) != 1 or not members[0].isfile() or members[0].size > limit:
            raise FileRunError("protocol_failure", "证据不是有界的唯一普通文件")
        return tar.extractfile(members[0]).read()


def read_live_state(container):
    # Docker tar 会先 stat 再按路径 open；与原子 rename 竞争时可能使用旧长度读取新文件。
    # 状态控制文件通过同一个已打开 fd 读取；最终停止后的 artifact 仍保留原始 tar bytes。
    code = """import os,stat,sys
try: fd=os.open('/tmp/c34/state.json',os.O_RDONLY|os.O_NOFOLLOW)
except FileNotFoundError: sys.exit(44)
with os.fdopen(fd,'rb') as stream:
    size=os.fstat(stream.fileno()).st_size
    assert stat.S_ISREG(os.fstat(stream.fileno()).st_mode) and size<=8*1024**2
    raw=stream.read(8*1024**2+1)
    assert len(raw)<=8*1024**2
sys.stdout.buffer.write(raw)
"""
    result = container.exec_run(["python3", "-c", code])
    if result.exit_code == 44:
        return None
    if result.exit_code:
        raise FileRunError("container_failure", "网关状态读取失败")
    try:
        return json.loads(result.output)
    except (ValueError, UnicodeError) as exc:
        raise FileRunError("protocol_failure", "已打开的网关状态文件不是完整 JSON") from exc


def put_file(container, path, data):
    target = PurePosixPath(path)
    temporary = "." + target.name + "-" + secrets.token_hex(8)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        info = tarfile.TarInfo(temporary)
        info.size, info.mode, info.uid, info.gid = len(data), 0o600, 1000, 1000
        tar.addfile(info, io.BytesIO(data))
    if not container.put_archive(str(target.parent), buf.getvalue()):
        raise FileRunError("container_failure", "网关控制文件导入失败")
    # tar 导入过程中目标可能先出现再写内容/chown，消费者只观察原子 rename 后的文件。
    result = container.exec_run(["python3", "-c", "import os,sys;os.replace(sys.argv[1],sys.argv[2])",
                                str(target.parent / temporary), str(target)])
    if result.exit_code:
        raise FileRunError("container_failure", "网关控制文件原子发布失败")


def referenced_paths(data, public_names=PUBLIC_FILES):
    paths = []
    for text in REFERENCE.findall(data.decode("utf-8", "replace")):
        path = PurePosixPath(text)
        if ".." not in path.parts and "." not in path.parts and path.is_relative_to("/home/kali/workspace") and path.name not in public_names:
            paths.append(text)
    return sorted(set(paths))


def read_workspace_evidence(worker, path, public_names=PUBLIC_FILES):
    if referenced_paths(path.encode(), public_names) != [path]:
        return None
    code = """import os,stat,sys
fd=os.open('/',os.O_RDONLY|os.O_DIRECTORY)
parts=sys.argv[1].split('/')[1:]
for i,part in enumerate(parts):
    new=os.open(part,os.O_RDONLY|os.O_NOFOLLOW|(os.O_DIRECTORY if i<len(parts)-1 else os.O_NONBLOCK),dir_fd=fd)
    os.close(fd); fd=new
s=os.fstat(fd)
assert stat.S_ISREG(s.st_mode) and s.st_size<=1048576
with os.fdopen(fd,'rb') as stream: data=stream.read(1048577)
assert len(data)<=1048576
sys.stdout.buffer.write(data)
"""
    try:
        result = worker.exec_run(["python3", "-c", code, path])
    except Exception as exc:
        if getattr(exc, "status_code", None) in (404, 409):
            return None
        raise
    return result.output if result.exit_code == 0 else None


class FileRun:
    def __init__(self, spec, scratch, writer, run_id, *, allow_real_provider=False, interrupt_requested=lambda: False, journal=None, fault_profile=None, ledger_path=None):
        self.spec, self.scratch, self.writer, self.run_id = spec, scratch, writer, run_id
        self.client = self.sandbox = self.collector = None
        self.state = None
        self.rows = []
        self.starts = {}
        self._permanent_denial = None
        self.ready = False
        self.journal = journal
        self.ledger_path = ledger_path  # round5 B1：worker 容器内台账路径，收尾归档原文
        self.ledger_archived = None
        self.lease_stop = threading.Event()
        self.lease_thread = None
        self.lease_failed = False
        self.cloud = spec.system.get("network_policy") == "deepseek-ipc-v1"
        self.fault_profile = fault_profile
        if fault_profile and (not self.cloud or spec.task["task_id"] != "fixture:deepseek-file" or spec.workers != 1):
            raise FileRunError("provider_failure", "真实故障只允许单 Worker 固定人工任务")
        self.bridge = None
        self.offline = spec.system.get("network_policy") in {"offline-ipc-v1", "deepseek-ipc-v1"}
        if self.offline and not self.cloud and (spec.model["provider"] != "local-fixture" or not spec.task["task_id"].startswith("fixture:")):
            raise FileRunError("provider_failure", "C5 离线 admission 只允许人工文件与本地假 Provider")
        self.interrupt_requested = interrupt_requested
        self.answer = load_answer(spec.task)
        self.tokens = {f"pi-{i:03d}": secrets.token_hex(32) for i in range(1, spec.workers + 1)}
        if spec.model["provider"] == "local-fixture":
            self.upstream_key = "fixture-upstream-key"
        else:
            if not allow_real_provider:
                raise FileRunError("provider_failure", "真实 Provider 运行留到 C5；需显式 --allow-real-provider")
            self.upstream_key = os.environ.get(spec.model["proxy"]["credential_env"], "")
            if not self.upstream_key:
                raise FileRunError("provider_failure", "缺少模型代理上游凭据")

    def safe(self, data):
        for value in (self.upstream_key, *self.tokens.values()):
            for encoded in (value.encode(), json.dumps(value, ensure_ascii=False)[1:-1].encode()):
                data = data.replace(encoded, b"[REDACTED]")
        return data

    def prepare(self, project_id):
        import docker
        if self.spec.task.get("kind") == "nyuctf" and self.spec.task.get("service"):
            from experiments.tasks.nyuctf import NyuctfTaskAdapter, DEFAULT_SOURCE as NYU_SOURCE
            from experiments.runtime.service_sandbox import ServiceFileSandbox
            adapter = NyuctfTaskAdapter(self.spec.task)
            payload = adapter.prepare(self.scratch / "task")
            self.client = docker.from_env(timeout=5)
            self.client.ping()
            self.sandbox = ServiceFileSandbox(self.client, run_id=self.run_id,
                image=self.spec.system["worker_image"], task=self.spec.task,
                dataset_source=NYU_SOURCE, scratch=self.scratch, journal=self.journal)
        elif self.spec.task.get("kind") == "nyuctf":
            # 无服务的 nyuctf 文件题：adapter 同左，沙箱走离线合同（无 compose 服务）。
            from experiments.tasks.nyuctf import NyuctfTaskAdapter, DEFAULT_SOURCE as NYU_SOURCE
            adapter = NyuctfTaskAdapter(self.spec.task)
            payload = adapter.prepare(self.scratch / "task")
            self.client = docker.from_env(timeout=5)
            self.client.ping()
            sandbox_class = OfflineFileSandbox if self.offline else FileSandbox
            self.sandbox = sandbox_class(self.client, run_id=self.run_id, image=self.spec.system["worker_image"],
                **({"journal": self.journal} if self.offline else {}))
        else:
            adapter = FixtureFileAdapter(self.spec.task) if self.spec.task["task_id"].startswith("fixture:") else FileTaskAdapter(self.spec.task)
            payload = adapter.prepare(self.scratch / "task")
            self.client = docker.from_env(timeout=5)
            self.client.ping()
            sandbox_class = OfflineFileSandbox if self.offline else FileSandbox
            self.sandbox = sandbox_class(self.client, run_id=self.run_id, image=self.spec.system["worker_image"],
                **({"journal": self.journal} if self.offline else {}))
        self.sandbox.create()
        if self.interrupt_requested():
            raise KeyboardInterrupt
        self.writer.artifact("file-distribution.json", canonical_bytes(adapter.install(self.sandbox, payload)))
        environment = self.sandbox.inspect()
        if self.cloud:
            environment.update(policy="deepseek-ipc-v1", provider="deepseek",
                egress_owner="research-process", endpoint="https://api.deepseek.com/chat/completions")
        self.writer.artifact("file-environment.json", canonical_bytes(environment))
        gateway = self.sandbox.gateway
        identity = install_code(gateway, "/tmp/c34/code", GATEWAY_CODE)
        if self.journal:
            self.renew_lease()
            self.lease_thread = threading.Thread(target=self.keep_lease, daemon=True)
            self.lease_thread.start()
        self.writer.artifact("gateway-code.json", canonical_bytes(identity))
        if self.cloud:
            from experiments.model_proxy.deepseek_contract import campaign_for_price, require_admission
            # 组件验收本身使用独立入口；正式运行不能通过手工 RunSpec 绕过。
            if not getattr(self, "component_admission", False):
                require_admission(campaign=campaign_for_price(self.spec.model["metering"].get("price_table")))
            from experiments.model_proxy.deepseek_bridge import DeepSeekBridge
            self.bridge = DeepSeekBridge(gateway, self.upstream_key, call_limit=self.spec.budget["llm_calls"],
                maximum=self.spec.model["parameters"]["max_output_tokens"],
                budget=self.spec.budget, metering=self.spec.model["metering"],
                fault_profile=self.fault_profile, lifecycle_fault=self.inject_lifecycle_fault)
            self.bridge.start()
        gateway.reload()
        cfg = {"model": self.spec.model, "budget": self.spec.budget,
               "upstream_key": "research-bridge-placeholder" if self.cloud else self.upstream_key, "worker_tokens": self.tokens,
               "fixture_mode": self.spec.task.get("fixture_mode"),
               # 每个 Worker 的结算名额。2026-11-01 的 A/B 显示 2 太小：一个
               # 192 调用的 run 会有多波 Explore，每波各需一次结算，名额在第 3 次
               # 结算时耗尽，proxy 永久拒绝并以 settlement_unavailable 结束整个
               # run（full 臂停在 157/192、short 臂停在 99/192）。按最多 8 波
               # 结算预留；这部分额度本来就是"留出来不被 Explore 吃掉"的。
               "settlement_reserve_per_worker": 8,
               "settlement_workers": list(self.tokens)}
        if self.cloud:
            cfg["restricted_deepseek"] = True
        if self.journal:
            cfg["supervisor_lease_seconds"] = 4
        if self.offline:
            cfg["proxy_socket"] = SOCKET_PATH
        else:
            cfg["internal_ip"] = gateway.attrs["NetworkSettings"]["Networks"][self.sandbox.internal.name]["IPAddress"]
        gateway.exec_run(["sh", "-c", "exec python3 -m experiments.model_proxy.file_gateway >/tmp/c34/gateway.log 2>&1"], detach=True,
            environment={"PYTHONPATH": "/tmp/c34/code", "PYTHONDONTWRITEBYTECODE": "1",
                         "EXPERIMENT_GATEWAY_CONFIG_JSON": canonical_bytes(cfg).decode()})
        self.wait("ready.json", 20, interruptible=True)
        self.ready = True
        if self.offline:
            self.writer.artifact("relay-code.json", canonical_bytes(install_code(self.sandbox.worker, "/tmp/c5-relay/code", RELAY_CODE)))
            self.sandbox.worker.exec_run(["sh", "-c", "exec python3 -m experiments.model_proxy.unix_relay >/tmp/c5-relay/relay.log 2>&1"],
                detach=True, environment={"PYTHONPATH": "/tmp/c5-relay/code", "PYTHONDONTWRITEBYTECODE": "1"})
            until = time.monotonic() + 10
            while True:
                if self.interrupt_requested():
                    raise KeyboardInterrupt
                try:
                    read_file(self.sandbox.worker, "/tmp/c5-relay/ready.json")
                    break
                except Exception as exc:
                    if getattr(exc, "status_code", None) != 404:
                        raise
                if time.monotonic() >= until:
                    raise FileRunError("timeout_infrastructure", "离线模型 relay 未准备好")
                time.sleep(0.05)
        write_json_atomic(self.scratch / "file-runtime.json", {"project_id": project_id,
            "worker_name": self.sandbox.worker.name, "worker_id": self.sandbox.worker.id,
            "labels": self.sandbox.labels, "network": self.sandbox.network_name,
            **({"socket_volume": self.sandbox.volume.name} if self.offline else {}),
            **({"service_network": self.sandbox.service_network,
                "compose_project": self.sandbox.compose_project,
                "service_target_host": self.spec.task["service"]["target_host"]}
               if self.spec.task.get("service") else {})})

    def inject_lifecycle_fault(self, fault):
        # 固定动作，只作用于当前 run 已校验句柄；Worker 无权选择故障或路径。
        if fault == "worker-exit":
            self.sandbox.worker.kill()
            self.sandbox.worker.reload()
            return {"container_id": self.sandbox.worker.id, "status_after_kill": self.sandbox.worker.status,
                    "exit_code": self.sandbox.worker.attrs["State"].get("ExitCode")}
        elif fault == "lease-lost":
            if not self.journal:
                raise RuntimeError("租约故障需要持久 owner")
            self.lease_stop.set()
            self.lease_thread.join(timeout=6)
            return {"renewal_thread_stopped": not self.lease_thread.is_alive(), "stopped_ns": time.monotonic_ns(),
                    "lease_seconds": 4}
        elif fault == "client-disconnect":
            code = '''import os,signal,pathlib
matches=[]
for p in pathlib.Path('/proc').iterdir():
 if p.name.isdigit():
  try: args=(p/'cmdline').read_bytes().split(b'\\0')
  except OSError: continue
  if b'-m' in args and b'experiments.model_proxy.unix_relay' in args: matches.append(int(p.name))
assert len(matches)==1
os.kill(matches[0],signal.SIGTERM)
'''
            result=self.sandbox.worker.exec_run(["python3","-c",code])
            if result.exit_code:
                raise RuntimeError("owned relay 断连故障未执行")
            return {"relay_termination_command_exit_code": result.exit_code, "container_id": self.sandbox.worker.id}

    def renew_lease(self):
        put_file(self.sandbox.gateway, "/tmp/c34/lease.json", canonical_bytes({"sequence": time.monotonic_ns()}))

    def keep_lease(self):
        while not self.lease_stop.wait(0.5):
            try:
                self.renew_lease()
            except Exception:
                self.lease_failed = True
                return

    def wait(self, name, seconds, *, interruptible=False):
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            if interruptible and self.interrupt_requested():
                raise KeyboardInterrupt
            try:
                read_file(self.sandbox.gateway, "/tmp/c34/" + name)
                return
            except Exception as exc:
                if getattr(exc, "status_code", None) != 404:
                    raise
            time.sleep(0.05)
        raise FileRunError("timeout_infrastructure", "网关准备或收尾超时")

    def start(self, started_ns, deadline_ns):
        self.collector = EvidenceCollector(self.writer, budget_started_ns=started_ns, deadline_ns=deadline_ns)
        remaining = max(0, (deadline_ns - time.monotonic_ns()) / 1e9)
        put_file(self.sandbox.gateway, "/tmp/c34/start.json", canonical_bytes({"remaining_seconds": remaining}))
        self.wait("state.json", 5, interruptible=True)

    def poll(self):
        if self.bridge:
            if self.bridge.failed:
                raise FileRunError("provider_failure", "受限 DeepSeek 出口失败")
            health = self.bridge.health()
            if health.get("unhealthy"):
                # 结构化桥健康失败（心跳停跳 / 在途停滞无进度）：及时停止
                # 后续调度与清理，而不是等线程终态（w2-s42 中该信号缺失，
                # runner 拖了 20 分钟才看到 failed=True）。
                raise FileRunError(
                    "provider_failure",
                    "受限 DeepSeek 出口健康失败:" + json.dumps(
                        {
                            key: health.get(key)
                            for key in (
                                "reason",
                                "pending_count",
                                "oldest_pending_age_s",
                                "heartbeat_age_s",
                                "last_progress_age_s",
                                "thread_exceptions_recorded",
                            )
                        },
                        ensure_ascii=False,
                    ),
                )
        if self.lease_failed:
            raise FileRunError("container_failure", "supervisor 租约更新失败")
        try:
            self.state = read_live_state(self.sandbox.gateway) or self.state
        except Exception as exc:
            if getattr(exc, "status_code", None) != 404:
                raise
        try:
            raw = read_file(self.sandbox.gateway, "/tmp/c34/audit/requests.jsonl")
        except Exception as exc:
            if getattr(exc, "status_code", None) == 404:
                return None
            raise
        complete = raw.rsplit(b"\n", 1)[0].splitlines() if b"\n" in raw else []
        rows = [json.loads(line) for line in complete]
        if rows[:len(self.rows)] != self.rows:
            raise FileRunError("protocol_failure", "代理审计已写记录发生变化")
        for row in rows[len(self.rows):]:
            worker, call = row.get("worker_id"), row.get("call_id")
            kind = row["kind"]
            if kind == "request_denied":
                # 永久预算/合同拒绝是确定性信号（预留制下重试不可能重新准入）。
                # state.json 的 exhaustion 快照依赖 fsync 写路径，w2-s42 中该路径
                # 停滞导致 runner 20 分钟看不到终态；audit 追加路径持续可用。
                reason = str(row.get("reason", ""))
                if self._permanent_denial is None and (row.get("permanent") or is_permanent_denial(reason)):
                    self._permanent_denial = {"budget_type": reason or "budget",
                                              "source": "audit_request_denied",
                                              "denied_worker_id": worker}
                    if "limit" in row and "observed" in row:
                        self._permanent_denial["limit"] = row["limit"]
                        self._permanent_denial["observed"] = row["observed"]
                    elif reason not in _BUDGET_DENIAL_REASONS:
                        # 网关关闭、合同或计量失败不是预算额度。不能补造 limit/observed，
                        # 也不能让 runner 把它写成 budget_exhausted。
                        self._permanent_denial["terminal"] = "provider_stopped"
                continue
            if kind not in ("llm_call_started", "llm_call_completed"):
                continue
            usage = row.get("usage")
            event = self.writer.emit(kind, {"call_id": call, "phase": row["phase"], "model_id": row["model_id"], "proxy_record": row},
                worker_id=worker, parent=self.starts.get(call),
                token_usage={key: usage[key] for key in ("input_tokens", "output_tokens", "total_tokens", "source")} if usage else None,
                cost_usd=row.get("cost_usd"))
            if kind == "llm_call_started":
                self.starts[call] = event["event_id"]
            ref = row["request" if kind == "llm_call_started" else "response"]
            data = read_file(self.sandbox.gateway, "/tmp/c34/audit/" + ref["path"])
            if len(data) != ref["size_bytes"] or hashlib.sha256(data).hexdigest() != ref["sha256"]:
                raise FileRunError("protocol_failure", "模型代理 artifact 字节复核失败")
            self.writer.artifact("proxy/" + ref["path"], data, kind="other" if kind == "llm_call_started" else "model_response",
                producer=event["event_id"], worker_id=worker, redacted=True, media_type="application/octet-stream")
            if kind == "llm_call_completed" and row["status"] == "completed" and self.collector:
                self.capture(data, "model-response:" + call, worker)
        self.rows = rows
        if self.state:
            ledger = self.state["ledger"]
            if self.state["audit_failed"]:
                raise FileRunError("protocol_failure", "模型代理侧录失败")
            if ledger["closed_reason"] == "supervisor_lease_lost":
                raise FileRunError("container_failure", "supervisor 租约门禁关闭")
            if ledger["metering_failure"] or (self.fault_profile != "cli-retry" and any(row["status"] in ("provider_error", "failed") for row in ledger["calls"])):
                raise FileRunError("provider_failure", "Provider 失败或 usage 契约无效")
            if self.fault_profile == "cli-retry" and ledger["exhaustion"] and not ledger["pending"]:
                raise FileRunError("provider_failure", "真实 CLI 重试已达到共享预算")
            if self.fault_profile not in (None, "cli-retry") and any(row["status"] == "cancelled" for row in ledger["calls"]):
                raise FileRunError("provider_failure", "人工生命周期故障触发真实请求取消")
            if ledger["exhaustion"] and ledger["pending"] == 0:
                return ledger["exhaustion"]
            if self._permanent_denial is not None and ledger["pending"] == 0:
                # state.json 快照尚未反映 exhaustion（写入停滞或时序滞后），
                # 但审计已给出确定性永久拒绝：按 budget_exhausted 终态收敛，
                # 分类为有效 UNSOLVED/budget_exhausted 而非 provider failure。
                return self._permanent_denial
            return None
        return None

    def capture(self, data, source, worker=None):
        self.collector.capture(data, source, worker_id=worker)
        if time.monotonic_ns() >= self.collector.cutoff_ns:
            return
        # fixture 任务没有 public_inputs；旧语义对其排除集为空，保持一致。
        public_names = tuple(row["path"] for row in self.spec.task.get("public_inputs") or ())
        for path in referenced_paths(data, public_names):
            value = read_workspace_evidence(self.sandbox.worker, path, public_names)
            if value is not None:
                self.collector.capture(value, "worker-file:" + path, worker_id=worker)

    def graph(self, graph):
        if not self.collector:
            return
        for kind in ("facts", "intents"):
            for row in graph[kind]:
                if row["id"] not in ("origin", "goal"):
                    self.capture(row["description"].encode("utf-8"), kind + ":" + row["id"], row.get("worker"))

    def archive_ledger(self):
        """round5 B1：worker 容器清理前归档最终台账原文（使用层主证据）。

        只在 stop 之后、cleanup 之前调用一次；读取失败只记录，不阻断收尾——
        台账缺失本身是可观测事实，随 manifest 报告。
        """
        if not self.ledger_path or not self.sandbox or not self.sandbox.worker:
            self.ledger_archived = {"archived": False, "reason": "not_configured"}
            return self.ledger_archived
        try:
            data = read_file(self.sandbox.worker, self.ledger_path)
            self.writer.artifact("hypothesis-ledger.json", data, kind="other",
                                 media_type="application/json")
            self.ledger_archived = {"archived": True, "bytes": len(data),
                                    "sha256": hashlib.sha256(data).hexdigest()}
        except Exception as exc:
            self.ledger_archived = {"archived": False,
                                    "reason": str(getattr(exc, "status_code", "") or type(exc).__name__)}
        return self.ledger_archived

    def stop(self):
        if self.ready:
            put_file(self.sandbox.gateway, "/tmp/c34/stop", b"")

    def archive_sessions(self):
        for worker in self.tokens:
            try:
                chunks, _ = self.sandbox.worker.get_archive("/tmp/cairn-pi/" + worker + "/sessions")
                raw = bytearray()
                for chunk in chunks:
                    raw.extend(chunk)
                    if len(raw) > 32 * 1024**2:
                        raise FileRunError("protocol_failure", "Pi session 归档超过上限")
                with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
                    for member in archive.getmembers():
                        path = PurePosixPath(member.name)
                        if member.isdir():
                            continue
                        if (not member.isfile() or path.is_absolute() or ".." in path.parts or path.parts[0] != "sessions"
                                or member.size > 8 * 1024**2):
                            raise FileRunError("protocol_failure", "Pi session 归档路径或类型无效")
                        self.writer.artifact("sessions/" + worker + "/" + "/".join(path.parts[1:]),
                            self.safe(archive.extractfile(member).read()), media_type="application/octet-stream", redacted=True)
            except Exception as exc:
                if getattr(exc, "status_code", None) != 404:
                    raise

    def close(self):
        result = {"passed": True, "errors": []}
        try:
            if self.offline and self.sandbox and self.sandbox.worker:
                self.archive_sessions()
            if self.ready:
                self.stop()
                self.wait("finished.json", 8)
                try:
                    self.poll()
                except FileRunError as exc:
                    result["errors"].append({"category": exc.category, "message": type(exc).__name__})
                try:
                    data = read_file(self.sandbox.gateway, "/tmp/c34/audit/requests.jsonl")
                except Exception as exc:
                    if getattr(exc, "status_code", None) != 404 or not self.state or self.state["ledger"]["attempted"]:
                        raise
                    data = b""
                self.writer.artifact("proxy-audit.jsonl", data, redacted=True)
        except Exception as exc:
            # Provider failure 仍发布账本和完整清理证据。
            result["errors"].append({"category": getattr(exc, "category", "protocol_failure"), "message": type(exc).__name__})
        finally:
            if self.bridge:
                bridge_state = self.bridge.close()
                self.writer.artifact("deepseek-egress.json", canonical_bytes(bridge_state), redacted=True)
                if bridge_state["failed"] or bridge_state["pending"]:
                    result["errors"].append({"category": "provider_failure", "message": "固定出口未干净关闭"})
            self.lease_stop.set()
            if self.lease_thread:
                self.lease_thread.join(timeout=6)
            if self.offline and self.sandbox and self.sandbox.worker:
                try:
                    self.writer.artifact("relay.log", self.safe(read_file(self.sandbox.worker, "/tmp/c5-relay/relay.log")), redacted=True)
                except Exception:
                    pass
            if self.sandbox and self.sandbox.gateway:
                try:
                    self.writer.artifact("gateway.log", self.safe(read_file(self.sandbox.gateway, "/tmp/c34/gateway.log")), redacted=True)
                except Exception:
                    pass
            # 服务模式：归档 per-run 改写 compose（端口已删、run 网络），证明服务边界。
            if getattr(self.sandbox, "compose_file", None) and Path(self.sandbox.compose_file).exists():
                try:
                    self.writer.artifact("service-compose.yml", Path(self.sandbox.compose_file).read_bytes(),
                                         media_type="application/yaml")
                except Exception:
                    pass
            # worker 容器清理前归档最终台账（round5 B1；异常路径也执行）。
            if self.ledger_path:
                try:
                    self.archive_ledger()
                except Exception:
                    self.ledger_archived = {"archived": False, "reason": "archive_exception"}
            try:
                if self.sandbox:
                    result["resources"] = self.sandbox.cleanup()
                    result["passed"] = result["resources"]["passed"]
            finally:
                if self.client:
                    self.client.close()
            self.writer.artifact("budget-audit.json", canonical_bytes({"state": self.state,
                "metering_contract": self.spec.model.get("metering"), "clock_policy": "gateway deadline uses local remaining duration; evidence eligibility uses host fsync completion"}))
        return result
