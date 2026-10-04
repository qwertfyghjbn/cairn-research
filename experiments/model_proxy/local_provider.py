"""本地真实 Transformers 服务；仅 loopback、冻结 bundle、无托管工具或网络客户端。"""

import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import select
import socket
import threading

from experiments.model_proxy.local_contract import bundle_identity, validate_contract, software_identity
from experiments.model_proxy.offline_policy import TOOLS, validate_offline_payload


class LocalTransformerProvider(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, bundle, key, contract):
        self.identity = validate_contract(contract)
        if software_identity() != contract["adapter_sha256"]:
            raise ValueError("冻结 adapter/计量软件身份改变")
        import torch
        from transformers import AutoTokenizer, AutoModelForCausalLM
        if bundle_identity(bundle) != contract["bundle"]:
            raise ValueError("推理前模型 bytes 身份改变")
        self.contract, self.key, self.torch = contract, key, torch
        cfg = json.loads((Path(bundle) / "config.json").read_bytes())
        if cfg.get("model_type") != "qwen2":
            raise ValueError("当前真实 adapter 仅实现冻结 Qwen2 模型")
        self.tokenizer = AutoTokenizer.from_pretrained(bundle, local_files_only=True, trust_remote_code=False)
        self.model = AutoModelForCausalLM.from_pretrained(bundle, local_files_only=True, trust_remote_code=False,
            device_map="auto", dtype="auto")
        self.model.eval()
        self.generate_lock = threading.Lock()
        super().__init__(("127.0.0.1", 0), LocalHandler)

    def encode(self, payload):
        validate_offline_payload(payload)
        # 当前 adapter 是贪心解码，不能静默忽略调用方的采样或 seed 要求。
        if (payload.get("temperature", 0) != 0 or payload.get("top_p", 1) != 1
                or "seed" in payload or payload.get("tool_choice", "auto") != "auto"
                or payload.get("stop") is not None or payload.get("n", 1) != 1
                or payload.get("frequency_penalty", 0) != 0 or payload.get("presence_penalty", 0) != 0
                or payload.get("parallel_tool_calls", True) is not True):
            raise ValueError("当前冻结本地 adapter 不支持这些生成参数")
        if payload.get("model") != self.contract["model_id"]:
            raise ValueError("model 身份不符")
        maximum = payload.get("max_tokens", payload.get("max_completion_tokens"))
        if type(maximum) is not int or not 0 < maximum <= self.contract["max_output_tokens"]:
            raise ValueError("max output 不符")
        # Template 必须同时覆盖工具 schema、历史 tool arguments/results 和所有消息。
        encoded = self.tokenizer.apply_chat_template(template_messages(payload["messages"]), tools=payload.get("tools") or None,
            tokenize=True, add_generation_prompt=True, return_tensors="pt")
        if hasattr(encoded, "input_ids"):
            encoded = encoded.input_ids
        if encoded.shape[-1] + maximum > self.contract["context_window"]:
            raise ValueError("超出冻结 context；禁止静默截断")
        return encoded, maximum


def template_messages(messages):
    if not isinstance(messages, list) or not messages:
        raise ValueError("本地模板需要非空消息列表")
    result = []
    for original in messages:
        if original.get("role") not in ("system", "user", "assistant", "tool"):
            raise ValueError("本地模板不支持该 role")
        row = dict(original)
        content = row.get("content")
        row["content"] = "\n".join(p["text"] for p in content) if isinstance(content, list) else content or ""
        if row.get("tool_calls"):
            calls = []
            for call in row["tool_calls"]:
                function = dict(call["function"])
                if function["name"] not in TOOLS:
                    raise ValueError("未知历史工具")
                arguments = function["arguments"]
                function["arguments"] = json.loads(arguments) if isinstance(arguments, str) else arguments
                if not isinstance(function["arguments"], dict):
                    raise ValueError("历史工具参数必须为 JSON object")
                calls.append({**call, "function": function})
            row["tool_calls"] = calls
        result.append(row)
    return result


def local_tool_response(text):
    blocks = re.findall(r"<tool_call>\s*(.*?)\s*</tool_call>", text, re.S)
    if not blocks:
        return {"role": "assistant", "content": text}, "stop"
    calls = []
    for index, block in enumerate(blocks):
        row = json.loads(block)
        if (not isinstance(row, dict) or set(row) != {"name", "arguments"}
                or row["name"] not in TOOLS or not isinstance(row["arguments"], dict)):
            raise ValueError("真实模型返回未知/非本地 tool")
        calls.append({"id": "local-tool-" + str(index), "type": "function",
            "function": {"name": row["name"], "arguments": json.dumps(row["arguments"], ensure_ascii=False)}})
    return {"role": "assistant", "content": None, "tool_calls": calls}, "tool_calls"


class LocalHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args):
        pass

    def reply(self, code, body, content_type="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        self.wfile.write(body)

    def do_POST(self):
        server = self.server
        cancel, done = threading.Event(), threading.Event()
        self.connection.settimeout(30)
        def watch():
            while not done.wait(0.05):
                try:
                    readable, _, _ = select.select([self.connection], [], [], 0)
                    if readable and self.connection.recv(1, socket.MSG_PEEK) == b"":
                        cancel.set()
                        return
                except OSError:
                    cancel.set()
                    return
        watcher = threading.Thread(target=watch, daemon=True)
        try:
            if not hmac.compare_digest(self.headers.get("Authorization", ""), "Bearer " + server.key):
                return self.reply(401, b'{"error":"local credential"}')
            size = int(self.headers.get("Content-Length", "0"))
            if self.headers.get("Transfer-Encoding") or not 0 < size <= 8 * 1024**2:
                return self.reply(400, b'{"error":"bounded body required"}')
            raw = self.rfile.read(size)
            if len(raw) != size:
                raise ValueError("request incomplete")
            payload = json.loads(raw)
            encoded, maximum = server.encode(payload)
            count = int(encoded.shape[-1])
            if self.path == "/cairn/count":
                return self.reply(200, json.dumps({"input_tokens": count, "request_sha256": hashlib.sha256(raw).hexdigest(),
                    "contract_sha256": server.identity}).encode())
            if self.path != "/v1/chat/completions":
                return self.reply(404, b'{"error":"unsupported endpoint"}')
            watcher.start()
            from transformers import StoppingCriteria, StoppingCriteriaList
            class StopOnDisconnect(StoppingCriteria):
                def __call__(self, *_args, **_kwargs):
                    return cancel.is_set()
            while not server.generate_lock.acquire(timeout=0.05):
                if cancel.is_set():
                    return
            try:
                if cancel.is_set():
                    return
                with server.torch.inference_mode():
                    output = server.model.generate(encoded.to(server.model.device), max_new_tokens=maximum,
                        do_sample=False, use_cache=True, stopping_criteria=StoppingCriteriaList([StopOnDisconnect()]))
            finally:
                server.generate_lock.release()
            if cancel.is_set():
                return  # 未完成 generation 没有可靠最终 usage，网关保留预留/未知。
            generated = output[0, count:]
            tokens = int(generated.shape[-1])
            if tokens > maximum:
                raise ValueError("runtime 违反输出上限")
            text = server.tokenizer.decode(generated, skip_special_tokens=True)
            message, finish = local_tool_response(text)
            if finish == "stop" and tokens == maximum:
                finish = "length"
            response = {"id": "local-completion", "object": "chat.completion", "created": 0,
                "model": server.contract["model_id"], "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                "usage": {"prompt_tokens": count, "completion_tokens": tokens, "total_tokens": count + tokens}}
            if payload.get("stream"):
                delta = {k: v for k, v in message.items() if k != "role"}
                if "tool_calls" in delta:
                    delta["tool_calls"] = [{"index": i, **call} for i, call in enumerate(delta["tool_calls"])]
                first = {"id": response["id"], "object": "chat.completion.chunk", "created": 0, "model": response["model"],
                    "choices": [{"index": 0, "delta": {"role": "assistant", **delta}, "finish_reason": None}]}
                end = {**first, "choices": [{"index": 0, "delta": {}, "finish_reason": finish}]}
                usage = {**first, "choices": [], "usage": response["usage"]}
                body = b"".join(b"data: " + json.dumps(r, ensure_ascii=False).encode() + b"\n\n" for r in (first, end, usage)) + b"data: [DONE]\n\n"
                self.reply(200, body, "text/event-stream")
            else:
                self.reply(200, json.dumps(response, ensure_ascii=False).encode())
        except (ValueError, KeyError, TypeError):
            self.reply(400, b'{"error":"local contract mismatch"}')
        except Exception:
            self.reply(503, b'{"error":"local inference unavailable"}')
        finally:
            done.set()
            if watcher.ident:
                watcher.join(timeout=1)
