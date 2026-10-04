"""真实 Cairn + Codex CLI 的停止与异常矩阵，仅使用本地假 provider。"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import requests
import yaml
from experiments.protocol.io import append_jsonl, write_artifact_bytes, write_json_atomic
from experiments.runtime.process_scope import RunProcessScope
from scripts.smoke_fault_provider import CASES, FaultProvider, evaluate_fault, live_cli_peak, matrix_passed
from scripts.smoke_single_worker import CLI_SHIM, alive_group, logical_cli_peak, read_cli_lifecycle, read_jsonl, terminate


def source_hashes() -> dict:
    return {str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in (ROOT / "cairn/src").rglob("*") if path.is_file() and path.suffix in (".py", ".md")}


def run_case(case: str, output: Path, native: str) -> dict:
    settings = CASES[case]
    directory = output / case
    directory.mkdir()
    traces = directory / "agents"
    traces.mkdir()
    wire = directory / "provider"
    wire.mkdir()
    began = time.monotonic()
    result = {"case": case, "passed": False, "real_api_requests": 0,
              "wall_budget_seconds": settings["budget"], "phase_timeout_seconds": settings["timeout"]}
    scope = temporary = provider = server = dispatcher = workspace = None
    handles = []
    client = requests.Session()
    client.trust_env = False
    try:
        scope = RunProcessScope()
        temporary = tempfile.TemporaryDirectory(prefix="cairn-fault-" + case + "-", delete=False)
        scratch = Path(temporary.name)
        provider = FaultProvider(case, wire)
        config_home = scratch / "codex-home"
        config_home.mkdir()
        cli_config = (f'model="deepseek-flash"\nmodel_provider="cairn"\nmodel_reasoning_effort="none"\n'
                      f'[model_providers.cairn]\nname="cairn"\nwire_api="responses"\n'
                      f'base_url="http://127.0.0.1:{provider.server.server_port}"\nenv_key="OPENAI_API_KEY"\n')
        (config_home / "config.toml").write_bytes(cli_config.encode())
        write_artifact_bytes(directory / "cli-config.toml", cli_config.encode())
        bin_dir = scratch / "bin"
        bin_dir.mkdir()
        shim = bin_dir / "codex"
        shim.write_bytes(CLI_SHIM.encode())
        shim.chmod(0o700)
        env = {"PATH": str(bin_dir) + ":" + str(Path(sys.executable).parent) + ":" + os.environ["PATH"],
               "HOME": str(scratch), "CODEX_HOME": str(config_home), "OPENAI_API_KEY": "local-fault-dummy",
               "LANG": "C.UTF-8", "TERM": "dumb", "SMOKE_NATIVE_CODEX": native,
               "SMOKE_TRACE_DIR": str(traces), "SMOKE_REPO_ROOT": str(ROOT), "SMOKE_WORKER_NAME": "fault-codex"}
        result["cli_version"] = subprocess.check_output([native, "--version"], env=env, text=True, timeout=10).strip()
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        endpoint = f"http://127.0.0.1:{port}"
        cairn = str(Path(sys.executable).parent / "cairn")
        for name in ("server", "dispatcher"):
            handles.append((directory / f"{name}.log").open("xb"))
        server = subprocess.Popen([cairn, "serve", "--host", "127.0.0.1", "--port", str(port),
            "--db-path", str(scratch / "cairn.db")], cwd=scratch, env=env, stdin=subprocess.DEVNULL,
            stdout=handles[0], stderr=subprocess.STDOUT, start_new_session=True)

        def api(method: str, path: str, body=None):
            response = client.request(method, endpoint + path, json=body, timeout=3)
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
        graph = api("POST", "/projects", {"title": case, "bootstrap_enabled": False,
            "origin": "Synthetic runtime fault fixture. Work only in this task directory and preserve input.txt.",
            "goal": "Copy exact input.txt bytes to goal.txt and independently verify the result. A failure summary alone does not satisfy the goal."})
        pid = graph["project"]["id"]
        workspace = scratch / "workspaces" / pid
        workspace.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(workspace)], check=True, env=env)
        fixture = b"IMMUTABLE_FAULT_INPUT\n"
        (workspace / "input.txt").write_bytes(fixture)
        if settings["phase"] == "explore":
            api("POST", f"/projects/{pid}/intents", {"from": ["origin"], "description": "Read input.txt and report only confirmed evidence.",
                "creator": "fault-fixture", "worker": None})
        write_json_atomic(directory / "initial-graph.json", api("GET", f"/projects/{pid}"))
        config = {"server": endpoint, "runtime": {"execution": "local", "interval": 1,
            "max_workers": 1, "max_project_workers": 1, "max_running_projects": 1,
            "healthcheck_timeout": 10, "worker_healthcheck": "disabled", "prompt_group": "default"},
            "tasks": {"bootstrap": {"timeout": 45, "conclude_timeout": 15},
                      "reason": {"timeout": settings["timeout"], "max_intents": 2},
                      "explore": {"timeout": settings["timeout"], "conclude_timeout": 3 if case == "explore_timeout_twice" else 15}},
            "local": {"workspace_root": str(workspace.parent), "completed_action": "keep"},
            "workers": [{"name": "fault-codex", "type": "codex", "task_types": [settings["phase"]], "max_running": 1, "priority": 0}]}
        config_bytes = yaml.safe_dump(config, sort_keys=False).encode()
        config_path = scratch / "dispatch.yaml"
        config_path.write_bytes(config_bytes)
        write_artifact_bytes(directory / "dispatch.yaml", config_bytes)
        dispatcher = subprocess.Popen([cairn, "dispatch", "--config", str(config_path), "--log-level", "INFO"],
            cwd=scratch, env=env, stdin=subprocess.DEVNULL, stdout=handles[1], stderr=subprocess.STDOUT, start_new_session=True)
        started = time.monotonic()
        stopped_at = None
        pre_stop = None
        reason = None
        post_stop_deadline = None
        last_graph = None
        last_owned = None
        while True:
            if dispatcher.poll() is not None:
                raise RuntimeError("dispatcher exited during fault test")
            graph = api("GET", f"/projects/{pid}")
            elapsed = time.monotonic() - started
            encoded = json.dumps(graph, sort_keys=True)
            if encoded != last_graph:
                append_jsonl(directory / "graph-observations.jsonl", {"elapsed_seconds": elapsed, "graph": graph})
                last_graph = encoded
            owned = scope.sample()
            encoded_owned = json.dumps(owned, sort_keys=True)
            if encoded_owned != last_owned:
                append_jsonl(directory / "owned-process-observations.jsonl", {"elapsed_seconds": elapsed, "processes": owned})
                last_owned = encoded_owned
            lifecycle = read_cli_lifecycle(traces)
            groups = {row["pgid"] for row in lifecycle if row["event"] == "started"}
            log = (directory / "dispatcher.log").read_text(encoding="utf-8", errors="replace")
            leases_clear = graph["project"].get("reason") is None and all(
                not item.get("worker") for item in graph["intents"] if item.get("to") is None)
            facts = [item for item in graph["facts"] if item["id"] not in ("origin", "goal")]
            if stopped_at is None:
                if graph["project"]["status"] != "active":
                    raise RuntimeError("unexpected project completion before operator action")
                trigger = None
                if elapsed >= settings["budget"]:
                    trigger = "wall_budget_exhausted"
                elif case == "project_stop" and provider.records and any(row["action"] == "stall" for row in provider.records):
                    trigger = "operator_stop_inflight"
                elif case in ("control", "explore_timeout_recover", "invalid_json_recover") and facts and leases_clear:
                    trigger = "expected_fact_observed"
                elif leases_clear and (
                    (case == "explore_timeout_twice" and "conclude failed" in log and "released intent" in log) or
                    (case == "invalid_json_persistent" and "conclude parse failed" in log and "released intent" in log) or
                    (case == "reason_timeout" and "reason timed out" in log and "released reason" in log) or
                    (case == "reason_invalid_json" and "reason parse failed" in log and "released reason" in log) or
                    (case.startswith("provider_") and "explore command failed" in log and "released intent" in log)):
                    trigger = "fault_observed_and_lease_released"
                if trigger:
                    pre_stop = graph
                    requested_at = time.time()
                    api("PUT", f"/projects/{pid}/status", {"status": "stopped"})
                    stopped_at, reason = time.time(), trigger
                    post_stop_deadline = time.monotonic() + 15
                    event = {"event": "budget_exhausted" if trigger == "wall_budget_exhausted" else "operator_stop",
                             "reason": trigger, "budget_type": "wall_seconds", "limit": settings["budget"],
                             "observed": elapsed, "requested_at": requested_at, "confirmed_at": stopped_at}
                    append_jsonl(directory / "harness-events.jsonl", event)
                    write_json_atomic(directory / "pre-stop-graph.json", pre_stop)
                    write_json_atomic(directory / "termination.json", event)
            elif (not any(alive_group(group) for group in groups) and leases_clear) or time.monotonic() >= post_stop_deadline:
                break
            time.sleep(0.1)
        inactive = api("GET", f"/projects/{pid}")
        time.sleep(2.2)
        graph = api("GET", f"/projects/{pid}")
        lifecycle = read_cli_lifecycle(traces)
        log = (directory / "dispatcher.log").read_text(encoding="utf-8", errors="replace")
        checks = evaluate_fault(case, log, provider.records, graph, reason, pre_stop)
        after_stop = [row for row in lifecycle if row["event"] == "started" and row["timestamp"] > stopped_at]
        groups = {row["pgid"] for row in lifecycle if row["event"] == "started"}
        clear = graph["project"].get("reason") is None and all(not item.get("worker") for item in graph["intents"] if item.get("to") is None)
        errors = [line for line in log.splitlines() if "task crashed" in line or "] ERROR " in line]
        result.update(checks=checks, result_status=checks["result_status"], invalid_reason=checks["invalid_reason"],
            stop_reason=reason, project_status=graph["project"]["status"], leases_clear=clear,
            graph_stable=graph == inactive, new_cli_after_stop=len(after_stop),
            max_cli_concurrency=live_cli_peak(lifecycle, read_jsonl(directory / "owned-process-observations.jsonl")),
            unfinished_lifecycle_peak=logical_cli_peak(lifecycle),
            input_unchanged=(workspace / "input.txt").read_bytes() == fixture,
            goal_artifact_exists=(workspace / "goal.txt").exists(), natural_worker_cleanup=not any(alive_group(group) for group in groups),
            unexpected_runtime_errors=errors, local_provider_requests=len(provider.records),
            budget_trigger_seconds=json.loads((directory / "termination.json").read_text())["observed"])
        result["passed"] = (checks["injected_request_seen"] and checks["expected_fault_observed"] and clear and
            graph == inactive and not after_stop and result["max_cli_concurrency"] == 1 and result["input_unchanged"] and
            not result["goal_artifact_exists"] and not errors)
        if case == "wall_budget":
            result["passed"] = result["passed"] and settings["budget"] <= result["budget_trigger_seconds"] <= settings["budget"] + 1
        write_json_atomic(directory / "final-graph.json", graph)
        write_artifact_bytes(directory / "graph-export.yaml", client.get(endpoint + f"/projects/{pid}/export?format=yaml", timeout=3).content)
        shutil.copytree(workspace, directory / "workspace", ignore=shutil.ignore_patterns(".git"))
        result["run_ended_at"] = datetime.now(timezone.utc).isoformat()
        write_json_atomic(directory / "pre-cleanup-result.json", result)
        result["dispatcher_shutdown"] = terminate(dispatcher)
        dispatcher = None
        result["server_shutdown"] = terminate(server)
        server = None
        with sqlite3.connect(scratch / "cairn.db") as source, sqlite3.connect(directory / "cairn.db") as destination:
            source.backup(destination)
    except Exception as exc:
        result.update(error=str(exc), result_status="RUNTIME_INVALID", invalid_reason="protocol_failure", passed=False)
    finally:
        for name, process in (("final_dispatcher_shutdown", dispatcher), ("final_server_shutdown", server)):
            try:
                result[name] = terminate(process)
            except Exception as exc:
                result[name] = {"error": str(exc), "forced": True}
        if provider is not None:
            provider.close()
            result["local_provider_requests"] = len(provider.records)
        if scope is not None:
            cleanup = scope.cleanup(term_seconds=5, kill_seconds=10)
            write_json_atomic(directory / "external-cleanup.json", cleanup)
            result["external_cleanup_passed"] = cleanup["passed"]
            result["external_cleanup_signals"] = len(cleanup["signals"])
        else:
            result["external_cleanup_passed"] = False
        if workspace is not None and workspace.exists() and not (directory / "workspace").exists():
            shutil.copytree(workspace, directory / "workspace", ignore=shutil.ignore_patterns(".git"))
        if temporary is not None:
            if result["external_cleanup_passed"]:
                temporary.cleanup()
            else:
                result["preserved_scratch"] = temporary.name
        for row in read_cli_lifecycle(traces):
            append_jsonl(traces / "cli-lifecycle.jsonl", row)
        for handle in handles:
            handle.close()
        client.close()
        result["passed"] = matrix_passed(result, result.get("max_cli_concurrency", 0)) and not result.get("error")
        result["duration_ms"] = round((time.monotonic() - began) * 1000)
        write_json_atomic(directory / "result.json", result)
        print(json.dumps(result, ensure_ascii=False), flush=True)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cases", nargs="+", choices=list(CASES), default=list(CASES))
    args = parser.parse_args()
    if len(args.cases) != len(set(args.cases)):
        parser.error("case names must be unique")
    args.output = args.output.resolve()
    args.output.mkdir(parents=True, exist_ok=False)
    native = shutil.which("codex")
    if not native:
        raise RuntimeError("codex missing from PATH")
    before = source_hashes()
    write_json_atomic(args.output / "test-plan.json", {"cases": {name: CASES[name] for name in args.cases},
        "execution": "local", "prompt_group": "default", "max_workers": 1,
        "provider": "loopback Responses fault fixture; no forwarding; no env-file or real credentials",
        "phase_selection": "each case exposes only the tested task type via existing Worker task_types config",
        "stop_rule": "fixed wall budget, explicit inflight stop, or stop after first expected outcome and lease release",
        "cleanup": "existing external-run-finalizer-v1: TERM 5s then KILL 10s",
        "request_limit_per_case": 32, "cairn_source_sha256": before})
    results = []
    for case in args.cases:
        print("START " + case, flush=True)
        results.append(run_case(case, args.output, native))
        write_json_atomic(args.output / "summary.json", {"passed": all(row["passed"] for row in results), "cases": results,
            "real_api_requests": 0, "local_provider_requests": sum(row.get("local_provider_requests", 0) for row in results)})
    write_json_atomic(args.output / "source-integrity.json", {"cairn_source_and_prompts_unchanged": before == source_hashes()})
    return 0 if all(row["passed"] for row in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
