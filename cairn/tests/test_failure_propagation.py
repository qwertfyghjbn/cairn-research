"""Typed failure propagation：无模型输出 ≠ 模型输出格式错误。

覆盖 w2-s42（run-20261004-a638fcacec52）暴露的失败链：
gateway 429 → Pi content=[]/stopReason=error → adapter 不得回退 transcript →
parser 不得被调用 → 任务以 failed:<failure_class> 结束且不触发 conclude fallback。
"""

from __future__ import annotations

import json

import pytest

from cairn.dispatcher.contracts import (
    ContractViolation,
    parse_json_output,
    validate_bootstrap_conclude_payload,
    validate_bootstrap_execute_payload,
    validate_reason_payload,
)
from cairn.dispatcher.tasks import bootstrap as bootstrap_task
from cairn.dispatcher.tasks.common import extract_model_output
from cairn.dispatcher.workers.adapters.pi import PiDriver
from cairn.dispatcher.workers.failures import (
    FAILURE_CLASS_BUDGET_EXHAUSTED,
    FAILURE_CLASS_CLIENT_DISCONNECTED,
    FAILURE_CLASS_NO_MODEL_OUTPUT,
    FAILURE_CLASS_PROVIDER_AUTH,
    FAILURE_CLASS_PROVIDER_ERROR,
    FAILURE_CLASS_UPSTREAM_TIMEOUT,
    ModelOutputError,
    classify_upstream_error,
)
from cairn.dispatcher.scheduler.failure_policy import family_of
from cairn.dispatcher.runtime.cancellation import TaskCancellation
from cairn.dispatcher.runtime.process import ProcessResult

from conftest import (
    FakeClient,
    FakeContainerManager,
    FakeDriver,
    FakeLease,
    make_config,
    make_intent,
    make_project,
)


def _lease_factory(lease: FakeLease):
    return lambda *_args, **_kwargs: lease


def test_pi_driver_detects_length_stop_reason() -> None:
    driver = PiDriver()
    truncated = json.dumps({
        "type": "turn_end",
        "message": {
            "role": "assistant",
            "stopReason": "length",
            "content": [{"type": "text", "text": "partial output"}],
        },
    })
    complete = json.dumps({
        "type": "turn_end",
        "message": {
            "role": "assistant",
            "stopReason": "stop",
            "content": [{"type": "text", "text": '{"accepted": true}'}],
        },
    })
    assert driver.output_truncated(truncated, "") is True
    assert driver.extract_response_text(truncated, "") == "partial output"
    assert driver.output_truncated(complete, "") is False


@pytest.mark.parametrize("name", ["pps_i021", "palo_truncated"])
def test_archived_conclude_truncation_is_detected(name) -> None:
    from pathlib import Path

    path = Path(__file__).parent / "fixtures" / "conclude_archive" / f"{name}.jsonl"
    text = path.read_text(encoding="utf-8")
    assert PiDriver().output_truncated(text, "") is True
    with pytest.raises(ValueError, match="no JSON object found"):
        parse_json_output(text)


class PiLikeDriver(FakeDriver):
    """FakeDriver，但 extract_response_text 使用真实 PiDriver 语义。"""

    def __init__(self) -> None:
        super().__init__()
        self._pi = PiDriver()

    def extract_response_text(self, stdout: str, stderr: str) -> str:
        return self._pi.extract_response_text(stdout, stderr)


def _run_bootstrap_with_driver(monkeypatch, driver: FakeDriver, results) -> tuple[str, FakeClient]:
    from collections.abc import Iterable, Iterator

    config = make_config()
    intent = make_intent()
    project = make_project(intents=[intent])
    client = FakeClient(project)
    containers = FakeContainerManager()
    lease = FakeLease()
    monkeypatch.setattr(bootstrap_task, "get_driver", lambda *_a, **_k: driver)
    monkeypatch.setattr(bootstrap_task.HeartbeatLease, "for_intent", _lease_factory(lease))
    if isinstance(results, Iterable) and not isinstance(results, ProcessResult):
        iterator: Iterator[ProcessResult] = iter(results)

        def _next_result(*_args, **_kwargs) -> ProcessResult:
            return next(iterator)

        monkeypatch.setattr(bootstrap_task, "run_worker_process", _next_result)
    else:
        monkeypatch.setattr(
            bootstrap_task,
            "run_worker_process",
            lambda *_args, **_kwargs: results,
        )
    outcome = bootstrap_task.run_bootstrap_task(
        config, client, containers, project, intent, config.workers[0], TaskCancellation()
    )
    return outcome, client


def _pi_transcript(*, assistant: dict | None, session_first: bool = True) -> str:
    lines = [
        json.dumps(
            {
                "type": "session",
                "version": 3,
                "id": "01aTEST00-0000-0000-0000-000000000000",
                "timestamp": "2026-10-04T00:00:00.000Z",
                "cwd": "/home/kali/workspace",
            }
        ),
        json.dumps({"type": "agent_start"}),
        json.dumps({"type": "turn_start"}),
        json.dumps(
            {
                "type": "message_start",
                "message": {"role": "user", "content": [{"type": "text", "text": "# Task"}]},
            }
        ),
        json.dumps({"type": "message_end"}),
    ]
    if assistant is not None:
        lines.append(json.dumps({"type": "message_start", "message": assistant}))
        lines.append(json.dumps({"type": "message_end"}))
        lines.append(json.dumps({"type": "turn_end", "message": assistant}))
    lines.append(json.dumps({"type": "agent_end", "messages": []}))
    if not session_first:  # pragma: no cover - 保留参数对称性
        lines.reverse()
    return "\n".join(lines)


def _error_assistant(error_message: str) -> dict:
    return {
        "role": "assistant",
        "content": [],
        "api": "openai-completions",
        "provider": "cairn",
        "model": "deepseek-flash",
        "usage": {"input": 0, "output": 0, "totalTokens": 0},
        "stopReason": "error",
        "errorMessage": error_message,
    }


def _text_assistant(text: str) -> dict:
    return {"role": "assistant", "content": [{"type": "text", "text": text}]}


class TestClassifyUpstreamError:
    def test_budget_deny_reason_maps_to_budget_exhausted(self) -> None:
        assert classify_upstream_error("429 input_tokens") == FAILURE_CLASS_BUDGET_EXHAUSTED
        assert classify_upstream_error("output_tokens") == FAILURE_CLASS_BUDGET_EXHAUSTED
        assert classify_upstream_error("cost_usd") == FAILURE_CLASS_BUDGET_EXHAUSTED
        assert classify_upstream_error("llm_calls") == FAILURE_CLASS_BUDGET_EXHAUSTED

    def test_timeout_markers(self) -> None:
        assert classify_upstream_error("request timed out") == FAILURE_CLASS_UPSTREAM_TIMEOUT
        assert classify_upstream_error("ETIMEDOUT waiting for headers") == FAILURE_CLASS_UPSTREAM_TIMEOUT

    def test_provider_auth_failure_is_not_retried(self) -> None:
        assert classify_upstream_error("401 Unauthorized") == FAILURE_CLASS_PROVIDER_AUTH
        assert classify_upstream_error("403 invalid api key") == FAILURE_CLASS_PROVIDER_AUTH
        assert family_of(FAILURE_CLASS_PROVIDER_AUTH) == "no_retry"
        stdout = json.dumps({
            "type": "turn_end",
            "message": _error_assistant("401 Unauthorized"),
        })
        with pytest.raises(ModelOutputError) as exc:
            PiDriver().extract_response_text(stdout, "")
        assert exc.value.failure_class == FAILURE_CLASS_PROVIDER_AUTH

    def test_disconnect_markers(self) -> None:
        assert classify_upstream_error("connection closed without response") == FAILURE_CLASS_CLIENT_DISCONNECTED
        assert classify_upstream_error("ECONNRESET") == FAILURE_CLASS_CLIENT_DISCONNECTED

    def test_unknown_defaults_to_provider_error(self) -> None:
        assert classify_upstream_error("500 internal") == FAILURE_CLASS_PROVIDER_ERROR
        assert classify_upstream_error("") == FAILURE_CLASS_PROVIDER_ERROR

    def test_unknown_failure_class_rejected(self) -> None:
        with pytest.raises(ValueError):
            ModelOutputError("not_a_class")


class TestPiDriverTypedFailures:
    def test_budget_denied_transcript_raises_typed_error(self) -> None:
        driver = PiDriver()
        stdout = _pi_transcript(assistant=_error_assistant("429 input_tokens"))
        with pytest.raises(ModelOutputError) as excinfo:
            driver.extract_response_text(stdout, "")
        assert excinfo.value.failure_class == FAILURE_CLASS_BUDGET_EXHAUSTED
        assert "429 input_tokens" in excinfo.value.detail

    def test_provider_error_transcript(self) -> None:
        with pytest.raises(ModelOutputError) as excinfo:
            PiDriver().extract_response_text(_pi_transcript(assistant=_error_assistant("500 upstream")), "")
        assert excinfo.value.failure_class == FAILURE_CLASS_PROVIDER_ERROR

    def test_no_assistant_message_raises_no_model_output(self) -> None:
        with pytest.raises(ModelOutputError) as excinfo:
            PiDriver().extract_response_text(_pi_transcript(assistant=None), "")
        assert excinfo.value.failure_class == FAILURE_CLASS_NO_MODEL_OUTPUT

    def test_empty_content_without_error_raises_no_model_output(self) -> None:
        assistant = {"role": "assistant", "content": [], "stopReason": "end"}
        with pytest.raises(ModelOutputError) as excinfo:
            PiDriver().extract_response_text(_pi_transcript(assistant=assistant), "")
        assert excinfo.value.failure_class == FAILURE_CLASS_NO_MODEL_OUTPUT

    def test_whitespace_text_raises_no_model_output(self) -> None:
        with pytest.raises(ModelOutputError) as excinfo:
            PiDriver().extract_response_text(_pi_transcript(assistant=_text_assistant("   \n ")), "")
        assert excinfo.value.failure_class == FAILURE_CLASS_NO_MODEL_OUTPUT

    def test_tool_call_with_text_is_not_a_model_failure(self) -> None:
        assistant = {
            "role": "assistant",
            "content": [
                {"type": "toolCall", "name": "bash", "arguments": {"command": "ls"}},
                {"type": "text", "text": '{"accepted":true,"data":{"intents":[]}}'},
            ],
            "stopReason": "stop",
        }
        text = PiDriver().extract_response_text(_pi_transcript(assistant=assistant), "")
        assert text == '{"accepted":true,"data":{"intents":[]}}'

    def test_real_text_is_returned_without_transcript_fallback(self) -> None:
        stdout = _pi_transcript(assistant=_text_assistant('{"accepted":true,"data":{"fact":{"description":"x"}}}'))
        text = PiDriver().extract_response_text(stdout, "")
        assert text == '{"accepted":true,"data":{"fact":{"description":"x"}}}'
        assert "session" not in text

    def test_session_header_is_never_parsed_as_model_output(self) -> None:
        # 回归 w2-s42：真实失败 transcript（多轮 429 自动重试）不得产生任何 parser 输入。
        driver = PiDriver()
        stdout = _pi_transcript(assistant=_error_assistant("429 input_tokens"))
        stdout += "\n" + json.dumps({"type": "auto_retry_start", "attempt": 1, "maxAttempts": 3, "errorMessage": "429 input_tokens"})
        stdout += "\n" + _pi_transcript(assistant=_error_assistant("429 input_tokens"))
        with pytest.raises(ModelOutputError) as excinfo:
            driver.extract_response_text(stdout, "")
        assert excinfo.value.failure_class == FAILURE_CLASS_BUDGET_EXHAUSTED


class TestExtractModelOutputBoundary:
    def test_stub_driver_empty_text_raises_typed_error(self) -> None:
        class EmptyDriver:
            def extract_response_text(self, stdout: str, stderr: str) -> str:
                return stdout

        with pytest.raises(ModelOutputError) as excinfo:
            extract_model_output(EmptyDriver(), "  \n ", "")
        assert excinfo.value.failure_class == FAILURE_CLASS_NO_MODEL_OUTPUT

    def test_parser_not_invoked_when_adapter_raises(self) -> None:
        calls = {"parse": 0}

        class RaisingDriver:
            def extract_response_text(self, stdout: str, stderr: str) -> str:
                raise ModelOutputError(FAILURE_CLASS_BUDGET_EXHAUSTED, "429 input_tokens")

        def _spy_parse(_text: str) -> dict:
            calls["parse"] += 1
            return {}

        import cairn.dispatcher.contracts as contracts

        original = contracts.parse_json_output
        contracts.parse_json_output = _spy_parse
        try:
            with pytest.raises(ModelOutputError):
                extract_model_output(RaisingDriver(), "irrelevant", "")
        finally:
            contracts.parse_json_output = original
        assert calls["parse"] == 0


class TestContractViolationMessages:
    def test_conclude_shape_violation_is_contract_invalid_not_accepted_error(self) -> None:
        with pytest.raises(ContractViolation) as excinfo:
            validate_bootstrap_conclude_payload({"type": "session", "version": 3, "id": "x"})
        message = str(excinfo.value)
        assert "contract_invalid" in message
        assert "accepted must be true or false" not in message

    def test_string_accepted_is_contract_invalid(self) -> None:
        with pytest.raises(ContractViolation, match="accepted must be a boolean"):
            validate_bootstrap_conclude_payload({"accepted": "true", "data": {"fact": {"description": "x"}}})

    def test_contract_violation_is_value_error_for_compat(self) -> None:
        assert issubclass(ContractViolation, ValueError)

    def test_valid_payloads_still_accepted(self) -> None:
        assert validate_bootstrap_conclude_payload({"fact": {"description": "x"}}) == ("fact", "x")
        assert validate_bootstrap_conclude_payload(
            {"accepted": True, "data": {"fact": {"description": "x"}}}
        ) == ("fact", "x")
        kind, data = validate_bootstrap_execute_payload(
            {"accepted": True, "data": {"fact": {"description": "f"}, "complete": {"description": "c"}}}
        )
        assert kind == "complete" and data["fact_description"] == "f"

    def test_missing_accepted_on_reason_contract_message(self) -> None:
        with pytest.raises(ContractViolation, match="intents is required"):
            validate_reason_payload({"accepted": True, "data": {}}, open_intents_empty=True, max_intents=3)

    def test_parse_json_output_still_strict(self) -> None:
        with pytest.raises(ValueError):
            parse_json_output("no json here at all")


def _run_bootstrap_with_stdout(monkeypatch, stdout: str) -> tuple[str, FakeClient, FakeDriver]:
    driver = FakeDriver()
    outcome, client = _run_bootstrap_with_driver(monkeypatch, driver, ProcessResult(0, stdout, ""))
    return outcome, client, driver


class TestBootstrapTaskTypedOutcome:
    def test_no_model_output_skips_conclude_fallback_and_releases(self, monkeypatch) -> None:
        stdout = _pi_transcript(assistant=_error_assistant("429 input_tokens"))
        driver = PiLikeDriver()
        outcome, client = _run_bootstrap_with_driver(monkeypatch, driver, ProcessResult(0, stdout, ""))
        assert outcome == f"failed:{FAILURE_CLASS_BUDGET_EXHAUSTED}"
        # 关键回归：不再派发 conclude fallback（w2 中每次空转 21s 的来源）。
        assert driver.conclude_prompts == []
        assert client.released == [("proj_001", "i001", "test-worker")]

    def test_contract_violation_still_uses_conclude_fallback(self, monkeypatch) -> None:
        # 模型确实输出了文本但不是 JSON：保留原 conclude fallback 行为，
        # conclude 返回合法 JSON → 任务成功（原语义不变）。
        driver = FakeDriver()
        results = [
            ProcessResult(0, "plain text not json", ""),
            ProcessResult(0, '{"accepted":true,"data":{"fact":{"description":"recovered"}}}', ""),
        ]
        outcome, client = _run_bootstrap_with_driver(monkeypatch, driver, results)
        assert outcome == "success"
        assert driver.conclude_prompts, "conclude fallback must still run for text-with-bad-shape"

    def test_healthy_json_bootstraps(self, monkeypatch) -> None:
        stdout = '{"accepted":true,"data":{"fact":{"description":"solved"},"complete":{"description":"done"}}}'
        outcome, client, _driver = _run_bootstrap_with_stdout(monkeypatch, stdout)
        assert outcome == "success"
        assert client.concluded and client.completed
