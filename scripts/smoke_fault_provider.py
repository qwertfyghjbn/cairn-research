"""仅绑定 loopback 的 Responses 故障注入服务；不读取密钥、不转发任何请求。"""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
import time
import uuid

from experiments.protocol.io import append_jsonl, write_artifact_bytes, write_json_atomic


CASES = {
    "control": {"mode": "valid", "phase": "explore", "budget": 30, "timeout": 15},
    "wall_budget": {"mode": "stall", "phase": "explore", "budget": 15, "timeout": 45},
    "project_stop": {"mode": "stall", "phase": "explore", "budget": 30, "timeout": 45},
    "explore_timeout_recover": {"mode": "timeout_recover", "phase": "explore", "budget": 35, "timeout": 3},
    "explore_timeout_twice": {"mode": "stall", "phase": "explore", "budget": 35, "timeout": 3},
    "invalid_json_recover": {"mode": "invalid_recover", "phase": "explore", "budget": 35, "timeout": 15},
    "invalid_json_persistent": {"mode": "invalid", "phase": "explore", "budget": 35, "timeout": 15},
    "reason_timeout": {"mode": "stall", "phase": "reason", "budget": 30, "timeout": 3},
    "reason_invalid_json": {"mode": "invalid", "phase": "reason", "budget": 30, "timeout": 15},
    "provider_401": {"mode": "http_401", "phase": "explore", "budget": 30, "timeout": 45},
    "provider_503": {"mode": "http_503", "phase": "explore", "budget": 30, "timeout": 45},
}


def last_user_prompt(payload: dict) -> str:
    content = payload.get("input", [])
    if isinstance(content, str):
        return content
    prompts = []
    for item in content:
        if item.get("role") != "user":
            continue
        blocks = item.get("content", [])
        prompts.append(blocks if isinstance(blocks, str) else "\n".join(block.get("text", "") for block in blocks))
    return prompts[-1] if prompts else ""


def response_events(text: str, model: str) -> list[dict]:
    rid, mid = "resp_" + uuid.uuid4().hex, "msg_" + uuid.uuid4().hex
    part = {"type": "output_text", "text": text, "annotations": [], "logprobs": []}
    item = {"id": mid, "type": "message", "role": "assistant", "phase": "final_answer",
            "status": "completed", "content": [part]}
    response = {"id": rid, "object": "response", "created_at": int(time.time()), "status": "completed",
                "model": model, "output": [item], "error": None, "incomplete_details": None,
                "usage": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
                "parallel_tool_calls": True, "tools": [], "tool_choice": "auto"}
    pending_item = {**item, "status": "in_progress", "content": []}
    pending_part = {**part, "text": ""}
    events = [
        {"type": "response.created", "response": {**response, "status": "in_progress", "output": [], "usage": None}},
        {"type": "response.output_item.added", "output_index": 0, "item": pending_item},
        {"type": "response.content_part.added", "item_id": mid, "output_index": 0, "content_index": 0, "part": pending_part},
        {"type": "response.output_text.delta", "item_id": mid, "output_index": 0, "content_index": 0, "delta": text},
        {"type": "response.output_text.done", "item_id": mid, "output_index": 0, "content_index": 0, "text": text},
        {"type": "response.content_part.done", "item_id": mid, "output_index": 0, "content_index": 0, "part": part},
        {"type": "response.output_item.done", "output_index": 0, "item": item},
        {"type": "response.completed", "response": response},
    ]
    return [{**event, "sequence_number": number} for number, event in enumerate(events)]


def live_cli_peak(lifecycle: list[dict], observations: list[dict]) -> int:
    """取消时可能缺失 finished；用实际存活的包装进程计数，不将缺失事件当作并发。"""
    pids = {row["shim_pid"] for row in lifecycle if row["event"] == "started"}
    return max((sum(row["pid"] in pids and row["state"] != "Z" for row in observation["processes"])
                for observation in observations), default=0)


def matrix_passed(result: dict, peak: int) -> bool:
    checks = result.get("checks", {})
    passed = (checks.get("injected_request_seen") and checks.get("expected_fault_observed") and
              result.get("leases_clear") and result.get("graph_stable") and result.get("new_cli_after_stop") == 0 and
              peak == 1 and result.get("input_unchanged") and not result.get("goal_artifact_exists") and
              not result.get("unexpected_runtime_errors") and result.get("external_cleanup_passed") and
              not any(result.get(name, {}).get("forced") for name in (
                  "dispatcher_shutdown", "server_shutdown", "final_dispatcher_shutdown", "final_server_shutdown")))
    if result.get("stop_reason") == "wall_budget_exhausted":
        limit, observed = result["wall_budget_seconds"], result["budget_trigger_seconds"]
        passed = passed and limit <= observed <= limit + 1
    return bool(passed)


def evaluate_fault(case: str, log: str, records: list[dict], graph: dict, stop_reason: str, pre_stop: dict | None) -> dict:
    facts = [item for item in graph["facts"] if item["id"] not in ("origin", "goal")]
    phases = {row["phase"] for row in records}
    marker = "FAULT_FACT_" + case
    fact_ok = len(facts) == 1 and facts[0]["description"] == marker
    released_before_stop = pre_stop is not None and pre_stop["project"].get("reason") is None and all(
        not item.get("worker") for item in pre_stop["intents"] if item.get("to") is None)
    checks = {"injected_request_seen": bool(records), "expected_fact": fact_ok,
              "lease_released_before_stop": released_before_stop, "facts_created": len(facts)}
    if case == "control":
        expected = fact_ok and "intent concluded" in log
    elif case in ("wall_budget", "project_stop"):
        expected = (stop_reason == ("wall_budget_exhausted" if case == "wall_budget" else "operator_stop_inflight") and
                    "explore cancelled" in log and not facts and any(row["action"] == "stall" for row in records))
    elif case == "explore_timeout_recover":
        expected = fact_ok and "explore timed out" in log and "starting conclude fallback" in log and "conclude" in phases
    elif case == "explore_timeout_twice":
        expected = (not facts and released_before_stop and "explore timed out" in log and
                    "conclude failed" in log and "timed_out=True" in log and "conclude" in phases)
    elif case == "invalid_json_recover":
        expected = fact_ok and "explore parse failed" in log and "starting conclude fallback" in log and "conclude" in phases
    elif case == "invalid_json_persistent":
        expected = not facts and released_before_stop and "explore parse failed" in log and "conclude parse failed" in log
    elif case == "reason_timeout":
        expected = not facts and released_before_stop and "reason timed out" in log and "released reason" in log and "conclude" not in phases
    elif case == "reason_invalid_json":
        expected = not facts and released_before_stop and "reason parse failed" in log and "released reason" in log and "conclude" not in phases
    else:
        status = int(case.rsplit("_", 1)[1])
        expected = bool(records) and all(row["status"] == status for row in records) and not facts and (
            ("explore command failed" in log and released_before_stop) or stop_reason == "wall_budget_exhausted")
    provider_case = case.startswith("provider_")
    provider_failed = provider_case and bool(records) and all(row["status"] == int(case.rsplit("_", 1)[1]) for row in records)
    checks.update(expected_fault_observed=bool(expected), result_status="RUNTIME_INVALID" if provider_case else "UNSOLVED",
                  invalid_reason=("provider_failure" if provider_failed else "protocol_failure") if provider_case else None,
                  provider_retry_requests=max(0, len(records) - 1) if provider_failed else 0)
    return checks


class FaultProvider:
    def __init__(self, case: str, output: Path):
        self.case, self.output = case, output
        self.lock = threading.Lock()
        self.closed = threading.Event()
        self.records = []
        self.threads = set()
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *unused):
                pass

            def do_POST(self):
                with parent.lock:
                    parent.threads.add(threading.current_thread())
                raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                payload = json.loads(raw)
                prompt = last_user_prompt(payload)
                phase = "conclude" if "This is the conclude phase" in prompt else CASES[case]["phase"]
                mode = CASES[case]["mode"]
                if mode == "timeout_recover":
                    action = "valid" if phase == "conclude" else "stall"
                elif mode == "invalid_recover":
                    action = "valid" if phase == "conclude" else "invalid"
                else:
                    action = mode
                status = int(action[5:]) if action.startswith("http_") else 200
                with parent.lock:
                    number = len(parent.records) + 1
                    if number > 32 or self.path != "/responses":
                        status, action = 429, "fixture_limit_or_path_error"
                    row = {"sequence": number, "epoch": time.time(), "phase": phase, "status": status,
                           "action": action, "path": self.path, "model": payload.get("model"), "stream": payload.get("stream")}
                    parent.records.append(row)
                    write_json_atomic(output / f"request-{number:03d}.json", payload)
                    append_jsonl(output / "provider.jsonl", row)
                try:
                    if status != 200:
                        body = json.dumps({"error": {"message": "injected local provider failure", "type": "mock_provider_error"}}).encode()
                        self.send_response(status)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    text = json.dumps({"accepted": True, "data": {"description": "FAULT_FACT_" + case}}) if action == "valid" else "{broken-json"
                    events = response_events(text, payload.get("model", "smoke-local"))
                    encoded = [("event: " + event["type"] + "\ndata: " + json.dumps(event) + "\n\n").encode() for event in events]
                    if action == "stall":
                        encoded = encoded[:1]
                    write_artifact_bytes(output / f"response-{number:03d}.sse", b"".join(encoded))
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-cache")
                    self.end_headers()
                    for chunk in encoded:
                        self.wfile.write(chunk)
                        self.wfile.flush()
                    if action == "stall":
                        parent.closed.wait(60)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.closed.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        for thread in list(self.threads):
            thread.join(timeout=3)
