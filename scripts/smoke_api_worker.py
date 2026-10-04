"""第二阶段接入冒烟：凭据仅在内存中，报告不含认证头。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from experiments.protocol.io import write_json_atomic


def load_env(path: Path) -> dict[str, str]:
    result = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:]
        key, separator, value = line.partition("=")
        if separator:
            result[key.strip()] = value.strip().strip("\"'")
    for key in ("LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL"):
        if not result.get(key):
            raise ValueError(f"missing {key}")
    endpoint = urlsplit(result["LLM_BASE_URL"])
    if (endpoint.scheme != "https" or endpoint.hostname != "api.deepseek.com" or
            endpoint.port not in (None, 443) or endpoint.username or endpoint.password or
            endpoint.query or endpoint.fragment):
        raise ValueError("this smoke script is authorized only for https://api.deepseek.com")
    return result


def api_probe(cfg: dict[str, str], output: Path) -> dict:
    key = cfg["LLM_API_KEY"]
    base = cfg["LLM_BASE_URL"].rstrip("/")
    model = cfg["LLM_MODEL"]
    mode = cfg.get("LLM_THINKING_MODE", "disabled")
    if mode not in ("disabled", "enabled"):
        raise ValueError("unsupported thinking mode")
    records = []

    def request(name: str, endpoint: str, body: dict) -> dict:
        start = time.monotonic()
        req = urllib.request.Request(
            base + endpoint,
            data=json.dumps(body).encode("utf-8"),
            headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
            method="POST",
        )
        record = {"test": name, "endpoint": endpoint, "request": body}
        try:
            with urllib.request.urlopen(req, timeout=45) as response:
                record["http_status"] = response.status
                data = json.loads(response.read())
        except urllib.error.HTTPError as exc:
            record["http_status"] = exc.code
            record["error"] = exc.read(4096).decode("utf-8", errors="replace").replace(key, "[REDACTED]")
            data = {}
        except (urllib.error.URLError, TimeoutError) as exc:
            record["error"] = str(exc).replace(key, "[REDACTED]")
            data = {}
        record["duration_ms"] = round((time.monotonic() - start) * 1000)
        data = json.loads(json.dumps(data).replace(key, "[REDACTED]"))
        record["response"] = data
        records.append(record)
        write_json_atomic(output / "api-evidence.json", records)
        print(json.dumps({k: record[k] for k in ("test", "http_status", "duration_ms", "error") if k in record}), flush=True)
        return data

    chat = request("chat_ping", "/chat/completions", {
        "model": model, "messages": [{"role": "user", "content": "Reply exactly SMOKE_OK."}],
        "max_tokens": 64, "stream": False, "thinking": {"type": mode},
    })
    chat_message = (chat.get("choices") or [{}])[0].get("message", {})
    chat_ok = (chat_message.get("content") or "").strip() == "SMOKE_OK"
    chat_thinking_ok = mode != "disabled" or not chat_message.get("reasoning_content")
    reason = {"effort": "none" if mode == "disabled" else "high"}
    responses = request("responses_ping", "/responses", {
        "model": model, "input": "Reply exactly SMOKE_OK.", "max_output_tokens": 64,
        "stream": False, "reasoning": reason,
    })

    def response_text(data: dict) -> str:
        return "".join(part.get("text", "") for item in data.get("output", [])
                       if item.get("type") == "message" for part in item.get("content", [])
                       if part.get("type") == "output_text").strip()

    responses_ok = response_text(responses) == "SMOKE_OK"
    tools = [{"type": "function", "name": "read_smoke_value", "description": "Read the synthetic smoke fixture.",
              "parameters": {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
              "strict": True}]
    tool_ok = False
    if responses_ok:
        prompt = "Call read_smoke_value once, then reply with exactly the value returned by that tool."
        first = request("responses_tool_call", "/responses", {
            "model": model, "input": prompt, "tools": tools,
            "tool_choice": {"type": "function", "name": "read_smoke_value"},
            "max_output_tokens": 128, "stream": False, "reasoning": reason,
        })
        calls = [item for item in first.get("output", []) if item.get("type") == "function_call"]
        if len(calls) == 1 and calls[0].get("name") == "read_smoke_value":
            call = calls[0]
            tool_args_ok = json.loads(call.get("arguments", "null")) == {}
            second = request("responses_tool_roundtrip", "/responses", {
                "model": model, "input": [{"role": "user", "content": prompt}, *first["output"],
                    {"type": "function_call_output", "call_id": call["call_id"], "output": "SMOKE_TOOL_7F4C"}],
                "tools": tools, "tool_choice": "none", "max_output_tokens": 64,
                "stream": False, "reasoning": reason,
            })
            tool_ok = tool_args_ok and response_text(second) == "SMOKE_TOOL_7F4C"
    disabled_ok = mode != "disabled" or (bool(responses.get("usage")) and
        all((r["response"].get("usage", {}).get("output_tokens_details", {}).get("reasoning_tokens", 0) == 0)
            for r in records if r["endpoint"] == "/responses"))
    summary = {
        "stage": "api_connectivity_smoke", "model": model, "thinking_mode": mode,
        "chat_ping_passed": chat_ok, "chat_thinking_passed": chat_thinking_ok,
        "responses_ping_passed": responses_ok, "responses_tools_passed": tool_ok,
        "responses_thinking_passed": disabled_ok, "requests": len(records),
        "returned_models": [r["response"].get("model") for r in records],
        "usage": [r["response"].get("usage") for r in records],
        "passed": chat_ok and chat_thinking_ok and responses_ok and tool_ok and disabled_ok,
    }
    write_json_atomic(output / "api-summary.json", summary)
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    cfg = load_env(args.env_file)
    summary = api_probe(cfg, args.output)
    print(json.dumps({k: v for k, v in summary.items() if k != "usage"}, ensure_ascii=False), flush=True)
    return 0 if summary["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
