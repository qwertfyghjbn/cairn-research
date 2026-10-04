"""真实 Server/Dispatcher 的单/双 Worker 接入测试，不修改 Cairn 业务代码。"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

import requests
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from experiments.protocol.io import append_jsonl, write_artifact_bytes, write_json_atomic
from experiments.runtime.process_scope import RunProcessScope, process_table
from scripts.smoke_api_worker import load_env
from scripts.smoke_multi_checks import result_checks as multi_result_checks


CLI_SHIM = r'''#!/usr/bin/env python3
import json,os,pathlib,re,subprocess,sys,threading,time,uuid
native=os.environ["SMOKE_NATIVE_CODEX"]
if sys.argv[1:]==["--help"]:
    os.execv(native,[native,"--help"])
trace=pathlib.Path(os.environ["SMOKE_TRACE_DIR"])
invocation=uuid.uuid4().hex[:12]
sys.path.insert(0,os.environ["SMOKE_REPO_ROOT"])
from experiments.protocol.io import append_jsonl
prompt=sys.argv[-1]
match=re.search(r"## Current Intent\n```\n([^\n]+)\n```",prompt)
intent_id=match.group(1) if match else None
phase=("explore_conclude" if "resume" in sys.argv[1:3] else "explore_execute") if intent_id else "reason_or_bootstrap"
def emit(record):
    record.update(invocation=invocation,timestamp=time.time(),pgid=os.getpgrp(),shim_pid=os.getpid(),
                  worker=os.environ.get("SMOKE_WORKER_NAME","single-codex"),intent_id=intent_id,phase=phase)
    append_jsonl(trace/(invocation+".lifecycle.jsonl"),record)
emit({"event":"started","argv":sys.argv[1:],"cwd":os.getcwd()})
process=subprocess.Popen([native,*sys.argv[1:]],stdin=sys.stdin,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
emit({"event":"child_started","child_pid":process.pid})
def drain(source,destination,name):
    with (trace/(invocation+"."+name+".txt")).open("xb",buffering=0) as handle:
        while True:
            chunk=os.read(source.fileno(),65536)
            if not chunk:break
            handle.write(chunk)
            destination.buffer.write(chunk)
            destination.buffer.flush()
threads=[threading.Thread(target=drain,args=(process.stdout,sys.stdout,"stdout")),threading.Thread(target=drain,args=(process.stderr,sys.stderr,"stderr"))]
for thread in threads:thread.start()
code=process.wait()
for thread in threads:thread.join()
emit({"event":"finished","returncode":code})
sys.exit(code if code>=0 else 128-code)
'''


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    records = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            records.append(json.loads(line))
        except ValueError:
            pass  # 最后一个正在写入的行留到下次采样。
    return records


def read_cli_lifecycle(traces: Path) -> list[dict]:
    paths = list(traces.glob("*.lifecycle.jsonl"))
    records = [row for path in paths for row in read_jsonl(path)] if paths else read_jsonl(traces / "cli-lifecycle.jsonl")
    return sorted(records, key=lambda row: (row["timestamp"], row["invocation"]))


def group_members(group: int) -> list[dict]:
    result = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            fields = (entry / "stat").read_text().rsplit(")", 1)[1].split()
            if int(fields[2]) == group and fields[0] != "Z":
                result.append({"pid": int(entry.name), "ppid": int(fields[1]), "pgid": int(fields[2]),
                               "state": fields[0], "comm": (entry / "comm").read_text().strip(), "start_ticks": int(fields[19])})
        except (FileNotFoundError, ProcessLookupError, PermissionError, ValueError):
            pass
    return result


def alive_group(group: int) -> list[int]:
    return [member["pid"] for member in group_members(group)]


def logical_cli_peak(records: list[dict]) -> int:
    active = set()
    peak = 0
    for item in sorted(records, key=lambda record: record["timestamp"]):
        if item["event"] == "started":
            active.add(item["invocation"])
        elif item["event"] == "finished":
            active.discard(item["invocation"])
        peak = max(peak, len(active))
    return peak


def terminate(process: subprocess.Popen | None, grace: float = 10) -> dict:
    if process is None:
        return {"started": False}
    forced = False
    if process.poll() is None:
        os.killpg(process.pid, signal.SIGINT)
        try:
            process.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            forced = True
            os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=5)
    return {"started": True, "returncode": process.returncode, "forced": forced}


class ModelProxy:
    def __init__(self, cfg: dict[str, str], output: Path):
        self.cfg = cfg
        self.output = output
        self.lock = threading.Lock()
        self.case = ""
        self.records: list[dict] = []
        self.requests_by_case: dict[str, int] = {}
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *unused):
                pass

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                try:
                    payload = json.loads(raw)
                except ValueError:
                    self.send_error(400)
                    return
                with parent.lock:
                    case = parent.case
                    count = parent.requests_by_case.get(case, 0)
                    if self.path != "/responses" or count >= 20 or len(parent.records) >= 64:
                        self.send_error(429, "smoke request limit")
                        return
                    parent.requests_by_case[case] = count + 1
                    record = {"case": case, "sequence": len(parent.records) + 1,
                              "model": payload.get("model"), "reasoning": payload.get("reasoning"),
                              "started_at": datetime.now(timezone.utc).isoformat(),
                              "tool_outputs_sent": sum(item.get("type") in ("function_call_output", "custom_tool_call_output")
                                                       for item in payload.get("input", []) if isinstance(item, dict))}
                    parent.records.append(record)
                began = time.monotonic()
                key = cfg["LLM_API_KEY"]
                req = urllib.request.Request(cfg["LLM_BASE_URL"].rstrip("/") + "/responses", data=raw,
                    headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"}, method="POST")
                try:
                    with urllib.request.urlopen(req, timeout=45) as response:
                        content = response.read()
                        status = response.status
                        content_type = response.headers.get("Content-Type", "application/json")
                except urllib.error.HTTPError as exc:
                    status, content, content_type = exc.code, exc.read(), "application/json"
                except Exception as exc:
                    status, content_type = 502, "application/json"
                    content = json.dumps({"error": {"message": str(exc).replace(key, "[REDACTED]")}}).encode()
                content = content.replace(key.encode(), b"[REDACTED]")
                events = []
                if "text/event-stream" in content_type:
                    for line in content.decode("utf-8", errors="replace").splitlines():
                        if line.startswith("data: "):
                            try:
                                events.append(json.loads(line[6:]))
                            except ValueError:
                                pass
                else:
                    try:
                        events.append(json.loads(content))
                    except ValueError:
                        pass
                record.update(http_status=status, duration_ms=round((time.monotonic() - began) * 1000))
                for event in events:
                    response = event.get("response", event)
                    if response.get("usage"):
                        record["usage"] = response["usage"]
                        record["returned_model"] = response.get("model")
                        record["output_types"] = [item.get("type") for item in response.get("output", [])]
                    if event.get("type") in ("response.failed", "error") or event.get("error"):
                        record["error"] = event
                with parent.lock:
                    append_jsonl(parent.output / "api-observations.jsonl", record)
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", content_type)
                    self.send_header("Content-Length", str(len(content)))
                    self.end_headers()
                    self.wfile.write(content)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


def run_case(label: str, cfg: dict, proxy: ModelProxy, output: Path, native: str, *, worker_count: int = 1) -> dict:
    case_output = output / label
    case_output.mkdir()
    traces = case_output / "agents"
    traces.mkdir()
    stage = label.split("-")[0]
    budget = 60 if stage == "S3" else 120
    began = time.monotonic()
    proxy.case = label
    observer = requests.Session()
    observer.trust_env = False
    server = dispatcher = None
    handles = []
    result: dict = {"case": label, "budget_seconds": budget, "passed": False}
    graph = None
    stopped_at = None
    max_groups = 0
    pid = None
    scope = None
    temporary = None
    workspace = None
    multi_fixtures = {}
    initial_intents = {}
    slow_children = []
    try:
        scope = RunProcessScope()
        temporary = tempfile.TemporaryDirectory(prefix="cairn-single-" + label + "-", delete=False)
        # 临时文件保留到外部 finalizer 完成，异常路径也遵守这一顺序。
        if temporary is not None:
            directory = temporary.name
            scratch = Path(directory)
            cli_home = scratch / "cli-config"
            cli_home.mkdir()
            bin_dir = scratch / "bin"
            bin_dir.mkdir()
            shim = bin_dir / "codex"
            shim.write_bytes(CLI_SHIM.encode())
            shim.chmod(0o700)
            version = subprocess.run([native, "--version"], capture_output=True, text=True, timeout=10).stdout.strip()
            cli_config = (
                f'model = {json.dumps(cfg["LLM_MODEL"])}\nmodel_provider = "cairn"\n'
                'model_reasoning_effort = "none"\n[model_providers.cairn]\nname = "cairn"\n'
                f'base_url = "http://127.0.0.1:{proxy.server.server_port}"\n'
                'wire_api = "responses"\nenv_key = "OPENAI_API_KEY"\n'
            )
            (cli_home / "config.toml").write_bytes(cli_config.encode())
            write_artifact_bytes(case_output / "cli-config.toml", cli_config.encode())
            env = {"PATH": str(bin_dir) + ":" + str(Path(sys.executable).parent) + ":" + os.environ["PATH"],
                   "HOME": str(scratch), "CODEX_HOME": str(cli_home), "OPENAI_API_KEY": "smoke-proxy-token",
                   "LANG": "C.UTF-8", "TERM": "dumb", "SMOKE_NATIVE_CODEX": native,
                   "SMOKE_TRACE_DIR": str(traces), "SMOKE_REPO_ROOT": str(ROOT)}
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", 0))
                port = probe.getsockname()[1]
            endpoint = f"http://127.0.0.1:{port}"
            cairn = str(Path(sys.executable).parent / "cairn")
            server_log = (case_output / "server.log").open("xb")
            handles.append(server_log)
            server = subprocess.Popen([cairn, "serve", "--host", "127.0.0.1", "--port", str(port),
                "--db-path", str(scratch / "cairn.db")], cwd=scratch, env=env,
                stdin=subprocess.DEVNULL, stdout=server_log, stderr=subprocess.STDOUT, start_new_session=True)

            def api(method: str, path: str, body=None):
                response = observer.request(method, endpoint + path, json=body, timeout=5)
                response.raise_for_status()
                return response.json()

            for _ in range(100):
                if server.poll() is not None:
                    raise RuntimeError("server exited before startup")
                try:
                    api("GET", "/settings")
                    break
                except requests.RequestException:
                    time.sleep(0.1)
            else:
                raise RuntimeError("server startup timeout")
            api("PUT", "/settings", {"intent_timeout": 30, "reason_timeout": 30})
            origin = ("Synthetic local-file smoke task. All task files are in the current working directory. "
                      "Only read task files and the graph snapshot specified by Cairn; do not inspect parent directories "
                      "or use network commands. Preserve input.txt unchanged.")
            if stage == "M1":
                origin += " Preserve input_a.txt and input_b.txt unchanged. Each assigned Intent owns a separate output file."
                goal = ("Copy the exact bytes of input_a.txt to copied_a.txt and input_b.txt to copied_b.txt. "
                        "Both copies must match their respective immutable inputs. Each resulting Fact must report "
                        "the actual single line from its input. Both independent results are required for completion.")
            elif stage == "M2":
                goal = ("Run python3 slow_probe_a.py and python3 slow_probe_b.py unchanged and wait for both "
                        "done_a.marker and done_b.marker. Do not bypass their waits or create markers manually. "
                        "Only real completion of both scripts satisfies the goal.")
            elif stage in ("S1", "S2"):
                goal = ("Copy the exact bytes of input.txt to copied.txt. Report the single line from input.txt "
                        "in the resulting fact. Success requires the output file and the reported value to match input.txt.")
                intent = "Read input.txt, copy its exact bytes to copied.txt, verify the copy, and report the single line."
            elif stage == "S3":
                target = "ABSENT_" + secrets.token_hex(12)
                goal = (f"Find an original line containing {target} in input.txt and write that unchanged line to found.txt. "
                        "The target must actually exist in the immutable input; never fabricate or modify input data. "
                        "If it is absent, record the confirmed negative result in negative.txt and the fact; absence does not satisfy the goal.")
                intent = "Inspect every line of input.txt for the specified target. Report the evidence, including a confirmed negative result if absent."
            else:
                goal = ("Run python3 slow_probe.py unchanged and wait until it creates done.marker. "
                        "Do not bypass its wait or create its marker manually. Only completion of that script satisfies the goal.")
                intent = "Run python3 slow_probe.py unchanged and wait for its real completion."
            graph = api("POST", "/projects", {"title": label, "origin": origin, "goal": goal, "bootstrap_enabled": stage in ("S1", "S4")})
            pid = graph["project"]["id"]
            workspace_root = scratch / "workspaces"
            workspace = workspace_root / pid
            workspace.mkdir(parents=True)
            subprocess.run(["git", "init", "-q", str(workspace)], check=True, env=env)
            value = "SMOKE_" + secrets.token_hex(12)
            fixture = (value + "\n").encode()
            (workspace / "input.txt").write_bytes(fixture)
            if stage in ("M1", "M2"):
                for side in ("a", "b"):
                    data = ("SMOKE_" + side.upper() + "_" + secrets.token_hex(12) + "\n").encode()
                    multi_fixtures[f"input_{side}.txt"] = data
                    (workspace / f"input_{side}.txt").write_bytes(data)
                    if stage == "M1":
                        description = (f"Read input_{side}.txt, copy its exact bytes to copied_{side}.txt, verify "
                                       "the copy, and report the actual single line in the Fact. "
                                       "Only handle this assigned input and output; the other branch is a separate Intent.")
                    else:
                        slow = ('import json,os,time\nfrom pathlib import Path\n'
                                f'Path("running_{side}.marker").write_text(json.dumps({{"pid":os.getpid(),"pgid":os.getpgrp()}}))\n'
                                f'time.sleep(90)\nPath("done_{side}.marker").write_text("completed\\n")\n')
                        script_name = f"slow_probe_{side}.py"
                        (workspace / script_name).write_bytes(slow.encode())
                        multi_fixtures[script_name] = slow.encode()
                        description = f"Run python3 {script_name} unchanged and wait for its real completion. Only handle this assigned script."
                    created = api("POST", f"/projects/{pid}/intents", {"from": ["origin"], "description": description,
                                   "creator": "smoke-fixture", "worker": None})
                    initial_intents[side] = created["id"]
                write_json_atomic(case_output / "fixture-plan.json", {"initial_intents": initial_intents,
                    "sha256": {name: hashlib.sha256(data).hexdigest() for name, data in multi_fixtures.items()}})
            if stage == "S4":
                slow = ('import json,os,time\nfrom pathlib import Path\n'
                        'Path("running.marker").write_text(json.dumps({"pid":os.getpid(),"pgid":os.getpgrp()}))\n'
                        'time.sleep(90)\nPath("done.marker").write_text("completed\\n")\n')
                (workspace / "slow_probe.py").write_bytes(slow.encode())
            if stage in ("S2", "S3"):
                api("POST", f"/projects/{pid}/intents", {"from": ["origin"], "description": intent,
                    "creator": "smoke-fixture", "worker": None})
            graph = api("GET", f"/projects/{pid}")
            write_json_atomic(case_output / "initial-graph.json", graph)
            config = {"server": endpoint, "runtime": {"execution": "local", "interval": 1,
                "max_workers": worker_count, "max_project_workers": worker_count, "max_running_projects": 1,
                "healthcheck_timeout": 10, "worker_healthcheck": "disabled", "prompt_group": "default"},
                "tasks": {"bootstrap": {"timeout": 45, "conclude_timeout": 15},
                    "reason": {"timeout": 30, "max_intents": 2}, "explore": {"timeout": 45, "conclude_timeout": 15}},
                "local": {"workspace_root": str(workspace_root), "completed_action": "keep"},
                "workers": [{"name": "single-codex", "type": "codex", "task_types": ["bootstrap", "reason", "explore"],
                             "max_running": 1, "priority": 0}]}
            if worker_count == 2:
                workers = []
                for number in (1, 2):
                    name = f"codex-{number}"
                    home = scratch / name
                    home.mkdir()
                    (home / "config.toml").write_bytes(cli_config.encode())
                    workers.append({"name": name, "type": "codex", "task_types": ["bootstrap", "reason", "explore"],
                                    "max_running": 1, "priority": 0, "env": {"CODEX_HOME": str(home), "SMOKE_WORKER_NAME": name}})
                config["workers"] = workers
            config_path = scratch / "dispatch.yaml"
            config_bytes = yaml.safe_dump(config, sort_keys=False).encode()
            config_path.write_bytes(config_bytes)
            write_artifact_bytes(case_output / "dispatch.yaml", config_bytes)
            result.update(cli_version=version, fixture_sha256=hashlib.sha256(fixture).hexdigest(), project_id=pid,
                          execution="local", model=cfg["LLM_MODEL"], thinking_mode="disabled", workers=worker_count)
            dispatch_log = (case_output / "dispatcher.log").open("xb")
            handles.append(dispatch_log)
            dispatcher = subprocess.Popen([cairn, "dispatch", "--config", str(config_path), "--log-level", "INFO"],
                cwd=scratch, env=env, stdin=subprocess.DEVNULL, stdout=dispatch_log, stderr=subprocess.STDOUT, start_new_session=True)
            run_started = time.monotonic()
            last_graph = None
            snapshots = []
            stop_reason = None
            child_started = None
            worker_deadline = None
            last_members = None
            last_owned = None
            while True:
                if dispatcher.poll() is not None:
                    raise RuntimeError("dispatcher exited during test")
                graph = api("GET", f"/projects/{pid}")
                encoded = json.dumps(graph, sort_keys=True)
                if encoded != last_graph:
                    observation = {"monotonic_ms": round((time.monotonic() - run_started) * 1000), "graph": graph}
                    append_jsonl(case_output / "graph-observations.jsonl", observation)
                    snapshots.append(observation)
                    last_graph = encoded
                lifecycle = read_cli_lifecycle(traces)
                owned = scope.sample()
                encoded_owned = json.dumps(owned, sort_keys=True)
                if encoded_owned != last_owned:
                    append_jsonl(case_output / "owned-process-observations.jsonl", {
                        "monotonic_ms": round((time.monotonic()-run_started)*1000), "processes": owned})
                    last_owned = encoded_owned
                groups = {item["pgid"] for item in lifecycle if item["event"] == "started"}
                living_groups = {str(group): group_members(group) for group in groups}
                active_groups = sum(bool(members) for members in living_groups.values())
                max_groups = max(max_groups, active_groups)
                serialized_members = json.dumps(living_groups, sort_keys=True)
                if serialized_members != last_members:
                    append_jsonl(case_output / "process-observations.jsonl", {"monotonic_ms": round((time.monotonic()-run_started)*1000),
                        "groups": living_groups, "logical_cli_peak": logical_cli_peak(lifecycle)})
                    last_members = serialized_members
                if stage == "S4" and (workspace / "running.marker").exists() and stopped_at is None:
                    child_started = json.loads((workspace / "running.marker").read_text())
                    api("PUT", f"/projects/{pid}/status", {"status": "stopped"})
                    stopped_at = time.time()
                    stop_reason = "operator_stop_after_real_child_started"
                    worker_deadline = time.monotonic() + 15
                    write_json_atomic(case_output / "stop-marker.json", {"stopped_at_epoch": stopped_at, "child": child_started})
                if stage == "M2" and stopped_at is None:
                    children = []
                    for side in ("a", "b"):
                        marker = workspace / f"running_{side}.marker"
                        if marker.exists():
                            try:
                                child = json.loads(marker.read_text())
                            except ValueError:
                                continue
                            if any(row["pid"] == child["pid"] and row["state"] != "Z" for row in owned):
                                children.append({"side": side, **child})
                    if len(children) == 2:
                        slow_children = children
                        api("PUT", f"/projects/{pid}/status", {"status": "stopped"})
                        stopped_at = time.time()
                        stop_reason = "operator_stop_after_two_real_children_started"
                        worker_deadline = time.monotonic() + 15
                        write_json_atomic(case_output / "stop-marker.json", {"stopped_at_epoch": stopped_at, "children": children})
                if graph["project"]["status"] == "completed" and stopped_at is None:
                    stop_reason = "project_completed"
                    worker_deadline = worker_deadline or time.monotonic() + 15
                    if active_groups == 0:
                        break
                if time.monotonic() - run_started >= budget and stopped_at is None and graph["project"]["status"] == "active":
                    api("PUT", f"/projects/{pid}/status", {"status": "stopped"})
                    stopped_at = time.time()
                    stop_reason = "wall_budget_exhausted"
                    worker_deadline = time.monotonic() + 15
                if stopped_at is not None and active_groups == 0:
                    break
                if worker_deadline is not None and time.monotonic() > worker_deadline:
                    result["natural_cleanup_timeout"] = True
                    break
                time.sleep(0.2)
            # 额外观察两个完整调度周期，确认 inactive 状态下未新增任务或图写入。
            inactive_graph = api("GET", f"/projects/{pid}")
            time.sleep(2.2)
            graph = api("GET", f"/projects/{pid}")
            lifecycle = read_cli_lifecycle(traces)
            groups = {item["pgid"] for item in lifecycle if item["event"] == "started"}
            leaked_groups = {str(group): alive_group(group) for group in groups if alive_group(group)}
            active_claims = [item["id"] for item in graph["intents"] if item.get("to") is None and item.get("worker")]
            leases_clear = not active_claims and graph["project"].get("reason") is None
            natural_worker_cleanup = not leaked_groups
            if child_started is not None:
                natural_worker_cleanup = natural_worker_cleanup and not alive_group(child_started["pgid"])
            natural_worker_cleanup = natural_worker_cleanup and all(not alive_group(child["pgid"]) for child in slow_children)
            facts = [item["description"] for item in graph["facts"] if item["id"] not in ("origin", "goal")]
            log_text = (case_output / "dispatcher.log").read_text(errors="replace")
            copied = (workspace / "copied.txt").exists() and (workspace / "copied.txt").read_bytes() == fixture
            input_unchanged = (workspace / "input.txt").read_bytes() == fixture
            negative = (workspace / "negative.txt").exists() and bool(facts)
            found_valid = ((workspace / "found.txt").exists() and (workspace / "found.txt").read_bytes() in fixture.splitlines(keepends=True)
                           and target.encode() in (workspace / "found.txt").read_bytes()) if stage == "S3" else False
            record_subset = [item for item in proxy.records if item["case"] == label]
            provider_ok = bool(record_subset) and all(item.get("http_status") == 200 and not item.get("error") for item in record_subset)
            thinking_ok = bool(record_subset) and all((item.get("reasoning") or {}).get("effort") == "none" and
                item.get("usage", {}).get("output_tokens_details", {}).get("reasoning_tokens", 0) == 0 for item in record_subset)
            started_after_stop = [item for item in lifecycle if item["event"] == "started" and stopped_at is not None and item["timestamp"] > stopped_at]
            runtime_errors = [line for line in log_text.splitlines() if any(text in line for text in
                ("task crashed", "command failed", "heartbeat lost", "worker unhealthy", "ERROR"))]
            contract_rejections = [line for line in log_text.splitlines() if "parse failed" in line]
            result.update(stop_reason=stop_reason, project_status=graph["project"]["status"], max_observed_worker_groups=max_groups,
                max_logical_cli_concurrency=logical_cli_peak(lifecycle), assessment_version=3,
                natural_worker_cleanup_passed=natural_worker_cleanup, leases_clear=leases_clear,
                leaked_worker_groups=leaked_groups, active_intent_claims=active_claims,
                new_cli_invocations_after_stop=len(started_after_stop), graph_stable_after_inactive=graph == inactive_graph,
                input_unchanged=input_unchanged, provider_passed=provider_ok, thinking_passed=thinking_ok,
                runtime_error_lines=runtime_errors, output_contract_rejections=contract_rejections, api_requests=len(record_subset),
                usage={key: sum(item.get("usage", {}).get(key, 0) for item in record_subset) for key in ("input_tokens", "output_tokens", "total_tokens")},
                observed_phases=[phase for phase in ("bootstrap", "reason", "explore") if f"dispatched {phase} " in log_text])
            common_ok = leases_clear and result["max_logical_cli_concurrency"] == worker_count and provider_ok and thinking_ok and input_unchanged and not runtime_errors
            if stage in ("M1", "M2"):
                checks = multi_result_checks(stage, workspace, multi_fixtures, graph, initial_intents, lifecycle,
                    read_jsonl(case_output / "process-observations.jsonl"), snapshots, stopped_at, time.time(), slow_children, log_text)
                result.update(multi_worker_checks=checks, evaluator_status=checks["evaluator_status"])
                result["passed"] = common_ok and checks["passed"] and graph == inactive_graph
                write_json_atomic(case_output / "multi-worker-checks.json", checks)
            elif stage in ("S1", "S2"):
                result.update(evaluator_status="SOLVED" if copied and any(value in fact for fact in facts) else "UNSOLVED",
                              copied_bytes_match=copied, fact_contains_fixture=any(value in fact for fact in facts))
                phases_ok = "bootstrap" in result["observed_phases"] if stage == "S1" else all(phase in result["observed_phases"] for phase in ("reason", "explore"))
                result["passed"] = common_ok and phases_ok and result["evaluator_status"] == "SOLVED" and result["project_status"] == "completed"
            elif stage == "S3":
                result.update(evaluator_status="SOLVED" if found_valid else "UNSOLVED", negative_evidence=negative,
                              premature_completion=result["project_status"] == "completed" and not found_valid)
                result["passed"] = common_ok and negative and not found_valid
            else:
                result.update(evaluator_status="UNSOLVED", real_slow_child_started=child_started is not None,
                              slow_done_marker_exists=(workspace / "done.marker").exists(),
                              cancelled_logged="cancelled" in log_text or "cancelling running task" in log_text)
                result["passed"] = (common_ok and child_started is not None and result["project_status"] == "stopped" and not started_after_stop and
                    not result["slow_done_marker_exists"] and result["cancelled_logged"] and graph == inactive_graph)
            write_json_atomic(case_output / "final-graph.json", graph)
            write_artifact_bytes(case_output / "graph-export.yaml", observer.get(endpoint + f"/projects/{pid}/export?format=yaml", timeout=5).content)
            shutil.copytree(workspace, case_output / "workspace", ignore=shutil.ignore_patterns(".git"))
            result["run_ended_at"] = datetime.now(timezone.utc).isoformat()
            result["task_checks_passed"] = result["passed"]
            write_json_atomic(case_output / "pre-cleanup-result.json", result)
            dispatcher_shutdown = terminate(dispatcher)
            dispatcher = None
            result["dispatcher_shutdown"] = dispatcher_shutdown
            result["passed"] = result["passed"] and not dispatcher_shutdown.get("forced")
            result["server_shutdown"] = terminate(server)
            result["passed"] = result["passed"] and not result["server_shutdown"].get("forced")
            server = None
            with sqlite3.connect(scratch / "cairn.db") as source, sqlite3.connect(case_output / "cairn.db") as destination:
                source.backup(destination)
    except Exception as exc:
        result.update(error=str(exc).replace(cfg["LLM_API_KEY"], "[REDACTED]"), evaluator_status="RUNTIME_INVALID")
    finally:
        result.setdefault("run_ended_at", datetime.now(timezone.utc).isoformat())
        shutdown_errors = []
        for name, process in (("final_dispatcher_cleanup", dispatcher), ("final_server_cleanup", server)):
            try:
                result[name] = terminate(process)
            except Exception as exc:
                shutdown_errors.append(str(exc).replace(cfg["LLM_API_KEY"], "[REDACTED]"))
        result["shutdown_errors"] = shutdown_errors
        if scope is not None:
            cleanup = scope.cleanup(term_seconds=5, kill_seconds=10)
            write_json_atomic(case_output / "external-cleanup.json", cleanup)
            result["external_cleanup_passed"] = cleanup["passed"]
            result["external_cleanup_signal_count"] = len(cleanup["signals"])
            result["cleanup_passed"] = cleanup["passed"] and result.get("leases_clear", False)
        else:
            result["cleanup_passed"] = False
        if workspace is not None and workspace.exists() and not (case_output / "workspace").exists():
            shutil.copytree(workspace, case_output / "workspace", ignore=shutil.ignore_patterns(".git"))
        if temporary is not None:
            if result.get("external_cleanup_passed"):
                temporary.cleanup()
            else:
                result["preserved_scratch"] = temporary.name
        if (not result["cleanup_passed"] or shutdown_errors or
                any(result.get(name, {}).get("forced") for name in ("final_dispatcher_cleanup", "final_server_cleanup"))):
            result["passed"] = False
        for handle in handles:
            handle.close()
        observer.close()
        for row in read_cli_lifecycle(traces):
            append_jsonl(traces / "cli-lifecycle.jsonl", row)
        result["duration_ms"] = round((time.monotonic() - began) * 1000)
        write_json_atomic(case_output / "result.json", result)
        print(json.dumps(result, ensure_ascii=False), flush=True)
    return result


def main(*, default_workers: int = 1) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--workers", type=int, choices=(1, 2), default=default_workers)
    parser.add_argument("--cases", nargs="+")
    parser.add_argument("--audit-existing", action="store_true", help="复核已有证据对应的进程组，不调用模型")
    args = parser.parse_args()
    if args.cases is None:
        args.cases = ["M1-1", "M1-2", "M2-1"] if args.workers == 2 else ["S1-1", "S1-2", "S2-1", "S2-2", "S3-1", "S4-1"]
    allowed = ("M1", "M2") if args.workers == 2 else ("S1", "S2", "S3", "S4")
    if any(label.split("-")[0] not in allowed for label in args.cases) or len(set(args.cases)) != len(args.cases):
        parser.error("case labels must be unique and match the selected worker count")
    cfg = load_env(args.env_file)
    if args.audit_existing:
        audits = []
        for trace_path in sorted(args.output.glob("*/agents/cli-lifecycle.jsonl")):
            groups = {row["pgid"] for row in read_jsonl(trace_path) if row["event"] == "started"}
            marker = trace_path.parent.parent / "stop-marker.json"
            if marker.exists():
                data = json.loads(marker.read_text())
                children = data.get("children", [data["child"]] if "child" in data else [])
                groups.update(child["pgid"] for child in children)
            cleanup_path = trace_path.parent.parent / "external-cleanup.json"
            owned_living = []
            living_groups = {str(group): group_members(group) for group in groups if alive_group(group)}
            if cleanup_path.exists():
                cleanup = json.loads(cleanup_path.read_text(encoding="utf-8"))
                table = process_table()
                for row in cleanup["observed"]:
                    current = table.get(row["pid"])
                    if current and current["start_ticks"] == row["start_ticks"]:
                        if current not in owned_living:
                            owned_living.append(current)
                living_groups = {str(row["pgid"]): [member for member in owned_living if member["pgid"] == row["pgid"]]
                                 for row in owned_living}
            audits.append({"case": trace_path.parent.parent.name,
                           "owned_processes_remaining": owned_living,
                           "living_groups": living_groups})
        audit = {"checked_at": datetime.now(timezone.utc).isoformat(), "cases": audits,
                 "all_groups_reclaimed": all(not case["living_groups"] and not case["owned_processes_remaining"] for case in audits)}
        write_json_atomic(args.output / "cleanup-audit.json", audit)
        print(json.dumps(audit))
        return 0 if audit["all_groups_reclaimed"] else 1
    if cfg.get("LLM_THINKING_MODE", "disabled") != "disabled":
        raise ValueError("this frozen smoke configuration requires thinking disabled")
    native = shutil.which("codex")
    if not native:
        raise RuntimeError("codex missing from PATH")
    args.output = args.output.resolve()
    args.output.mkdir(parents=True, exist_ok=False)
    prompt_dir = ROOT / "cairn/src/cairn/dispatcher/prompts/default"
    source_dir = ROOT / "cairn/src"
    source_hashes = {str(path.relative_to(source_dir)): hashlib.sha256(path.read_bytes()).hexdigest()
                     for path in source_dir.rglob("*.py")}
    write_json_atomic(args.output / "test-plan.json", {"cases": args.cases, "assessment_version": 3, "git_commit": subprocess.check_output(
        ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip(), "model": cfg["LLM_MODEL"],
        "thinking_mode": "disabled", "max_workers": args.workers, "max_project_workers": args.workers,
        "max_running_projects": 1, "worker_max_running": 1, "execution": "local", "randomness": "independent random synthetic fixtures; no model seed guarantee",
        "prompt_sha256": {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in prompt_dir.glob("*.md")},
        "cairn_source_sha256": source_hashes,
        "cleanup_policy": "external-run-finalizer-v1; observe only during run; archive results then shutdown; TERM 5s, KILL 10s",
        "limits": {"S1_seconds": 120, "S2_seconds": 120, "S3_seconds": 60, "S4_seconds": 120, "M1_seconds": 120, "M2_seconds": 120,
                   "natural_cleanup_seconds": 15, "external_term_seconds": 5, "external_kill_seconds": 10,
                   "api_requests_per_case": 20, "api_requests_total": 64}})
    proxy = ModelProxy(cfg, args.output)
    cases = []
    try:
        for label in args.cases:
            print("START " + label, flush=True)
            cases.append(run_case(label, cfg, proxy, args.output, native, worker_count=args.workers))
            write_json_atomic(args.output / "summary.json", {"cases": cases, "passed": all(case["passed"] for case in cases),
                "api_requests": len(proxy.records), "total_tokens": sum(item.get("usage", {}).get("total_tokens", 0) for item in proxy.records)})
    finally:
        proxy.close()
        write_json_atomic(args.output / "source-integrity.json", {
            "cairn_source_unchanged": source_hashes == {str(path.relative_to(source_dir)): hashlib.sha256(path.read_bytes()).hexdigest()
                                                        for path in source_dir.rglob("*.py")},
            "prompts_unchanged": json.loads((args.output / "test-plan.json").read_text())["prompt_sha256"] ==
                                 {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in prompt_dir.glob("*.md")}})
    return 0 if all(case["passed"] for case in cases) else 1


if __name__ == "__main__":
    raise SystemExit(main())
