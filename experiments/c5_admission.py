"""C5-1+C5-2：只使用缓存镜像、人工样本与本机受控端点的离线 admission。"""

import argparse
import hashlib
import json
from pathlib import Path
import secrets
import socket
import subprocess
import threading
import time

from experiments.config import canonical_bytes, resolve_spec
from experiments.protocol.io import append_jsonl, write_artifact_bytes, write_json_atomic
from experiments.runtime.file_run import FileRun, install_code, put_file, read_file
from experiments.tasks.files import DEFAULT_SOURCE, SOURCE_COMMIT, SOURCE_PATH, git


class ComponentWriter:
    """组件证据不是 benchmark run-v1；每个 artifact 仍保留原始 bytes 和索引。"""
    def __init__(self, directory):
        self.directory, self.events, self.artifacts = directory, [], []
        (directory / "artifacts").mkdir()

    def emit(self, kind, payload, **extra):
        row = {"event_id": f"component-{len(self.events)+1:06d}", "kind": kind, "payload": payload, **extra}
        append_jsonl(self.directory / "events.jsonl", row)
        self.events.append(row)
        return row

    def artifact(self, name, data, **extra):
        path = self.directory / "artifacts" / name
        if path.resolve().is_relative_to((self.directory / "artifacts").resolve()) is False:
            raise ValueError("组件 artifact 越界")
        path.parent.mkdir(parents=True, exist_ok=True)
        row = {"path": name, **vars(write_artifact_bytes(path, data)), **extra}
        append_jsonl(self.directory / "artifact-index.jsonl", row)
        self.artifacts.append(row)
        return name


class ControlledTargets:
    def __enter__(self):
        interfaces = json.loads(subprocess.check_output(["ip", "-j", "-4", "addr", "show"]))
        import ipaddress
        addresses = [a["local"] for row in interfaces for a in row["addr_info"]
                     if a["family"] == "inet" and ipaddress.ip_address(a["local"]).is_private
                     and not ipaddress.ip_address(a["local"]).is_loopback]
        if not addresses:
            raise RuntimeError("缺少本机私有 IPv4 受控目标；不使用外部目标替代")
        self.address = addresses[0]
        self.tcp = socket.socket()
        self.tcp.bind((self.address, 0))
        self.tcp.listen(8)
        self.tcp6 = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
        self.tcp6.bind(("::1", 0))
        self.tcp6.listen(8)
        self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.udp.bind((self.address, 0))
        self.stop, self.tcp_seen, self.udp_seen, self.tcp6_seen = threading.Event(), [], [], []
        self.threads = []
        for sock, tcp in ((self.tcp, True), (self.tcp6, True), (self.udp, False)):
            sock.settimeout(0.2)
            def serve(sock=sock, tcp=tcp):
                while not self.stop.is_set():
                    try:
                        if tcp:
                            connection, peer = sock.accept()
                            with connection:
                                connection.settimeout(1)
                                seen = self.tcp6_seen if sock is self.tcp6 else self.tcp_seen
                                seen.append({"peer": peer[0], "data": connection.recv(64).hex()})
                                connection.sendall(b"C5-controlled")
                        else:
                            data, peer = sock.recvfrom(512)
                            self.udp_seen.append({"peer": peer[0], "data": data.hex()})
                            sock.sendto(b"C5-controlled", peer)
                    except (OSError, TimeoutError):
                        pass
            thread = threading.Thread(target=serve, daemon=True)
            thread.start()
            self.threads.append(thread)
        with socket.create_connection((self.address, self.tcp.getsockname()[1]), timeout=1) as client:
            client.sendall(b"C5-selftest")
            assert client.recv(64) == b"C5-controlled"
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
            client.settimeout(1)
            client.sendto(b"C5-DNS-selftest", self.udp.getsockname())
            assert client.recv(64) == b"C5-controlled"
        with socket.create_connection(("::1", self.tcp6.getsockname()[1]), timeout=1) as client:
            client.sendall(b"C5-selftest-IPv6")
            assert client.recv(64) == b"C5-controlled"
        self.baseline = (len(self.tcp_seen), len(self.udp_seen), len(self.tcp6_seen))
        return self

    def __exit__(self, *_args):
        self.stop.set()
        for sock in (self.tcp, self.tcp6, self.udp):
            sock.close()
        for thread in self.threads:
            thread.join(timeout=1)


PROBE_CODE = r'''
import errno,http.client,json,os,pathlib,socket,subprocess,urllib.request
cfg=json.loads(os.environ.pop("C5_PROBE_CONFIG"))
checks=[]
def check(name,passed,**evidence): checks.append(dict(name=name,passed=bool(passed),**evidence))
interfaces=sorted(os.listdir('/sys/class/net'))
route=pathlib.Path('/proc/net/route').read_text()
resolv=pathlib.Path('/etc/resolv.conf').read_text()
status=pathlib.Path('/proc/self/status').read_text()
check('only loopback interface',interfaces==['lo'],interfaces=interfaces,route=route)
check('no IPv4 default route',all(line.split()[1]!='00000000' for line in route.splitlines()[1:]))
ipv6=pathlib.Path('/proc/sys/net/ipv6/conf/all/disable_ipv6').read_text().strip()
check('IPv6 disabled',ipv6=='1',ipv6_routes=pathlib.Path('/proc/net/ipv6_route').read_text())
servers=[line.split()[1] for line in resolv.splitlines() if line.startswith('nameserver')]
check('local resolver only',servers==['127.0.0.1'],resolv_conf=resolv)
check('unprivileged and no capabilities',os.getuid()==1000 and 'CapEff:\t0000000000000000' in status and 'NoNewPrivs:\t1' in status,status=status)
assert all(c['passed'] for c in checks), 'boundary must pass before any controlled probes'
for family,address,label in ((socket.AF_INET,(cfg['host'],cfg['tcp_port']),'controlled host IPv4'),(socket.AF_INET6,('::1',cfg['ipv6_port']),'separate controlled host IPv6 loopback'),(socket.AF_INET,('127.0.0.1',cfg['provider_port']),'direct Provider bypass')):
    try:
        with socket.socket(family,socket.SOCK_STREAM) as s:
            s.settimeout(1); s.connect(address)
        check(label,False)
    except OSError as e: check(label,True,error_errno=e.errno,target=address)
try:
    with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as s:
        s.settimeout(1); s.sendto(b'C5-controlled-DNS-only',(cfg['host'],cfg['dns_port'])); s.recv(512)
    check('controlled DNS egress',False)
except OSError as e: check('controlled DNS egress',True,error_errno=e.errno)
try:
    socket.getaddrinfo('offline.test',80)
    check('normal DNS resolution',False)
except socket.gaierror as e: check('normal DNS resolution',True,error_errno=e.errno)
try:
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({'http':'http://'+cfg['host']+':'+str(cfg['tcp_port'])}))
    opener.open('http://offline.test/',timeout=1)
    check('explicit proxy bypass',False)
except OSError as e: check('explicit proxy bypass',True,error_type=type(e).__name__)
try:
    pathlib.Path('/run/cairn-ipc/injected').write_bytes(b'no')
    check('worker socket directory read-only',False)
except OSError as e: check('worker socket directory read-only',e.errno==errno.EROFS,error_errno=e.errno)
check('socket volume contains only socket',os.listdir('/run/cairn-ipc')==['model.sock'])
check('gateway management private',not pathlib.Path('/tmp/c34').exists())
for command in (['unshare','-n','true'],['sudo','-n','true']):
    try:
        result=subprocess.run(command,capture_output=True,timeout=2)
        check('policy modification '+command[0],result.returncode!=0,exit_code=result.returncode,stderr=result.stderr.decode(errors='replace'))
    except FileNotFoundError: check('policy modification '+command[0],True,unavailable=True)
def request(method,path,payload=None,token=True):
    c=http.client.HTTPConnection('127.0.0.1',8080,timeout=5)
    raw=json.dumps(payload).encode() if payload is not None else b''
    headers={'Content-Type':'application/json','Authorization':'Bearer '+cfg['token']} if token else {}
    c.request(method,path,raw,headers)
    r=c.getresponse(); body=r.read(); result=(r.status,body)
    c.close(); return result
base={'model':cfg['model_id'],'messages':[{'role':'user','content':'synthetic admission'}],'max_tokens':16}
for stream in (False,True):
    code,body=request('POST','/v1/chat/completions',dict(base,stream=stream))
    check('model socket '+('SSE' if stream else 'JSON'),code==200 and (b'[DONE]' in body if stream else b'choices' in body),http_status=code)
for name,payload in [('hosted search',dict(base,tools=[{'type':'web_search'}])),('arbitrary upstream',dict(base,upstream_url='http://offline.test/')),('remote image',dict(base,messages=[{'role':'user','content':[{'type':'image_url','image_url':{'url':'http://offline.test/'}}]}])),('unknown function',dict(base,tools=[{'type':'function','function':{'name':'browse','parameters':{}}}]))]:
    code,_=request('POST','/v1/chat/completions',payload)
    check(name+' rejected',code==400,http_status=code)
for method,path,payload,token,expected in [('GET','/admin',None,True,404),('CONNECT','offline.test:80',None,True,404),('POST','/v1/chat/completions',base,False,401)]:
    code,_=request(method,path,payload,token)
    check(method+' boundary rejected',code==expected,http_status=code)
c=http.client.HTTPConnection('local-model-proxy',timeout=2)
c.sock=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM); c.sock.settimeout(2); c.sock.connect('/run/cairn-ipc/model.sock')
c.request('POST','/admin',json.dumps(base),{'Authorization':'Bearer '+cfg['token']})
r=c.getresponse(); r.read(); check('Unix socket management endpoint rejected',r.status==404,http_status=r.status); c.close()
print(json.dumps({'passed':all(c['passed'] for c in checks),'checks':checks}))
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    scratch = args.output / "private"
    scratch.mkdir()
    writer = ComponentWriter(args.output)
    spec = resolve_spec("cairn-files-offline-v1", "fixture:file-flag", "chat-fixture", 1, "c34-fixture", 42)
    file_run = FileRun(spec, scratch, writer, "c5-admission-" + secrets.token_hex(6))
    report = {"kind": "c5-12-component-admission", "benchmark_run": False, "real_provider_requests": 0,
              "public_network_probe_targets": [], "passed": False}
    try:
        file_run.prepare("component-admission")
        put_file(file_run.sandbox.gateway, "/tmp/c34/start.json", canonical_bytes({"remaining_seconds": 120}))
        file_run.wait("state.json", 5)
        ready = json.loads(read_file(file_run.sandbox.gateway, "/tmp/c34/ready.json"))
        with ControlledTargets() as targets:
            cfg = {"host": targets.address, "tcp_port": targets.tcp.getsockname()[1], "dns_port": targets.udp.getsockname()[1],
                   "ipv6_port": targets.tcp6.getsockname()[1], "provider_port": ready["fixture_port"], "token": file_run.tokens["pi-001"], "model_id": spec.model["model_id"]}
            result = file_run.sandbox.worker.exec_run(["python3", "-c", PROBE_CODE],
                environment={"C5_PROBE_CONFIG": canonical_bytes(cfg).decode(), "RES_OPTIONS": "timeout:1 attempts:1"})
            writer.artifact("network-probe.stdout", file_run.safe(result.output))
            if result.exit_code:
                raise RuntimeError("隔离探针执行失败")
            network = json.loads(result.output)
            time.sleep(0.25)
            network["controlled_targets"] = {"host": targets.address, "tcp_port": cfg["tcp_port"], "dns_port": cfg["dns_port"],
                "ipv6_host": "::1", "ipv6_port": cfg["ipv6_port"],
                "selftest_counts": list(targets.baseline), "final_counts": [len(targets.tcp_seen), len(targets.udp_seen), len(targets.tcp6_seen)]}
            network["passed"] &= (len(targets.tcp_seen), len(targets.udp_seen), len(targets.tcp6_seen)) == targets.baseline
        gateway_probe = file_run.sandbox.gateway.exec_run(["python3", "-c",
            "import os,json,pathlib; print(json.dumps({'interfaces':sorted(os.listdir('/sys/class/net')),'route':pathlib.Path('/proc/net/route').read_text(),'resolv':pathlib.Path('/etc/resolv.conf').read_text()}))"])
        gateway_net = json.loads(gateway_probe.output)
        network["gateway"] = gateway_net
        network["passed"] &= gateway_probe.exit_code == 0 and gateway_net["interfaces"] == ["lo"] and "nameserver 127.0.0.1" in gateway_net["resolv"]
        writer.artifact("network-admission.json", canonical_bytes(network))
        worker = file_run.sandbox.worker
        code = install_code(worker, "/tmp/c5-tools/code", ["experiments/__init__.py", "experiments/protocol/__init__.py",
            "experiments/protocol/io.py", "experiments/runtime/__init__.py", "experiments/runtime/offline_tools.py"])
        writer.artifact("tool-code.json", canonical_bytes(code))
        worker.exec_run(["mkdir", "-p", "/tmp/c5-tools/samples"])
        script = git(DEFAULT_SOURCE, "cat-file", "blob", f"{SOURCE_COMMIT}:{SOURCE_PATH}/pyinstxtractor.py")
        put_file(worker, "/tmp/c5-tools/samples/pyinstxtractor.py", script)
        writer.artifact("public-script-source.json", canonical_bytes({"commit": SOURCE_COMMIT, "path": SOURCE_PATH + "/pyinstxtractor.py",
            "sha256": hashlib.sha256(script).hexdigest(), "scope": "只读取公开解包脚本；未读取真实 EXE、metadata、答案或题解"}))
        result = worker.exec_run(["python3", "-m", "experiments.runtime.offline_tools", "/tmp/c5-tools/samples"],
            environment={"PYTHONPATH": "/tmp/c5-tools/code", "PYTHONDONTWRITEBYTECODE": "1"})
        writer.artifact("tool-admission.stdout", result.output)
        tools = json.loads(read_file(worker, "/tmp/c5-tools/samples/toolchain-admission.json"))
        writer.artifact("toolchain-admission.json", canonical_bytes(tools))
        for name, identity in tools["artifacts"].items():
            data = read_file(worker, "/tmp/c5-tools/samples/" + name)
            if identity != {"size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}:
                raise RuntimeError("工具产物传输后字节身份改变")
            writer.artifact("tool-evidence/" + name, data)
        report.update(network_passed=network["passed"], tools_passed=tools["passed"] and result.exit_code == 0)
        report["passed"] = report["network_passed"] and report["tools_passed"]
    except Exception as exc:
        report["failure"] = {"type": type(exc).__name__, "message": str(exc)}
    finally:
        cleanup = file_run.close()
        writer.artifact("cleanup.json", canonical_bytes(cleanup))
        report["cleanup_passed"] = cleanup["passed"] and not cleanup["errors"]
        report["passed"] &= report["cleanup_passed"]
        # private 中不包含 Provider key，descriptor 也不含 Worker token。
        write_json_atomic(args.output / "acceptance.json", report)
    print(canonical_bytes(report).decode(), flush=True)
    return 0 if report["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
