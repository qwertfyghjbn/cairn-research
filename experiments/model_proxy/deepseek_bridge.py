"""固定 DeepSeek 出口。容器无网络；研究侧经 Docker 私有文件邮箱转交请求。

不是通用 HTTP 代理。不读取 Worker 提供的 URL/headers，不重定向、不自动重试。
SSE 在此桥中有界缓冲，原始响应 bytes 保留；不承诺逐 token 延迟。
"""

import base64
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
import select
import socket
import threading
import time
import traceback
import uuid
import hashlib
from urllib.parse import urlsplit
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from experiments.model_proxy.offline_policy import validate_offline_payload
from experiments.protocol.io import write_json_atomic

ENDPOINT = "https://api.deepseek.com/chat/completions"
MODEL = "deepseek-flash"
PORT = 28643
MAILBOX = Path("/tmp/c34/deepseek-mailbox")
MAX_BODY = 1024 * 1024
MAX_RESPONSE = 8 * 1024**2
ID = re.compile(r"[0-9a-f]{32}\Z")

# 健康判定阈值：超过 forward 超时仍未结算且无任何进度 → stale pending；
# poll 心跳停跳超过该窗口 → poll 线程卡死/死亡。阈值显著大于正常单请求
# 时长与 drain 间隔，避免把 idle 或正常慢请求误判为不健康。
HEARTBEAT_STALE_SECONDS = 120.0


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


@dataclass
class BridgeTelemetry:
    """研究侧出口的进度遥测（全部 monotonic 秒；None 表示尚未发生）。"""

    last_poll_tick: float | None = None
    last_request_received: float | None = None
    last_request_forwarded: float | None = None
    last_request_settled: float | None = None
    last_successful_settlement: float | None = None

    def progress_stamp(self) -> float | None:
        stamps = (
            self.last_request_received,
            self.last_request_forwarded,
            self.last_request_settled,
            self.last_successful_settlement,
        )
        return max((s for s in stamps if s is not None), default=None)


def input_bound(raw, maximum=2048):
    # 官方上下文硬上限覆盖实际派生请求的 system/历史/tools/参数及工具结果。
    # 不利用字符比例、tokenizer 或人工 fixture。1M 取二进制上限以涵盖两种单位解释。
    freeze_request(raw, maximum)
    return 1048576


def lab_upstream():
    """未设置时保持官方 DeepSeek。设置后从宿主进程直连实验室网关。"""
    raw = os.environ.get("EXPERIMENT_LAB_UPSTREAM", "").strip()
    if not raw:
        return None
    target = urlsplit(raw)
    if target.scheme not in {"http", "https"} or not target.hostname or target.username or target.password:
        raise ValueError("实验室上游 URL 无效")
    port = target.port or (443 if target.scheme == "https" else 80)
    path = target.path or "/chat/completions"
    if not path.startswith("/"):
        path = "/" + path
    return target.scheme, target.hostname, port, path


def apply_lab_model(body: bytes) -> bytes:
    model = os.environ.get("EXPERIMENT_LAB_MODEL", "").strip()
    if not model:
        return body
    payload = json.loads(body)
    payload["model"] = model
    # 实验室 LiteLLM 把 thinking 当成非法参数。去掉后由网关自己的默认行为生成正文。
    payload.pop("thinking", None)
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()


def freeze_request(raw, maximum=2048):
    if not 0 < len(raw) <= MAX_BODY:
        raise ValueError("请求超出云推理邮箱大小上限")
    payload = json.loads(raw)
    validate_offline_payload(payload)
    if "max_completion_tokens" in payload:
        if "max_tokens" in payload:
            raise ValueError("重复输出上限")
        # 官方只约定 max_tokens；不能依赖未约定别名被 Provider 强制执行。
        payload["max_tokens"] = payload.pop("max_completion_tokens")
    limit = payload.get("max_tokens", payload.get("max_completion_tokens"))
    if (payload.get("model") != MODEL or type(limit) is not int or not 0 < limit <= maximum
            or payload.get("n", 1) != 1 or "seed" in payload):
        raise ValueError("DeepSeek 冻结模型/输出参数不匹配")
    # Provider thinking 配置由研究侧固定，Worker 无法选择 hosted 能力。
    payload["thinking"] = {"type": "disabled"}
    if payload.get("stream"):
        payload["stream_options"] = {"include_usage": True}
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()


class MailboxHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_POST(self):
        call = uuid.uuid4().hex
        request_path, response_path = MAILBOX / (call + ".request"), MAILBOX / (call + ".response")
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if self.path != "/v1/chat/completions" or not 0 < size <= MAX_BODY or self.headers.get("Transfer-Encoding"):
                raise ValueError()
            raw = self.rfile.read(size)
            if len(raw) != size:
                raise ValueError()
            freeze_request(raw)
            write_json_atomic(request_path, {"id": call, "body": base64.b64encode(raw).decode()})
            expires = time.monotonic() + 65
            while not response_path.exists():
                readable, _, _ = select.select([self.connection], [], [], 0)
                if readable and self.connection.recv(1, socket.MSG_PEEK) == b"":
                    return
                if time.monotonic() >= expires:
                    raise TimeoutError()
                time.sleep(0.05)
            row = json.loads(response_path.read_bytes())
            raw = base64.b64decode(row["body"], validate=True)
            if len(raw) > MAX_RESPONSE:
                raise ValueError()
            self.send_response(row["status"])
            self.send_header("Content-Type", row["content_type"])
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(raw)
        except (ValueError, OSError, KeyError):
            try:
                self.send_error(502, "fixed inference bridge unavailable")
            except OSError:
                pass
        finally:
            write_json_atomic(MAILBOX / (call + ".cancel"), {"id": call})
            response_path.unlink(missing_ok=True)


def serve():
    MAILBOX.mkdir(mode=0o700, exist_ok=False)
    server = ThreadingHTTPServer(("127.0.0.1", PORT), MailboxHandler)
    server.daemon_threads = True
    write_json_atomic(MAILBOX / "ready.json", {"ready": True})
    server.serve_forever(poll_interval=0.05)


# 邮箱文件是 base64 包裹的请求体，放大 4/3。这道上限必须随 MAX_BODY 同涨，否则
# 请求先通过 freeze_request，再在出口容器的 DRAIN 里被 mailbox size 拒掉。
MAX_MAILBOX_FILE = (MAX_BODY + 2) // 3 * 4 + 4096

# 仅枚举研究侧创建的私有邮箱，不接收外部路径或执行模型命令。
DRAIN = f"""import json,pathlib,re,os
p=pathlib.Path('/tmp/c34/deepseek-mailbox'); rows=[]
for f in sorted(p.glob('*')):
 if re.fullmatch(r'[0-9a-f]{{32}}\\.(request|cancel)',f.name):
  raw=f.read_bytes(); f.unlink()
  if len(raw)>{MAX_MAILBOX_FILE}: raise ValueError('mailbox size')
  row=json.loads(raw); row['kind']=f.suffix[1:]; rows.append(row)
print(json.dumps(rows))
"""


class DeepSeekBridge:
    def __init__(self, container, key, *, call_limit, maximum=2048, timeout=60, budget=None, metering=None,
                 fault_profile=None, lifecycle_fault=None):
        if not key or type(call_limit) is not int or call_limit < 1:
            raise ValueError("固定出口需要凭据及独立尝试上限")
        self.container, self.key = container, key
        self.call_limit, self.maximum, self.timeout = call_limit, maximum, timeout
        self.stop_event = threading.Event()
        self.lock = threading.Lock()
        self.controls = {}
        self.attempted = 0
        self.failed = False
        self.thread = threading.Thread(target=self.poll, daemon=True)
        self.records = []
        self.cancelled = set()
        self.telemetry = BridgeTelemetry()
        self.pending_started: dict[str, float] = {}
        self.thread_exceptions: list[dict] = []
        # 邮箱读取瞬态容忍：docker exec 偶发 rc=0 空输出（run-20261004-f8fce0131fd3）
        # 不应杀死出口线程；连续超过上限才判死。
        self.poll_failures = 0
        self.poll_transient_total = 0
        self.poll_transient_limit = 25
        self.stale_pending_seconds = timeout + 30.0
        if fault_profile not in (None, "before-send", "timeout", "client-disconnect", "worker-exit", "lease-lost", "cli-retry"):
            raise ValueError("未知私有故障合同")
        self.fault_profile, self.lifecycle_fault = fault_profile, lifecycle_fault
        from experiments.budget.ledger import RequestLedger
        from experiments.budget.pricing import price_for
        budget, metering = budget or {}, metering or {}
        self.ledger = RequestLedger(call_limit=call_limit, input_limit=budget.get("input_tokens"),
            output_limit=budget.get("output_tokens"), cost_limit=budget.get("cost_usd"),
            input_upper_bound=metering.get("input_token_upper_bound", 1048576), output_limit_enforced=True,
            price=price_for(metering["resolved_price_table"]) if metering.get("resolved_price_table") else None)

    def start(self):
        self.container.exec_run(["sh", "-c", "exec python3 -m experiments.model_proxy.deepseek_bridge >/tmp/c34/deepseek-bridge.log 2>&1"],
            detach=True, environment={"PYTHONPATH": "/tmp/c34/code", "PYTHONDONTWRITEBYTECODE": "1"})
        from experiments.runtime.file_run import read_file
        until = time.monotonic() + 10
        while time.monotonic() < until:
            try:
                read_file(self.container, str(MAILBOX / "ready.json"))
                self.thread.start()
                return
            except Exception as exc:
                if getattr(exc, "status_code", None) != 404:
                    raise
            time.sleep(0.05)
        raise RuntimeError("固定出口邮箱未就绪")

    @staticmethod
    def abort(control):
        control["cancel"].set()
        conn = control.get("connection")
        sock = control.get("socket") or (conn.sock if conn else None)
        if sock:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def record_thread_exception(self, scope: str, exc: BaseException) -> None:
        """持久化线程异常：时间/类型/消息/traceback/在途请求/最后进度。

        w2-s42 中桥线程异常只留下终态 failed=True，无法归因；
        该记录随 close() 进入 deepseek-egress.json artifact。
        """
        with self.lock:
            self.thread_exceptions.append(
                {
                    "timestamp": _utc_now(),
                    "scope": scope,
                    "exception_type": type(exc).__name__,
                    "message": str(exc),
                    "traceback": "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)),
                    "pending_request_ids": sorted(self.pending_started),
                    "last_successful_settlement_age_s": (
                        round(time.monotonic() - self.telemetry.last_successful_settlement, 3)
                        if self.telemetry.last_successful_settlement is not None
                        else None
                    ),
                }
            )

    def health(self) -> dict:
        """结构化健康判定。

        不健康的判据只有三类明确证据：线程已失败、poll 心跳停跳（线程卡死/
        死亡，idle 也不例外——心跳是桥存活的基本事实）、在途转发超过
        stale 阈值且期间无任何进度。纯 idle（无在途、心跳健康）永不判不健康。
        """
        now = time.monotonic()
        with self.lock:
            telemetry = BridgeTelemetry(**vars(self.telemetry))
            pending_ids = sorted(self.pending_started)
            oldest = min(self.pending_started.values()) if self.pending_started else None
            failed = self.failed
            exceptions = len(self.thread_exceptions)
        pending_count = len(pending_ids)
        heartbeat_age = None if telemetry.last_poll_tick is None else now - telemetry.last_poll_tick
        oldest_age = None if oldest is None else now - oldest
        progress_age = (
            None if telemetry.progress_stamp() is None else now - telemetry.progress_stamp()
        )
        unhealthy_reason = None
        if failed:
            unhealthy_reason = "thread_failed"
        elif heartbeat_age is not None and heartbeat_age > HEARTBEAT_STALE_SECONDS:
            unhealthy_reason = "heartbeat_stale"
        elif heartbeat_age is None and self.thread.ident is not None:
            # 已启动过 poll 线程但从无心跳：线程没有活着循环。
            unhealthy_reason = "heartbeat_missing"
        elif pending_count and oldest_age is not None and oldest_age > self.stale_pending_seconds:
            if progress_age is None or progress_age > self.stale_pending_seconds:
                unhealthy_reason = "stale_pending_without_progress"
        return {
            "unhealthy": unhealthy_reason is not None,
            "reason": unhealthy_reason,
            "pending_count": pending_count,
            "pending_request_ids": pending_ids,
            "oldest_pending_age_s": round(oldest_age, 3) if oldest_age is not None else None,
            "heartbeat_age_s": round(heartbeat_age, 3) if heartbeat_age is not None else None,
            "last_progress_age_s": round(progress_age, 3) if progress_age is not None else None,
            "telemetry": {
                "last_poll_tick_age_s": round(heartbeat_age, 3) if heartbeat_age is not None else None,
                "last_request_received_age_s": (
                    round(now - telemetry.last_request_received, 3)
                    if telemetry.last_request_received is not None else None
                ),
                "last_request_forwarded_age_s": (
                    round(now - telemetry.last_request_forwarded, 3)
                    if telemetry.last_request_forwarded is not None else None
                ),
                "last_request_settled_age_s": (
                    round(now - telemetry.last_request_settled, 3)
                    if telemetry.last_request_settled is not None else None
                ),
                "last_successful_settlement_age_s": (
                    round(now - telemetry.last_successful_settlement, 3)
                    if telemetry.last_successful_settlement is not None else None
                ),
            },
            "thread_exceptions_recorded": exceptions,
            "poll_failures": self.poll_failures,
            "poll_transient_total": self.poll_transient_total,
            "stale_pending_seconds": self.stale_pending_seconds,
        }

    def poll(self):
        try:
            while not self.stop_event.is_set():
                with self.lock:
                    self.telemetry.last_poll_tick = time.monotonic()
                result = self.container.exec_run(["python3", "-c", DRAIN])
                raw = result.output or b""
                rows, read_failed = [], bool(result.exit_code)
                if not read_failed:
                    if raw.strip():
                        try:
                            rows = json.loads(raw)
                        except ValueError:
                            read_failed = True
                    else:
                        # DRAIN 至少输出 "[]"；rc=0 的空输出即 exec 通道瞬态丢失。
                        read_failed = True
                if read_failed:
                    # 单次读取失败/空输出按瞬态跳过；连续超限才视为致命，
                    # 由既有 thread_failed 健康语义接管。
                    with self.lock:
                        self.poll_failures += 1
                        self.poll_transient_total += 1
                        over_limit = self.poll_failures > self.poll_transient_limit
                    if over_limit:
                        raise RuntimeError("邮箱读取连续失败或输出不可解析")
                else:
                    with self.lock:
                        self.poll_failures = 0
                for row in rows:
                    call = row["id"]
                    if not ID.fullmatch(call):
                        raise ValueError("邮箱身份无效")
                    with self.lock:
                        if self.stop_event.is_set():
                            break
                        if row["kind"] == "cancel":
                            self.cancelled.add(call)
                            if call in self.controls:
                                self.abort(self.controls[call])
                            continue
                        if call in self.cancelled:
                            continue
                        if call in self.controls:
                            raise ValueError("邮箱身份重复")
                        self.telemetry.last_request_received = time.monotonic()
                        control = {"cancel": threading.Event(), "connection": None}
                        self.controls[call] = control
                        self.pending_started[call] = time.monotonic()
                        thread = threading.Thread(target=self.forward, args=(call, row, control), daemon=True)
                        control["thread"] = thread
                        thread.start()
                self.stop_event.wait(0.1)
        except Exception as exc:
            self.record_thread_exception("poll", exc)
            self.failed = True
            self.stop_event.set()
            with self.lock:
                for control in self.controls.values():
                    self.abort(control)

    def forward(self, call, row, control):
        from experiments.runtime.file_run import put_file
        status, content_type, raw = 502, "application/json", b'{"error":{"message":"fixed inference bridge failed"}}'
        conn = None
        done = threading.Event()
        with self.lock:
            self.telemetry.last_request_forwarded = time.monotonic()
        def deadline():
            expires = time.monotonic() + self.timeout
            while not done.wait(0.05):
                if self.stop_event.is_set() or time.monotonic() >= expires:
                    self.abort(control)
                    return
        guard = threading.Thread(target=deadline, daemon=True)
        guard.start()
        record = {"id": call, "endpoint": ENDPOINT, "automatic_retries": 0,
                  "thinking": "disabled", "streaming": "bounded buffered SSE", "usage": None,
                  "request_sent": False, "provider_received": None, "provider_continued_generation": None,
                  "connection_closed": False, "started_ns": time.monotonic_ns(),
                  "transmission_started": False, "fault_profile": self.fault_profile}
        admitted = None
        captured = bytearray()
        try:
            body = apply_lab_model(freeze_request(base64.b64decode(row["body"], validate=True), self.maximum))
            record["upstream_request_sha256"] = hashlib.sha256(body).hexdigest()
            if self.fault_profile == "before-send":
                record["rejected_before_send"] = True
                raise ValueError("私有准入拒绝故障")
            with self.lock:
                if self.attempted >= self.call_limit or self.stop_event.is_set() or control["cancel"].is_set():
                    raise ValueError("固定出口尝试限额")
                payload = json.loads(body)
                admitted = self.ledger.admit("mailbox", output_upper_bound=payload.get("max_tokens", payload.get("max_completion_tokens")), request_id=call)
                record["budget_call_id"] = admitted
                self.attempted += 1
            lab = lab_upstream()
            if lab is None:
                scheme, host, port, path = "https", "api.deepseek.com", 443, "/chat/completions"
                conn = http.client.HTTPSConnection(host, port, timeout=self.timeout)
            else:
                scheme, host, port, path = lab
                record["endpoint"] = f"{scheme}://{host}:{port}{path}"
                connection_cls = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
                conn = connection_cls(host, port, timeout=self.timeout)
            control["connection"] = conn
            # http.client 不读取代理环境变量，也不跟随 redirect；TLS 使用系统校验。
            conn.connect()
            control["socket"] = conn.sock
            if control["cancel"].is_set() or self.stop_event.is_set():
                raise ConnectionAbortedError()
            record["transmission_started"] = True
            conn.request("POST", path, body, {"Content-Type": "application/json",
                "Authorization": "Bearer " + self.key, "Connection": "close"})
            record["request_sent"] = True
            record["sent_ns"] = time.monotonic_ns()
            response = conn.getresponse()
            record["provider_received"] = True
            record["response_headers_ns"] = time.monotonic_ns()
            status, content_type = response.status, response.getheader("Content-Type", "application/octet-stream")
            record["provider_http_status"] = status
            if self.fault_profile:
                record["fault_injected_ns"] = time.monotonic_ns()
                if self.lifecycle_fault:
                    record["lifecycle_evidence"] = self.lifecycle_fault(self.fault_profile)
                if self.fault_profile in ("timeout", "cli-retry"):
                    # 仅研究侧在真实响应 headers 后停止读取；不对 Provider 制造错误。
                    if self.fault_profile == "timeout":
                        control["cancel"].wait(0.15)
                    self.abort(control)
                    record["cancel_reason"] = "local_response_deadline" if self.fault_profile == "timeout" else "local_retryable_transport_fault"
                    raise TimeoutError() if self.fault_profile == "timeout" else ConnectionAbortedError()
                # 让 relay/Worker 退出或租约门禁触发真实在途取消；保持响应未结算。
                if not control["cancel"].wait(8):
                    record["cancel_reason"] = "fault_lifecycle_did_not_cancel"
                    self.abort(control)
                raise ConnectionAbortedError()
            while not control["cancel"].is_set() and not self.stop_event.is_set():
                chunk = response.read1(8192)
                if not chunk:
                    break
                captured.extend(chunk)
                if len(captured) > MAX_RESPONSE:
                    raise ValueError("响应超出上限")
            if control["cancel"].is_set() or self.stop_event.is_set():
                raise ConnectionAbortedError()
            raw = bytes(captured)
            from experiments.model_proxy.server import provider_usage
            record["usage"] = provider_usage(raw, content_type, complete=200 <= status < 300)
        except Exception as exc:
            record["error_type"] = type(exc).__name__
            status = 502
        finally:
            done.set()
            guard.join(timeout=1)
            if conn:
                conn.close()
                record["connection_closed"] = True
            if control["cancel"].is_set() or self.stop_event.is_set():
                record["usage"] = None
            if admitted:
                self.ledger.finish(admitted, status="completed" if record["usage"] else "cancelled" if control["cancel"].is_set() else "failed", usage=record["usage"])
            record.update(http_status=status, cancelled=control["cancel"].is_set(), finished_ns=time.monotonic_ns())
            record["captured_response_b64"] = base64.b64encode(bytes(captured).replace(self.key.encode(), b"[REDACTED]")).decode()
            with self.lock:
                self.records.append(record)
                self.pending_started.pop(call, None)
                self.telemetry.last_request_settled = time.monotonic()
                if record["usage"] is not None:
                    self.telemetry.last_successful_settlement = time.monotonic()
            if not self.stop_event.is_set() and (not control["cancel"].is_set() or self.fault_profile in ("timeout", "cli-retry")):
                try:
                    raw = raw.replace(self.key.encode(), b"[REDACTED]")
                    put_file(self.container, str(MAILBOX / (call + ".response")), json.dumps({"status": status,
                        "content_type": content_type, "body": base64.b64encode(raw).decode()}).encode())
                except Exception as exc:
                    self.record_thread_exception("forward.put_file", exc)
                    self.failed = True

    def close(self):
        self.stop_event.set()
        self.ledger.close()
        with self.lock:
            controls = list(self.controls.values())
        for control in controls:
            self.abort(control)
        if self.thread.ident:
            self.thread.join(timeout=6)
        if self.thread.is_alive():
            self.failed = True
        for control in controls:
            control["thread"].join(timeout=2)
        return {"endpoint": ENDPOINT, "network_mode": "none", "attempted": self.attempted,
                "failed": self.failed, "pending": sum(c["thread"].is_alive() for c in controls),
                "records": self.records, "ledger": self.ledger.snapshot(),
                "health": self.health(),
                "thread_exceptions": self.thread_exceptions,
                "credential_location": "research-side process memory only"}


if __name__ == "__main__":
    serve()
