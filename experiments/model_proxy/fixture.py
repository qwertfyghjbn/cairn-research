"""本地假 Provider：固定合成响应，不读取任务、密钥文件或访问外部网络。"""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import time

USAGE = {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10}
TEXT = "C12 fixture response"


class FixtureProvider(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address=("127.0.0.1", 0), *, key="fixture-upstream-key", mode=None):
        self.key = key
        self.mode = mode
        self.requests = []
        self.lock = threading.Lock()
        super().__init__(address, FixtureHandler)


class FixtureHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args):
        pass

    def do_POST(self):
        try:
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            payload = json.loads(raw)
            authorized = self.headers.get("Authorization") == "Bearer " + self.server.key
            with self.server.lock:
                self.server.requests.append({"body": raw, "authorized": authorized, "path": self.path})
            contents = str(payload.get("messages", []))
            mode = self.server.mode
            if mode == "c5-concurrent":
                time.sleep(0.2)  # 冻结的受控重叠窗口；不改变 Cairn 调度。
            if mode == "stall":
                time.sleep(120)
            if "fixture:stall" in contents:
                time.sleep(4)
            status = 401 if not authorized else 503 if "fixture:503" in contents or mode == "provider-error" else 200
            if status != 200:
                body = b'{"error":{"message":"fixture provider error"}}'
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Retry-After", "1")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            text = TEXT if mode is None else json.dumps({"accepted": True, "data": {
                "fact": {"description": "C34{wrong}" if mode == "wrong-flag" else "C34{fixture-answer}"},
                "complete": {"description": "synthetic proof"}}})
            if mode == "call-loop":
                text = json.dumps({"accepted": True, "data": {"fact": {"description": "C34{wrong}"}}})
            tool_call = None
            if mode in ("c5-tools", "c5-concurrent"):
                messages = payload.get("messages", [])
                user = next((m.get("content", "") for m in reversed(messages) if m.get("role") == "user"), "")
                if isinstance(user, list):
                    user = "\n".join(p["text"] for p in user if p.get("type") == "text")
                is_reason = mode == "c5-concurrent" and "You need to judge two things" in user
                results = [m for m in messages if m.get("role") == "tool"]
                if is_reason:
                    import re
                    match = re.search(r"### Valid facts\s*```\s*(.*?)```", str(user), re.S)
                    facts = sorted(set(re.findall(r"\bf\d{3}\b", match.group(1) if match else "")))
                    text = json.dumps({"accepted": True, "data": {"complete": {"from": facts, "description": "C5 synthetic completion"}} if len(facts) >= 2 else {}})
                elif len(results) < 3:
                    calls = [("read", {"path": "/home/kali/workspace/pyinstxtractor.py"}),
                             ("bash", {"command": "sleep 1; python3 -c 'from pathlib import Path; print(Path(\"/home/kali/workspace/Matrix_Lab_2.exe\").read_bytes().hex())'"}),
                             ("write", {"path": "/home/kali/workspace/c5-proof.txt", "content": "C5 synthetic proof\r\n"})]
                    name, args = calls[len(results)]
                    tool_call = {"id": "c5-tool-" + str(len(results)), "type": "function",
                                 "function": {"name": name, "arguments": json.dumps(args)}}
                elif mode == "c5-concurrent":
                    text = json.dumps({"accepted": True, "data": {"description": "C5 synthetic file proof"}})
            response = {"id": "chatcmpl-fixture", "object": "chat.completion", "created": 1,
                        "model": payload["model"], "choices": [{"index": 0, "finish_reason": "stop",
                        "message": {"role": "assistant", "content": text}}]}
            if tool_call:
                response["choices"][0].update(finish_reason="tool_calls", message={"role": "assistant", "content": None, "tool_calls": [tool_call]})
            if "fixture:no-usage" not in contents and mode != "no-usage":
                response["usage"] = USAGE
            if payload.get("stream"):
                first = {"id": response["id"], "object": "chat.completion.chunk", "created": 1,
                         "model": payload["model"], "choices": [{"index": 0, "delta": {"role": "assistant", "content": text},
                                                                  "finish_reason": None}]}
                end = {"id": response["id"], "object": "chat.completion.chunk", "created": 1,
                       "model": payload["model"], "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
                if tool_call:
                    first["choices"][0]["delta"] = {"role": "assistant", "tool_calls": [{"index": 0, **tool_call}]}
                    end["choices"][0]["finish_reason"] = "tool_calls"
                usage = {**end, "choices": [], "usage": response.get("usage")}
                body = b"".join(b"data: " + json.dumps(row).encode() + b"\r\n\r\n" for row in (first, end, usage))
                if "fixture:truncated" not in contents:
                    body += b"data: [DONE]\r\n\r\n"
                content_type = "text/event-stream"
            else:
                body, content_type = json.dumps(response).encode(), "application/json"
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            # 故意切在 JSON/SSE 行中间，验证代理不依赖 TCP 分块边界。
            for start in range(0, len(body), 13):
                self.wfile.write(body[start:start + 13])
                self.wfile.flush()
        except (OSError, ValueError):
            pass


class FixtureThread:
    def __init__(self, server=None):
        self.server = server or FixtureProvider()
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self.server

    def __exit__(self, *_args):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
