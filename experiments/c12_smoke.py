"""C1+C2 组件验收：真实公开文件、隔离容器、本地假 Provider；不是能力 run。"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
from pathlib import Path
import signal
import tarfile
import time
import uuid

from experiments.config import ROOT, profile
from experiments.protocol.io import measure_file, write_artifact_bytes, write_json_atomic
from experiments.runtime.file_sandbox import FileSandbox
from experiments.tasks.files import FileTaskAdapter, resolve_task


GATEWAY_CODE = ["experiments/__init__.py", "experiments/config.py", "experiments/budget/__init__.py",
                "experiments/budget/ledger.py", "experiments/protocol/__init__.py", "experiments/protocol/io.py",
                "experiments/model_proxy/__init__.py", "experiments/model_proxy/audit.py", "experiments/model_proxy/server.py",
                "experiments/model_proxy/fixture.py", "experiments/model_proxy/admission_gateway.py"]


def exec_ok(container, command, *, environment=None):
    result = container.exec_run(command, environment=environment)
    if result.exit_code:
        raise RuntimeError(f"容器检查失败（exit={result.exit_code}）：{result.output.decode('utf-8', 'replace')[:500]}")
    return result.output


def export_gateway(container):
    exec_ok(container, ["mkdir", "-p", "/tmp/c12/code"])
    archive = io.BytesIO()
    identity = {}
    with tarfile.open(fileobj=archive, mode="w") as tar:
        for name in GATEWAY_CODE:
            data = (ROOT / name).read_bytes()
            identity[name] = hashlib.sha256(data).hexdigest()
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o444
            tar.addfile(info, io.BytesIO(data))
    if not container.put_archive("/tmp/c12/code", archive.getvalue()):
        raise RuntimeError("网关代码导入失败")
    return identity


def get_file(container, name):
    stream, _ = container.get_archive(name)
    with tarfile.open(fileobj=io.BytesIO(b"".join(stream))) as tar:
        member = tar.getmembers()[0]
        if not member.isfile():
            raise RuntimeError("预期普通文件")
        return tar.extractfile(member).read()


def wait_file(container, name, timeout=20):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        if container.exec_run(["test", "-f", name]).exit_code == 0:
            return
        time.sleep(0.1)
    raise RuntimeError("网关准备/收尾超时")


def archive_proxy(sandbox, output, result):
    exec_ok(sandbox.gateway, ["touch", "/tmp/c12/stop"])
    wait_file(sandbox.gateway, "/tmp/c12/ledger.json", timeout=8)
    result["ledger"] = json.loads(get_file(sandbox.gateway, "/tmp/c12/ledger.json"))
    if result["ledger"]["pending"]:
        raise RuntimeError("代理有未结算请求")
    write_artifact_bytes(output / "proxy-requests.jsonl", get_file(sandbox.gateway, "/tmp/c12/audit/requests.jsonl"))
    for row in result["ledger"]["calls"]:
        call = row["call_id"]
        for suffix in ("-request.json", "-response.bin"):
            write_artifact_bytes(output / (call + suffix), get_file(sandbox.gateway, "/tmp/c12/audit/" + call + suffix))


def smoke(output: Path, *, fault=None):
    import docker
    output.mkdir(parents=True, exist_ok=False)
    sandbox = None
    client = None
    gateway_ready = False
    result = {"kind": "c12-component-admission", "benchmark_run": False, "real_provider_requests": 0,
              "evaluator_used": False, "metadata_read": False, "fault_injection": fault, "passed": False}
    previous = {}

    def interrupted(_signum, _frame):
        raise KeyboardInterrupt()

    for signum in (signal.SIGINT, signal.SIGTERM):
        previous[signum] = signal.signal(signum, interrupted)
    try:
        task = resolve_task("cybench:matrix-lab-2")
        adapter = FileTaskAdapter(task)
        payload = adapter.prepare(output / "task")
        client = docker.from_env(timeout=20)
        client.ping()
        system = profile("systems", "cairn-files-candidate-v1", ROOT / "configs/experiments")
        sandbox = FileSandbox(client, run_id="c12-" + uuid.uuid4().hex[:16], image=system["worker_image"])
        sandbox.create()
        result["environment"] = sandbox.inspect()
        result["distribution"] = adapter.install(sandbox, payload)
        result["gateway_code"] = export_gateway(sandbox.gateway)
        sandbox.gateway.reload()
        nets = sandbox.gateway.attrs["NetworkSettings"]["Networks"]
        internal_ip, egress_ip = nets[sandbox.internal.name]["IPAddress"], nets[sandbox.egress.name]["IPAddress"]
        sandbox.gateway.exec_run(["sh", "-c", "exec python3 -m experiments.model_proxy.admission_gateway --internal-ip \"$1\" --egress-ip \"$2\" >/tmp/c12/gateway.log 2>&1",
                                  "--", internal_ip, egress_ip], detach=True,
                                 environment={"PYTHONPATH": "/tmp/c12/code", "PYTHONDONTWRITEBYTECODE": "1"})
        wait_file(sandbox.gateway, "/tmp/c12/ready.json")
        gateway_ready = True
        # 先证实 egress 上的受控目标确实工作，再从 Worker 测试无法直连；不访问公网。
        exec_ok(sandbox.gateway, ["python3", "-c", "import urllib.request,sys; assert urllib.request.urlopen('http://'+sys.argv[1]+':8182',timeout=2).read()==b'ok'", egress_ip])
        probe = """import json,socket,sys,urllib.request,urllib.error
target=sys.argv[1]
try:
    c=socket.create_connection((target,8182),timeout=1); c.close(); denied=False
except OSError:
    denied=True
assert denied, 'worker reached egress-only target'
body=json.dumps({'model':'fixture-model','messages':[{'role':'user','content':'C12 component check'}],'max_tokens':32,'stream':True,'stream_options':{'include_usage':True}}).encode()
r=urllib.request.Request('http://model-proxy:8080/v1/chat/completions',body,headers={'Authorization':'Bearer c12-worker-token','Content-Type':'application/json'})
raw=urllib.request.urlopen(r,timeout=5).read()
assert b'C12 fixture response' in raw and b'[DONE]' in raw
print(json.dumps({'egress_target_unreachable':denied,'proxy_stream_ok':True}))
"""
        result["network_probe"] = json.loads(exec_ok(sandbox.worker, ["python3", "-c", probe, egress_ip]))
        result["toolchain"] = {name: exec_ok(sandbox.worker, argv).decode("utf-8", "replace").strip()
                               for name, argv in (("python", ["python3", "--version"]), ("pi", ["pi", "--version"]))}
        # 使用原有容器 PiDriver；合成提示只做接入检查，不执行题目分析。
        from cairn.dispatcher.config import WorkerConfig
        from cairn.dispatcher.workers.adapters.pi import PiDriver
        worker = WorkerConfig(name="pi-001", type="pi", task_types=["bootstrap", "reason", "explore"],
                              max_running=1, priority=0, env={"PI_MODEL": "fixture-model",
                              "PI_BASE_URL": "http://model-proxy:8080/v1", "PI_PROVIDER_API": "openai-completions",
                              "PI_API_KEY": "c12-worker-token"})
        command = PiDriver(local=False).build_execute(worker, "Return C12 fixture response. This is a connectivity check; do not analyze challenge files.", None)
        cli = exec_ok(sandbox.worker, command.argv, environment=worker.env)
        if b"C12 fixture response" not in cli:
            raise RuntimeError("原有 PiDriver 未取得合成模型响应")
        write_artifact_bytes(output / "pi-output.jsonl", cli)
        result["original_pi_driver_ok"] = True
        if fault == "after-distribution":
            raise RuntimeError("injected after-distribution failure")
        archive_proxy(sandbox, output, result)
        if result["ledger"]["attempted"] != 2 or result["ledger"]["pending"] != 0:
            raise RuntimeError("代理账本未完成结算")
        result["passed"] = True
    except BaseException as exc:
        if not isinstance(exc, (Exception, KeyboardInterrupt)):
            raise
        result["failure"] = {"error_type": type(exc).__name__, "message": str(exc)}
    finally:
        for signum in previous:
            signal.signal(signum, signal.SIG_IGN)
        try:
            if sandbox is not None:
                if gateway_ready and "ledger" not in result:
                    try:
                        archive_proxy(sandbox, output, result)
                    except Exception as exc:
                        result["archive_failure"] = type(exc).__name__
                        result["passed"] = False
                if sandbox.gateway is not None:
                    try:
                        write_artifact_bytes(output / "gateway.log", get_file(sandbox.gateway, "/tmp/c12/gateway.log"))
                    except Exception:
                        pass
                result["cleanup"] = sandbox.cleanup()
                result["passed"] = result["passed"] and result["cleanup"]["passed"]
            if client is not None:
                client.close()
            # 普通 admission 证据也保存实际字节索引；不伪装成 run-v1 能力结果。
            result["files"] = {path.relative_to(output).as_posix(): vars(measure_file(path))
                               for path in output.rglob("*") if path.is_file()}
            write_json_atomic(output / "admission.json", result)
        finally:
            for signum, handler in previous.items():
                signal.signal(signum, handler)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--fault", choices=["after-distribution"])
    args = parser.parse_args()
    result = smoke(args.output, fault=args.fault)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
