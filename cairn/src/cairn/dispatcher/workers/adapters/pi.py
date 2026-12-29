from __future__ import annotations

import json
from pathlib import PurePosixPath
from typing import Any

from cairn.dispatcher.config import WorkerConfig
from cairn.dispatcher.ledger.propagate import (
    LEDGER_PATH_ENV_VAR,
    LEDGER_READ_CHANGES_TOOL,
    PI_EXTENSION_ENV,
)
from cairn.dispatcher.workers.base import DriverResult, WorkerDriver
from cairn.dispatcher.workers.failures import (
    FAILURE_CLASS_NO_MODEL_OUTPUT,
    ModelOutputError,
    classify_upstream_error,
)
from cairn.dispatcher.workers.health import HealthResult, http_ping, proxies_from_env


class PiDriver(WorkerDriver):
    type_name = "pi"

    def __init__(self, local: bool = False):
        self.local = local

    def local_binary(self) -> str | None:
        return "pi"

    def check_health(self, worker: WorkerConfig, *, timeout: float) -> HealthResult:
        env = worker.env
        base = env["PI_BASE_URL"].rstrip("/")
        model = env["PI_MODEL"]
        api = env["PI_PROVIDER_API"]
        proxies = proxies_from_env(env)
        headers = {"Authorization": f"Bearer {env['PI_API_KEY']}", "content-type": "application/json"}
        if "anthropic" in api:
            return http_ping(
                f"{base}/v1/messages",
                headers={**headers, "anthropic-version": "2023-06-01"},
                json_body={"model": model, "max_tokens": 10, "messages": [{"role": "user", "content": "ping"}]},
                timeout=timeout,
                proxies=proxies,
            )
        if "responses" in api:
            return http_ping(
                f"{base}/responses",
                headers=headers,
                json_body={"model": model, "input": [{"role": "user", "content": "ping"}], "stream": False},
                timeout=timeout,
                proxies=proxies,
            )
        # openai-completions and anything else: OpenAI-compatible chat/completions
        return http_ping(
            f"{base}/chat/completions",
            headers=headers,
            json_body={"model": model, "max_tokens": 10, "messages": [{"role": "user", "content": "ping"}]},
            timeout=timeout,
            proxies=proxies,
        )

    def describe_health(self, worker: WorkerConfig) -> str:
        env = worker.env
        return f"POST {env['PI_BASE_URL']} (api={env['PI_PROVIDER_API']}, model={env['PI_MODEL']})"

    def build_execute(self, worker: WorkerConfig, prompt: str, session: str | None) -> DriverResult:
        if self.local:
            return DriverResult(argv=self._local_argv(worker, prompt, session), session=session)
        env = worker.env
        argv = [
            "--provider",
            "cairn",
            "--model",
            env["PI_MODEL"],
            "--mode",
            "json",
            "--session-dir",
            self._session_dir(worker),
        ]
        if session:
            argv.extend(["--session", session])
        argv.extend(["-p", prompt])
        return DriverResult(argv=self._wrap_with_models(worker, argv), session=session)

    def build_conclude(self, worker: WorkerConfig, prompt: str, session: str) -> list[str]:
        if self.local:
            return self._local_argv(worker, prompt, session, enable_tools=False)
        env = worker.env
        argv = [
            "--provider",
            "cairn",
            "--model",
            env["PI_MODEL"],
            "--mode",
            "json",
            "--session-dir",
            self._session_dir(worker),
            "--session",
            session,
            "-p",
            prompt,
        ]
        return self._wrap_with_models(worker, argv, enable_tools=False)

    def _local_argv(self, worker: WorkerConfig, prompt: str, session: str | None,
                    *, enable_tools: bool = True) -> list[str]:
        # Native pi: no models.json injection and no --provider/--model overrides, so pi uses
        # its own host configuration. A tiny sh wrapper just ensures the session dir exists.
        session_dir = self._session_dir(worker)
        pi_argv = [
            "--mode",
            "json",
            "--session-dir",
            session_dir,
            "--no-extensions",
            "--no-skills",
            "--no-prompt-templates",
            "--no-themes",
            "--no-context-files",
        ]
        if self._tools_disabled(worker):
            pi_argv.append("--no-tools")
        elif enable_tools:
            pi_argv.extend(["--tools", self._tools_value(worker)])
        if session:
            pi_argv.extend(["--session", session])
        pi_argv.extend(["-p", prompt])
        script = 'sdir="$1"\nshift\nmkdir -p "$sdir"\nexec pi "$@"\n'
        extension = [] if self._tools_disabled(worker) else self._extension_argv(worker)
        return ["/bin/sh", "-lc", script, "--", session_dir, *pi_argv, *extension]

    def extract_session(self, session: str | None, stdout: str, stderr: str) -> str | None:
        if session:
            return session
        for event in self._iter_events(stdout):
            if event.get("type") != "session":
                continue
            session_id = event.get("id")
            if isinstance(session_id, str) and session_id:
                return session_id
        return None

    def extract_response_text(self, stdout: str, stderr: str) -> str:
        assistant_message = self._last_assistant_message(stdout)
        if assistant_message is None:
            # 没有任何 assistant 消息（例如进程在响应前被杀）：这是"无模型输出"，
            # 不是格式错误。绝不能把整个 JSONL transcript 当模型文本回退，
            # 否则 parser 会把 {"type":"session",...} 会话头当结论解析。
            raise ModelOutputError(
                FAILURE_CLASS_NO_MODEL_OUTPUT,
                "pi transcript contains no assistant message",
            )
        error_message = assistant_message.get("errorMessage")
        if assistant_message.get("stopReason") == "error" or error_message:
            # Pi 把上游 HTTP/传输错误渲染成 content=[] + stopReason=error 的
            # assistant 消息；按 errorMessage 分类（如 "429 input_tokens"）。
            raise ModelOutputError(
                classify_upstream_error(str(error_message or "")),
                f"pi assistant error: {error_message}",
            )
        content = assistant_message.get("content")
        if not isinstance(content, list):
            raise ModelOutputError(
                FAILURE_CLASS_NO_MODEL_OUTPUT,
                "pi assistant content is not a text list",
            )
        parts: list[str] = []
        for item in content:
            if not isinstance(item, dict):
                continue
            if item.get("type") != "text":
                continue
            text = item.get("text")
            if isinstance(text, str) and text:
                parts.append(text)
        model_text = "\n".join(parts).strip()
        if not model_text:
            # 同一条消息里的工具调用不是失败理由。没有文本才是这个阶段没有产出。
            raise ModelOutputError(
                FAILURE_CLASS_NO_MODEL_OUTPUT,
                "pi assistant message contains no text content",
            )
        return model_text

    def output_truncated(self, stdout: str, stderr: str) -> bool:
        """Pi 在 completion-token 上限处返回 stopReason=length。"""
        message = self._last_assistant_message(stdout)
        return isinstance(message, dict) and message.get("stopReason") == "length"

    def _last_assistant_message(self, stdout: str) -> dict[str, Any] | None:
        assistant_message: dict[str, Any] | None = None
        for event in self._iter_events(stdout):
            event_type = event.get("type")
            if event_type == "turn_end":
                message = event.get("message")
                if isinstance(message, dict) and message.get("role") == "assistant":
                    assistant_message = message
            elif event_type == "agent_end":
                messages = event.get("messages")
                if isinstance(messages, list):
                    for message in reversed(messages):
                        if isinstance(message, dict) and message.get("role") == "assistant":
                            assistant_message = message
                            break
        return assistant_message

    def _wrap_with_models(self, worker: WorkerConfig, pi_argv: list[str], *, enable_tools: bool = True) -> list[str]:
        script = (
            'agent_dir="$1"\n'
            'models_json="$2"\n'
            "shift 2\n"
            'mkdir -p "$agent_dir"\n'
            'mkdir -p "$agent_dir/sessions"\n'
            'printf "%s" "$models_json" > "$agent_dir/models.json"\n'
            'exec env PI_CODING_AGENT_DIR="$agent_dir" pi "$@"\n'
        )
        argv = [
            "--no-extensions",
            "--no-skills",
            "--no-prompt-templates",
            "--no-themes",
            "--no-context-files",
        ]
        if self._tools_disabled(worker):
            # 省略 --tools 时允许列表未设置，pi 0.73 会启用全部已注册工具，
            # 包括扩展里的 ledger_read_changes。--no-tools 才把允许列表置空。
            # 同时不加载台账扩展，避免这个工具被注册。
            argv.append("--no-tools")
        elif enable_tools:
            argv.extend(["--tools", self._tools_value(worker)])
        if not self._tools_disabled(worker):
            argv.extend(self._extension_argv(worker))
        return [
            "/bin/sh",
            "-lc",
            script,
            "--",
            self._agent_dir(worker),
            self._models_json(worker),
            *argv,
            *pi_argv,
        ]

    # 台账只读扩展（Hypothesis Ledger v3）：worker env 里有 CAIRN_PI_EXTENSION
    # 时加载。扩展由 start_ledger_watch 安装进容器；--no-extensions 只关自动
    # 发现，显式 -e 仍然生效（pi CLI 契约）。未设置时 argv 与 v2 完全一致。
    LEDGER_TOOL = LEDGER_READ_CHANGES_TOOL
    EXTENSION_ENV = PI_EXTENSION_ENV
    LEDGER_PATH_ENV = LEDGER_PATH_ENV_VAR
    BASE_TOOLS = "read,write,edit,bash,grep,find,ls"
    # Reason / Planner 显式无工具。图和台账已经在提示里。只省略 --tools 时，
    # pi 0.73 仍会启用扩展注册的 ledger_read_changes，模型用它打出无文本的工具轮。
    NO_TOOLS_ENV = "CAIRN_PI_NO_TOOLS"

    @classmethod
    def _tools_value(cls, worker: WorkerConfig) -> str:
        base = worker.env.get("CAIRN_PI_TOOLS") or cls.BASE_TOOLS
        if not worker.env.get(cls.EXTENSION_ENV):
            return base
        names = [item for item in base.split(",") if item]
        if cls.LEDGER_TOOL not in names:
            names.append(cls.LEDGER_TOOL)
        return ",".join(names)

    @classmethod
    def _tools_disabled(cls, worker: WorkerConfig) -> bool:
        value = worker.env.get(cls.NO_TOOLS_ENV)
        return isinstance(value, str) and value.strip().lower() in ("1", "true", "yes", "on")

    @classmethod
    def _extension_argv(cls, worker: WorkerConfig) -> list[str]:
        extension = worker.env.get(cls.EXTENSION_ENV)
        if not extension:
            return []
        # CAIRN_LEDGER_PATH 已在 worker.env 里，随 exec 环境进入 pi 进程。
        return ["-e", extension]

    @staticmethod
    def _agent_dir(worker: WorkerConfig) -> str:
        return str(PurePosixPath("/tmp/cairn-pi") / worker.name)

    @staticmethod
    def _session_dir(worker: WorkerConfig) -> str:
        return str(PurePosixPath(PiDriver._agent_dir(worker)) / "sessions")

    @staticmethod
    def _iter_events(stdout: str) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        for line in stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(payload, dict):
                events.append(payload)
        return events

    @staticmethod
    def _models_json(worker: WorkerConfig) -> str:
        env = worker.env
        model: dict[str, Any] = {
            "id": env["PI_MODEL"],
            "name": env["PI_MODEL"],
        }
        context_window = env.get("PI_MODEL_CONTEXT_WINDOW")
        if context_window:
            model["contextWindow"] = int(context_window)
        # pi 对自定义模型的默认 maxTokens 是 16384；固定出口合同要求输出上限
        # 与预算合同一致（freeze_request 校验 max_tokens <= maximum），缺省会
        # 导致每个真实请求都被出口拒绝。
        max_output = env.get("EXPERIMENT_MAX_OUTPUT_TOKENS")
        if max_output:
            model["maxTokens"] = int(max_output)

        provider: dict[str, Any] = {
            "baseUrl": env["PI_BASE_URL"],
            "api": env["PI_PROVIDER_API"],
            "apiKey": env["PI_API_KEY"],
            "models": [model],
        }
        payload = {"providers": {"cairn": provider}}
        return json.dumps(payload, ensure_ascii=True, separators=(",", ":"))
