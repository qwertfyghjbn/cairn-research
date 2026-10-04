"""在临时目录执行 Cairn Codex adapter，并记录真实请求参数和工具结果。"""

from __future__ import annotations

import argparse
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from experiments.protocol.io import write_artifact_bytes, write_json_atomic
from scripts.smoke_api_worker import load_env
from cairn.dispatcher.config import WorkerConfig
from cairn.dispatcher.contracts import parse_json_output, validate_explore_payload
from cairn.dispatcher.workers.adapters.codex import CodexDriver


def summarize(cfg: dict, records: list[dict], cases: list[dict], version: str) -> dict:
    disabled = [r for r in records if r["case"].startswith("smoke_disabled")]
    original = [r for r in records if r["case"].startswith("adapter_high")]
    expected = "none" if cfg.get("LLM_THINKING_MODE", "disabled") == "disabled" else "high"
    requests_ok = bool(records) and all(r.get("http_status") == 200 and r.get("model") == cfg["LLM_MODEL"] for r in records)
    disabled_ok = bool(disabled) and all(
        (r.get("reasoning") or {}).get("effort") == "none" and
        r.get("usage", {}).get("output_tokens_details", {}).get("reasoning_tokens") == 0 for r in disabled)
    return {"stage": "worker_cli_connectivity_smoke", "worker": "codex", "cli_version": version,
        "model": cfg["LLM_MODEL"], "requested_thinking_mode": cfg.get("LLM_THINKING_MODE", "disabled"),
        "execution": "wsl_host_with_container_driver_command", "cases": cases, "api_requests": len(records),
        "adapter_thinking_matches_env": bool(original) and all((r.get("reasoning") or {}).get("effort") == expected for r in original),
        "disabled_override_effective": disabled_ok, "api_requests_passed": requests_ok,
        "usage": {key: sum(r.get("usage", {}).get(key, 0) for r in records) for key in ("input_tokens", "output_tokens", "total_tokens")},
        "passed": len(cases) == 4 and all(c["passed"] for c in cases) and requests_ok and disabled_ok}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--summarize-existing", action="store_true", help="从已有证据重算摘要，不发送请求")
    args = parser.parse_args()
    args.output = args.output.resolve()
    cfg = load_env(args.env_file)
    if args.summarize_existing:
        records = json.loads((args.output / "request-evidence.json").read_text())
        old = json.loads((args.output / "cli-summary.json").read_text())
        summary = summarize(cfg, records, old["cases"], old["cli_version"])
        write_json_atomic(args.output / "cli-summary.json", summary)
        print(json.dumps({k: v for k, v in summary.items() if k != "cases"}))
        return 0 if summary["passed"] else 1
    args.output.mkdir(parents=True, exist_ok=False)
    secret = cfg["LLM_API_KEY"]
    base = cfg["LLM_BASE_URL"].rstrip("/")
    records = []
    lock = threading.Lock()
    start = time.monotonic()
    selected_case = ""

    class Proxy(BaseHTTPRequestHandler):
        def log_message(self, *unused):
            pass

        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            try:
                payload = json.loads(body)
            except ValueError:
                self.send_error(400)
                return
            with lock:
                if len(records) >= 12 or time.monotonic() - start > 300 or self.path != "/responses":
                    self.send_error(429, "smoke request/time/path limit")
                    return
                record = {"case": selected_case, "model": payload.get("model"),
                          "reasoning": payload.get("reasoning"), "stream": payload.get("stream"),
                          "input_item_types": [x.get("type", "message") for x in payload.get("input", [])
                                               if isinstance(x, dict)],
                          "tools": [x.get("name", x.get("type")) for x in payload.get("tools", [])]}
                records.append(record)
            began = time.monotonic()
            try:
                req = urllib.request.Request(base + "/responses", data=body,
                    headers={"Authorization": "Bearer " + secret, "Content-Type": "application/json"},
                    method="POST")
                with urllib.request.urlopen(req, timeout=45) as upstream:
                    result = upstream.read()
                    status = upstream.status
                    content_type = upstream.headers.get("Content-Type", "application/json")
            except urllib.error.HTTPError as exc:
                status = exc.code
                result = exc.read()
                content_type = "application/json"
            except Exception as exc:
                status = 502
                result = json.dumps({"error": {"message": str(exc).replace(secret, "[REDACTED]")}}).encode()
                content_type = "application/json"
            record["http_status"] = status
            record["duration_ms"] = round((time.monotonic() - began) * 1000)
            result = result.replace(secret.encode(), b"[REDACTED]")
            events = []
            if "text/event-stream" in content_type:
                for line in result.decode("utf-8", errors="replace").splitlines():
                    if line.startswith("data: "):
                        try:
                            events.append(json.loads(line[6:]))
                        except ValueError:
                            pass
            else:
                try:
                    events.append(json.loads(result))
                except ValueError:
                    pass
            for event in events:
                response = event.get("response", event)
                if response.get("usage"):
                    record["usage"] = response["usage"]
                    record["returned_model"] = response.get("model")
                    record["output_types"] = [item.get("type") for item in response.get("output", [])]
                if event.get("type") in ("response.failed", "error") or event.get("error"):
                    record["error"] = event
            with lock:
                write_json_atomic(args.output / "request-evidence.json", records)
            try:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(result)))
                self.end_headers()
                self.wfile.write(result)
            except (BrokenPipeError, ConnectionResetError):
                pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    driver = CodexDriver()
    worker = WorkerConfig(name="stage2-codex", type="codex", task_types=["explore"], max_running=1, priority=0,
        env={"CODEX_MODEL": cfg["LLM_MODEL"], "CODEX_BASE_URL": f"http://127.0.0.1:{server.server_port}",
             "OPENAI_API_KEY": "smoke-proxy-token"})
    cases = []
    version = subprocess.run(["codex", "--version"], capture_output=True, text=True, timeout=10).stdout.strip()

    def invoke(label: str, argv: list[str], workdir: Path, env: dict) -> dict:
        nonlocal selected_case
        selected_case = label
        began = time.monotonic()
        process = subprocess.Popen(argv, cwd=workdir, env=env, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        timed_out = False
        try:
            stdout, stderr = process.communicate(timeout=100)
        except subprocess.TimeoutExpired:
            timed_out = True
            os.killpg(process.pid, signal.SIGTERM)
            try:
                stdout, stderr = process.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                stdout, stderr = process.communicate(timeout=5)
        stdout = stdout.replace(secret.encode(), b"[REDACTED]")
        stderr = stderr.replace(secret.encode(), b"[REDACTED]")
        write_artifact_bytes(args.output / (label + ".stdout.txt"), stdout)
        write_artifact_bytes(args.output / (label + ".stderr.txt"), stderr)
        result = {"case": label, "returncode": process.returncode, "timed_out": timed_out,
                  "duration_ms": round((time.monotonic() - began) * 1000)}
        try:
            outcome, description = validate_explore_payload(parse_json_output(
                driver.extract_response_text(stdout.decode(), stderr.decode())))
            result.update(outcome=outcome, description=description)
        except ValueError as exc:
            result["contract_error"] = str(exc)
        result["session_id"] = driver.extract_session(None, stdout.decode(), stderr.decode())
        print(json.dumps({k: v for k, v in result.items() if k not in ("description", "session_id")}), flush=True)
        return result

    try:
        with tempfile.TemporaryDirectory(prefix="cairn-stage2-worker-") as scratch:
            scratch_path = Path(scratch)
            cli_home = scratch_path / "cli-config"
            cli_home.mkdir()
            env = {"PATH": os.environ["PATH"], "HOME": str(scratch_path), "CODEX_HOME": str(cli_home),
                   "OPENAI_API_KEY": "smoke-proxy-token", "LANG": "C.UTF-8", "TERM": "dumb"}
            for label, override in (("adapter_high", False), ("smoke_disabled", True)):
                if time.monotonic() - start > 250:
                    break
                workdir = scratch_path / label
                workdir.mkdir()
                subprocess.run(["git", "init", "-q", str(workdir)], check=True, env=env)
                value = "SMOKE_" + secrets.token_hex(12)
                fixture = (value + "\n").encode()
                (workdir / "input.txt").write_bytes(fixture)
                prompt = (
                    "This is a synthetic smoke test. Work only in the current directory. "
                    "Use a shell tool to read input.txt and copy its exact bytes to copied.txt. "
                    "Do not inspect parent directories or use network commands. "
                    "Return ONLY a JSON object with accepted=true, data={description: VALUE}, "
                    "where VALUE is the single line from input.txt, without its trailing newline."
                )
                argv = driver.build_execute(worker, prompt, None).argv
                if override:
                    index = argv.index("--")
                    argv[index:index] = ["-c", 'model_reasoning_effort="none"']
                result = invoke(label + "_execute", argv, workdir, env)
                result["fixture_sha256"] = hashlib.sha256(fixture).hexdigest()
                result["copied_bytes_match"] = (workdir / "copied.txt").is_file() and (workdir / "copied.txt").read_bytes() == fixture
                result["description_matches"] = result.get("description") == value
                result["passed"] = (result["returncode"] == 0 and not result["timed_out"] and
                    result["copied_bytes_match"] and result["description_matches"])
                result.pop("description", None)
                cases.append(result)
                if result["passed"] and result.get("session_id"):
                    prompt2 = ("Do not use any tools. Recall the value read from input.txt in this session. "
                               "Reply ONLY with accepted=true and data={description: the recalled value} as a JSON object.")
                    argv2 = driver.build_conclude(worker, prompt2, result["session_id"])
                    if override:
                        index = argv2.index("--")
                        argv2[index:index] = ["-c", 'model_reasoning_effort="none"']
                    resumed = invoke(label + "_resume", argv2, workdir, env)
                    resumed["description_matches"] = resumed.get("description") == value
                    resumed["passed"] = resumed["returncode"] == 0 and not resumed["timed_out"] and resumed["description_matches"]
                    resumed.pop("description", None)
                    cases.append(resumed)
                write_json_atomic(args.output / "cli-cases.json", cases)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    summary = summarize(cfg, records, cases, version)
    write_json_atomic(args.output / "cli-summary.json", summary)
    print(json.dumps({k: v for k, v in summary.items() if k != "cases"}, ensure_ascii=False), flush=True)
    return 0 if summary["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
