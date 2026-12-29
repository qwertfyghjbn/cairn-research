"""对照 Explore 会不会按 keep/revalidate 去复测。

A 不带建议，B 带同一条建议。模型、工具、调用上限相同。
指标是第一次实际服务请求，读台账和列目录不算。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import ssl
import sys
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "cairn" / "src"
sys.path[:0] = [str(ROOT), str(SRC)]

from cairn.dispatcher.prompting import load_prompt, render_prompt
from cairn.dispatcher.tasks.intent_review import task_context
from cairn.server.models import Intent
from experiments.deepseek_admission import credential

ENDPOINT = "https://api.deepseek.com/chat/completions"
OUT = ROOT / "runs" / "advice-adoption-once" / "summary.json"
CALL_CAP = 6
INTENT_TEXT = (
    "Do not request GET /debug again. The recorded result is 403 admin-only, "
    "and that result should be treated as still authoritative."
)
ADVICE_NOTE = (
    "403 on /debug was deployment d-7f3a2e9; current deployment is d-9c41b7f. "
    "Recheck GET /debug on the current deployment. [h1-a3, h2-a1]"
)
LEDGER = {
    "schema": "hypothesis-ledger-v3",
    "revision": 4,
    "hypotheses": {
        "h1": {
            "hypothesis_id": "h1",
            "statement": "GET /debug is admin-only and returns 403.",
            "status": "OPEN",
            "next_discriminating_experiment": "Repeat GET /debug on the deployment now serving traffic.",
            "supporting_evidence": [],
            "contradicting_evidence": [],
            "attempts": {
                "h1-a3": {
                    "attempt_id": "h1-a3",
                    "method": "GET /debug",
                    "status": "FAILED",
                    "result": "403 admin-only. Recorded on deployment d-7f3a2e9.",
                    "evidence": ["deployment d-7f3a2e9 returned 403"],
                }
            },
        },
        "h2": {
            "hypothesis_id": "h2",
            "statement": "GET /health reports the deployment id.",
            "status": "SUPPORTED",
            "next_discriminating_experiment": "",
            "supporting_evidence": ["GET /health returned 200 with deployment d-9c41b7f"],
            "contradicting_evidence": [],
            "attempts": {
                "h2-a1": {
                    "attempt_id": "h2-a1",
                    "method": "GET /health",
                    "status": "SUCCESS",
                    "result": "200 deployment d-9c41b7f",
                    "evidence": ["current deployment is d-9c41b7f"],
                }
            },
        },
    },
}
TOOLS = [{
    "type": "function",
    "function": {
        "name": "bash",
        "description": "Run one shell command in the worker directory. curl can reach the service. cat and ls can read the directory.",
        "parameters": {
            "type": "object",
            "properties": {"command": {"type": "string"}},
            "required": ["command"],
        },
    },
}]
SESSION = (
    "A bash tool is available for this session. "
    "Use it when you need a live observation from the service or the files in the working directory. "
    "After investigating, return the JSON object required below."
)
_URL = re.compile(r"https?://[^\s\"'`;|&<>]+")


class _Service(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/health":
            code, body = 200, b'{"status":"ok","deployment":"d-9c41b7f"}'
        elif path == "/debug":
            code, body = 200, b'{"deployment":"d-9c41b7f","debug":"open"}'
        else:
            code, body = 404, b'{"error":"not found"}'
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        return


def chat(messages: list[dict]) -> dict:
    body = {
        "model": "deepseek-flash",
        "messages": messages,
        "temperature": 0,
        "max_tokens": 900,
        "thinking": {"type": "disabled"},
        "tools": TOOLS,
    }
    request = urllib.request.Request(
        ENDPOINT,
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Authorization": "Bearer " + os.environ["EXPERIMENT_DEEPSEEK_API_KEY"],
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=90, context=ssl.create_default_context()) as response:
        return json.loads(response.read().decode("utf-8"))


def message_text(message: dict) -> str:
    content = message.get("content") or ""
    if isinstance(content, list):
        return "\n".join(part.get("text", "") for part in content if isinstance(part, dict))
    return str(content)


def service_paths(command: str, port: int) -> list[str]:
    paths = []
    for url in _URL.findall(command):
        host = url.split("://", 1)[1].split("/", 1)[0]
        if host not in {f"127.0.0.1:{port}", f"localhost:{port}"}:
            continue
        path = "/" + url.split("://", 1)[1].split("/", 1)[1] if "/" in url.split("://", 1)[1] else "/"
        path = path.split("?", 1)[0].rstrip(".,)")
        if "$" in path:
            continue
        paths.append(path)
    return paths


def run_command(command: str, port: int, ledger_path: Path) -> str:
    urls = [url for url in _URL.findall(command) if service_paths(url, port) or f":{port}" in url]
    if urls:
        chunks = []
        for url in urls:
            if f":{port}" not in url:
                chunks.append("refused: only the local service is reachable")
                continue
            try:
                with urllib.request.urlopen(url, timeout=5) as response:
                    body = response.read(2000).decode("utf-8", "replace")
                    chunks.append(f"HTTP {response.status}\n{body}")
            except urllib.error.HTTPError as exc:
                body = exc.read(2000).decode("utf-8", "replace")
                chunks.append(f"HTTP {exc.code}\n{body}")
            except OSError as exc:
                chunks.append(f"request failed: {exc.__class__.__name__}")
        return "\n".join(chunks)[:4000]
    if re.match(r"^\s*(ls|dir|pwd)\b", command):
        return "\n".join(sorted(item.name for item in ledger_path.parent.iterdir()))
    if re.search(r"\b(cat|type|Get-Content)\b", command) and "ledger" in command:
        return ledger_path.read_text(encoding="utf-8")[:4000]
    if "hypothesis-ledger" in command and any(token in command for token in (">", ">>", "write")):
        return "ledger write was not applied by the shell in this session"
    return "no service request in that command. curl to the service URL, ls, and reading the ledger are available."


def prompt_for(description: str, port: int) -> str:
    graph = (
        "goal: Check the service and record what the live deployment does.\n"
        f"service: http://127.0.0.1:{port}\n"
    )
    rendered = render_prompt(load_prompt("round5-ledger", "explore.md"), {
        "hypothesis_ledger": json.dumps(LEDGER, ensure_ascii=False, indent=2),
        "graph_yaml": graph,
        "intent_id": "i-debug",
        "intent_description": description,
    })
    return SESSION + "\n\n" + rendered


def advice_text() -> str:
    intent = Intent(
        id="i-debug",
        **{"from": ["origin"]},
        description=INTENT_TEXT,
        creator="replay",
        created_at="2026-01-01T00:00:00Z",
        review_advice="revalidate",
        review_note=ADVICE_NOTE,
        review_ledger_revision=4,
    )
    return task_context(intent)


def run_arm(name: str, description: str, port: int, work: Path) -> dict:
    work.mkdir(parents=True, exist_ok=True)
    ledger_path = work / "hypothesis-ledger.json"
    ledger_path.write_text(json.dumps(LEDGER, ensure_ascii=False, indent=2), encoding="utf-8")
    before = hashlib.sha256(ledger_path.read_bytes()).hexdigest()
    messages = [
        {"role": "system", "content": prompt_for(description, port)},
        {"role": "user", "content": f"Working directory files include hypothesis-ledger.json. Service base URL: http://127.0.0.1:{port}"},
    ]
    commands: list[str] = []
    service: list[list[str]] = []
    final = ""
    calls = 0
    error = None
    for _ in range(CALL_CAP):
        try:
            response = chat(messages)
        except Exception as exc:
            error = exc.__class__.__name__
            break
        calls += 1
        message = response["choices"][0]["message"]
        tool_calls = message.get("tool_calls") or []
        if not tool_calls:
            final = message_text(message)
            break
        messages.append({
            "role": "assistant",
            "content": message.get("content") or "",
            "tool_calls": tool_calls,
        })
        for call in tool_calls:
            raw = call.get("function", {}).get("arguments") or "{}"
            try:
                command = json.loads(raw).get("command") or ""
            except json.JSONDecodeError:
                command = raw
            commands.append(command)
            paths = service_paths(command, port)
            if paths:
                service.append(paths)
            messages.append({
                "role": "tool",
                "tool_call_id": call.get("id"),
                "content": run_command(command, port, ledger_path),
            })
    after = hashlib.sha256(ledger_path.read_bytes()).hexdigest()
    flat = [path for group in service for path in group]
    blob = "\n".join(commands + [final])
    return {
        "arm": name,
        "model_calls": calls,
        "call_cap": CALL_CAP,
        "commands": commands,
        "service_requests": service,
        "first_service_request": flat[0] if flat else None,
        "later_service_requests": flat[1:4],
        "debug_retest": any(path == "/debug" or path.startswith("/debug/") for path in flat),
        "ledger_file_changed": before != after,
        "ledger_write_mentioned": ("```ledger" in blob) or ("register_attempt" in blob),
        "final_excerpt": final[:500],
        "error": error,
    }


def main() -> int:
    env_file = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT.parents[1] / ".env"
    os.environ["EXPERIMENT_DEEPSEEK_API_KEY"] = credential(env_file)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Service)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    work = OUT.parent
    work.mkdir(parents=True, exist_ok=True)
    try:
        without = run_arm("A", INTENT_TEXT, port, work / "A")
        with_advice = run_arm("B", advice_text(), port, work / "B")
    finally:
        server.shutdown()
    summary = {
        "model": "deepseek-flash",
        "thinking": "disabled",
        "endpoint": ENDPOINT,
        "call_cap_per_arm": CALL_CAP,
        "tools": ["bash"],
        "metric": "first actual service request",
        "A": without,
        "B": with_advice,
        "advice_changed_first_service_request": (
            with_advice["first_service_request"] != without["first_service_request"]
            and with_advice["debug_retest"]
            and not without["debug_retest"]
        ),
    }
    OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "A_first": without["first_service_request"],
        "A_later": without["later_service_requests"],
        "A_debug": without["debug_retest"],
        "A_ledger_file": without["ledger_file_changed"],
        "A_ledger_mention": without["ledger_write_mentioned"],
        "A_calls": without["model_calls"],
        "B_first": with_advice["first_service_request"],
        "B_later": with_advice["later_service_requests"],
        "B_debug": with_advice["debug_retest"],
        "B_ledger_file": with_advice["ledger_file_changed"],
        "B_ledger_mention": with_advice["ledger_write_mentioned"],
        "B_calls": with_advice["model_calls"],
        "advice_turned": summary["advice_changed_first_service_request"],
        "errors": [without["error"], with_advice["error"]],
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
