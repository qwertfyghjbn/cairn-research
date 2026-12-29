"""只转发固定上游的模型请求；保留模型上下文、SSE 字节及 HTTP 错误。"""

from __future__ import annotations

import hmac
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import math
import select
import socket
import socketserver
import threading
import time
from urllib.parse import urlsplit

from experiments.budget.ledger import AdmissionDenied, is_permanent_denial


def provider_usage(raw, content_type, *, complete):
    if not complete:
        return None
    try:
        if "text/event-stream" in content_type:
            usage = None
            done = False
            # SSE 可跨读取块，先按完整响应拆分；支持 LF 和 CRLF。
            for block in raw.decode("utf-8").replace("\r\n", "\n").split("\n\n"):
                value = "\n".join(line[5:].lstrip(" ") for line in block.splitlines() if line.startswith("data:"))
                if value == "[DONE]":
                    done = True
                elif value:
                    row = json.loads(value)
                    if row.get("usage") is not None:
                        usage = row["usage"]
            if not done:
                return None
        else:
            usage = json.loads(raw).get("usage")
        if not isinstance(usage, dict):
            return None
        a, b, total = usage.get("prompt_tokens"), usage.get("completion_tokens"), usage.get("total_tokens")
        if any(type(value) is not int or value < 0 for value in (a, b, total)) or total != a + b:
            return None
        return {"input_tokens": a, "output_tokens": b, "total_tokens": total,
                "source": "provider", "details": usage}
    except (ValueError, TypeError, AttributeError, UnicodeError):
        return None


def request_bucket(payload) -> str:
    """按 prompt 识别 Explore 还是 Conclude/结算调用。"""
    messages = payload.get("messages") if isinstance(payload, dict) else None
    texts: list[str] = []
    for row in messages or []:
        if not isinstance(row, dict):
            continue
        content = row.get("content")
        if isinstance(content, str):
            texts.append(content)
        elif isinstance(content, list):
            texts.extend(
                part.get("text", "") for part in content
                if isinstance(part, dict) and isinstance(part.get("text"), str)
            )
    text = "\n".join(texts)
    if "This is the conclude phase." in text or "Conclude retry" in text:
        return "settlement"
    return "explore"


class ModelProxy(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, address, *, upstream_url, upstream_key, model_id, worker_tokens,
                 ledger, audit, max_output_tokens, parameters=None, timeout_seconds=30,
                 allow_loopback_http=False, offline_policy=False, input_counter=None, require_usage=False,
                 cancel_on_exhaustion=False):
        target = urlsplit(upstream_url)
        if target.username or target.password or target.query or target.fragment or not target.hostname:
            raise ValueError("上游 URL 不得包含凭据、query 或 fragment")
        try:
            loopback = ipaddress.ip_address(target.hostname).is_loopback
        except ValueError:
            loopback = target.hostname == "localhost"
        if target.scheme != "https" and not (target.scheme == "http" and allow_loopback_http and loopback):
            raise ValueError("上游必须使用 HTTPS；本地假 Provider 可显式使用 loopback HTTP")
        if not target.path.endswith("/chat/completions"):
            raise ValueError("第一版仅支持 chat/completions")
        if type(max_output_tokens) is not int or max_output_tokens < 1:
            raise ValueError("max_output_tokens 必须是正整数")
        if type(timeout_seconds) not in (int, float) or not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise ValueError("请求超时必须是有限正数")
        if not isinstance(upstream_key, str) or not upstream_key or any(ord(char) < 32 or ord(char) > 126 for char in upstream_key):
            raise ValueError("上游凭据必须是非空、无控制字符的 ASCII header 值")
        if not worker_tokens or len(set(worker_tokens.values())) != len(worker_tokens):
            raise ValueError("每个 Worker 必须有独立且非空的访问凭据")
        if any(not isinstance(token, str) or not token for token in worker_tokens.values()):
            raise ValueError("Worker 访问凭据不能为空")
        self.target, self.upstream_key = target, upstream_key
        self.model_id, self.worker_tokens = model_id, dict(worker_tokens)
        self.ledger, self.audit = ledger, audit
        # 即使独立调用者漏配，代理也强制将认证值加入审计脱敏表。
        self.audit.secrets += tuple(encoding for value in (upstream_key, *worker_tokens.values()) for encoding in
                                    (value.encode(), json.dumps(value, ensure_ascii=False)[1:-1].encode()))
        self.max_output_tokens, self.parameters = max_output_tokens, parameters or {}
        self.timeout_seconds = timeout_seconds
        self.offline_policy = offline_policy
        self.input_counter, self.require_usage = input_counter, require_usage
        self.cancel_on_exhaustion = cancel_on_exhaustion
        self.active_lock = threading.Lock()
        self.active = {}
        super().__init__(address, ProxyHandler)

    def cancel_all(self, reason="run_stopped"):
        self.ledger.close(reason)
        with self.active_lock:
            for control in self.active.values():
                control["reason"] = control["reason"] or reason
                control["cancel"].set()
                abort_socket(control.get("socket"))

    def worker(self, authorization):
        value = authorization.removeprefix("Bearer ") if authorization.startswith("Bearer ") else ""
        for worker, token in self.worker_tokens.items():
            if hmac.compare_digest(value.encode(), token.encode()):
                return worker
        return None


def abort_socket(sock):
    if sock is not None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


class ProxyHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args):
        pass

    def reply(self, status, message, *, error_type="experiment_proxy", permanent=None):
        body = {"type": error_type, "message": message}
        if permanent is not None:
            # 永久预算/合同拒绝：重试不可能重新准入，下游不应按可重试错误处理。
            body["permanent"] = permanent
        raw = json.dumps({"error": body}).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        self.wfile.write(raw)

    def do_POST(self):
        proxy = self.server
        self.connection.settimeout(proxy.timeout_seconds)
        if self.headers.get("Transfer-Encoding"):
            return self.reply(400, "request requires Content-Length")
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 8 * 1024 * 1024:
                raise ValueError()
            raw = self.rfile.read(size)
            if len(raw) != size:
                raise ValueError()
            # 消费有界请求体后再拒绝认证/路径，避免未读数据导致 TCP RST 吞掉错误响应。
            worker = proxy.worker(self.headers.get("Authorization", ""))
            if not worker:
                return self.reply(401, "invalid run credential")
            if self.path != "/v1/chat/completions":
                return self.reply(404, "unsupported endpoint")
            payload = json.loads(raw)
            if not isinstance(payload, dict) or payload.get("model") != proxy.model_id:
                raise ValueError()
            if payload.get("stream", False) not in (True, False) or type(payload.get("stream", False)) is not bool:
                raise ValueError()
            maximum = payload.get("max_tokens", payload.get("max_completion_tokens"))
            if type(maximum) is not int or not 0 < maximum <= proxy.max_output_tokens:
                raise ValueError()
            if "max_tokens" in payload and "max_completion_tokens" in payload:
                raise ValueError()
            if type(payload.get("n", 1)) is not int or payload.get("n", 1) != 1 or not isinstance(payload.get("messages"), list):
                raise ValueError()
            if proxy.offline_policy:
                from experiments.model_proxy.offline_policy import validate_offline_payload
                validate_offline_payload(payload)
            for key, value in proxy.parameters.items():
                if payload.get(key) != value:
                    raise ValueError()
        except (ValueError, TypeError, UnicodeError, OSError):
            return self.reply(400, "invalid request or frozen model configuration mismatch")
        if proxy.audit.failed:
            return self.reply(503, "audit unavailable")
        try:
            measured_input = proxy.input_counter(raw, maximum) if proxy.input_counter else None
            call_id = proxy.ledger.admit(
                worker,
                output_upper_bound=maximum,
                input_upper_bound=measured_input,
                bucket=request_bucket(payload),
            )
        except AdmissionDenied as exc:
            permanent = is_permanent_denial(str(exc))
            if proxy.cancel_on_exhaustion and permanent:
                proxy.cancel_all(str(exc))
            proxy.audit.emit(
                "request_denied",
                worker_id=worker,
                reason=str(exc),
                permanent=permanent,
                limit=exc.limit,
                observed=exc.observed,
            )
            return self.reply(
                429,
                str(exc),
                error_type="budget_exhausted" if permanent else "experiment_proxy",
                permanent=permanent,
            )
        except (ValueError, OSError, http.client.HTTPException):
            proxy.ledger.close("provider_failure")
            return self.reply(502, "local token contract unavailable")
        self.forward(call_id, worker, raw)

    def forward(self, call_id, worker, raw):
        proxy = self.server
        target = proxy.target
        cls = http.client.HTTPSConnection if target.scheme == "https" else http.client.HTTPConnection
        upstream = cls(target.hostname, target.port, timeout=proxy.timeout_seconds)
        control = {"cancel": threading.Event(), "done": threading.Event(), "reason": None, "socket": None}
        with proxy.active_lock:
            proxy.active[call_id] = control
        watchdog = threading.Thread(target=self.watch, args=(control,), daemon=True)
        watchdog.start()
        captured = bytearray()
        headers_sent = False
        status, outcome, content_type, complete = None, "failed", "", False
        usage = None
        try:
            request_ref = proxy.audit.artifact(call_id + "-request.json", raw)
            proxy.audit.emit("llm_call_started", call_id=call_id, worker_id=worker,
                             phase="unattributed", model_id=proxy.model_id, request=request_ref)
            if control["cancel"].is_set():
                raise ConnectionAbortedError()
            upstream.connect()
            control["socket"] = upstream.sock
            if control["cancel"].is_set():
                raise ConnectionAbortedError()
            upstream.request("POST", target.path, body=raw,
                             headers={"Content-Type": "application/json", "Authorization": "Bearer " + proxy.upstream_key,
                                      "Accept": "application/json, text/event-stream", "Connection": "close"})
            response = upstream.getresponse()
            status = response.status
            content_type = response.getheader("Content-Type", "application/octet-stream")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            # 不转发认证/Cookie/redirect；仅保留 CLI 所需的非秘密响应头。
            for name in ("Retry-After", "X-Request-Id"):
                value = response.getheader(name)
                if value:
                    self.send_header(name, value)
            self.send_header("Connection", "close")
            self.end_headers()
            headers_sent = True
            self.close_connection = True
            while True:
                chunk = response.read1(8192)
                if not chunk:
                    complete = not control["cancel"].is_set()
                    break
                captured.extend(chunk)
                if len(captured) > 64 * 1024 * 1024:
                    control["reason"] = "response_size_limit"
                    raise ValueError()
                self.wfile.write(chunk)
                self.wfile.flush()
            if 200 <= status < 300 and complete:
                outcome = "completed"
                usage = provider_usage(bytes(captured), content_type, complete=True)
                if proxy.require_usage and usage is None:
                    outcome = "failed"
                    proxy.ledger.close("provider_failure")
                if "text/event-stream" in content_type and b"[DONE]" not in captured:
                    outcome = "failed"
            elif status is not None:
                outcome = "provider_error"
        except (OSError, http.client.HTTPException, ValueError):
            if control["cancel"].is_set():
                outcome = "cancelled"
            if not headers_sent:
                try:
                    self.reply(502, "upstream unavailable or cancelled")
                except OSError:
                    pass
        finally:
            control["done"].set()
            abort_socket(control.get("socket"))
            upstream.close()
            watchdog.join(timeout=1)
            # 失败/取消即使已经产生 token，仍保持未知，不能假定未收费。
            if outcome != "completed":
                usage = None
            proxy.ledger.finish(call_id, status=outcome, usage=usage)
            settled = next(row for row in proxy.ledger.snapshot()["calls"] if row["call_id"] == call_id)
            cost = settled["cost_usd"]
            try:
                ref = proxy.audit.artifact(call_id + "-response.bin", bytes(captured))
                proxy.audit.emit("llm_call_completed", call_id=call_id, worker_id=worker,
                                 phase="unattributed", model_id=proxy.model_id, status=outcome,
                                 http_status=status, usage=usage, cost_usd=cost,
                                 reservation=settled["reservation"],
                                 cost_basis=settled.get("cost_basis"),
                                 cancel_reason=control["reason"], response=ref)
            except Exception:
                proxy.ledger.close("protocol_failure")
            finally:
                with proxy.active_lock:
                    proxy.active.pop(call_id, None)

    def watch(self, control):
        proxy = self.server
        expires = time.monotonic_ns() + int(proxy.timeout_seconds * 1e9)
        if proxy.ledger.deadline_ns is not None:
            expires = min(expires, proxy.ledger.deadline_ns)
        while not control["done"].wait(0.05):
            try:
                readable, _, _ = select.select([self.connection], [], [], 0)
                disconnected = bool(readable) and self.connection.recv(1, socket.MSG_PEEK) == b""
            except OSError:
                disconnected = True
            if disconnected or time.monotonic_ns() >= expires:
                control["reason"] = "client_disconnected" if disconnected else "request_deadline"
                control["cancel"].set()
                abort_socket(control.get("socket"))
                return


class UnixModelProxy(ModelProxy):
    address_family = getattr(socket, "AF_UNIX", None)

    def __init__(self, *args, **kwargs):
        if self.address_family is None:
            raise RuntimeError("Unix 模型 socket 需要 Linux/WSL")
        super().__init__(*args, **kwargs)

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = "local-model-proxy", 0


class ProxyThread:
    def __init__(self, server):
        self.server = server
        self.thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self.server

    def __exit__(self, *_args):
        self.server.cancel_all()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        # 已发出的请求终态和归档必须完成后才能发布审计。
        until = time.monotonic() + 3
        while time.monotonic() < until:
            with self.server.active_lock:
                if not self.server.active:
                    self.server.audit.close()
                    return
            time.sleep(0.02)
        self.server.audit.close()
        raise RuntimeError("代理仍有未回收请求")
