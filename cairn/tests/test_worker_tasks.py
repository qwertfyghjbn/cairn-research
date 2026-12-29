from __future__ import annotations

import logging
from collections.abc import Iterator

from cairn.dispatcher.protocol.client import ApiResult
from cairn.dispatcher.runtime.cancellation import TaskCancellation
from cairn.dispatcher.runtime.process import ProcessResult
from cairn.dispatcher.workers.health import HealthResult
from cairn.dispatcher.tasks import bootstrap, explore, reason
from cairn.dispatcher.tasks.common import write_conclude_result_with_fact_id
from cairn.server.models import Fact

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


def test_reason_writes_graph_snapshot_and_creates_intent(monkeypatch) -> None:
    config = make_config()
    project = make_project()
    client = FakeClient(project)
    containers = FakeContainerManager()
    driver = FakeDriver()
    lease = FakeLease()
    graph_yaml = "project:\n  title: huge\n" + ("x" * 100_000)

    monkeypatch.setattr(reason, "get_driver", lambda *_a, **_k: driver)
    monkeypatch.setattr(reason.HeartbeatLease, "for_reason", _lease_factory(lease))
    monkeypatch.setattr(
        reason,
        "run_worker_process",
        lambda *_args, **_kwargs: ProcessResult(
            0,
            '{"accepted":true,"data":{"intents":[{"from":["f001"],"description":"next step"}]}}',
            "",
        ),
    )

    outcome = reason.run_reason_task(
        config,
        client,
        containers,
        project,
        graph_yaml,
        config.workers[0],
        TaskCancellation(),
    )

    assert outcome == "success"
    assert client.created_intents == [("proj_001", ["f001"], "next step", "test-worker")]
    assert client.released_reasons == [("proj_001", "test-worker")]
    assert lease.started and lease.stopped
    assert len(containers.writes) == 1
    container_name, path, content = containers.writes[0]
    assert container_name == "container-proj_001"
    assert path.startswith("/tmp/cairn-prompts/reason_execute-")
    assert path.endswith("/graph.yaml")
    assert content == graph_yaml
    assert graph_yaml not in driver.execute_prompts[0]
    assert path in driver.execute_prompts[0]


def test_reason_runs_without_tools_and_restores_worker_env(monkeypatch) -> None:
    """Reason 的图和台账都在提示里；带工具只会产生空转轮（24 tokens、无文本）。"""
    config = make_config()
    project = make_project()
    client = FakeClient(project)
    containers = FakeContainerManager()
    driver = FakeDriver()
    lease = FakeLease()
    seen: list[dict] = []
    original_build_execute = driver.build_execute

    def _build_execute(worker, prompt, session):
        seen.append(dict(worker.env))
        return original_build_execute(worker, prompt, session)

    monkeypatch.setattr(reason, "get_driver", lambda *_a, **_k: driver)
    monkeypatch.setattr(driver, "build_execute", _build_execute)
    monkeypatch.setattr(reason.HeartbeatLease, "for_reason", _lease_factory(lease))
    monkeypatch.setattr(
        reason,
        "run_worker_process",
        lambda *_a, **_k: ProcessResult(
            0,
            '{"accepted":true,"data":{"intents":[{"from":["f001"],"description":"next step"}]}}',
            "",
        ),
    )

    outcome = reason.run_reason_task(
        config,
        client,
        containers,
        project,
        "project:\n  title: t\n",
        config.workers[0],
        TaskCancellation(),
    )

    assert outcome == "success"
    assert seen and seen[0].get("CAIRN_PI_NO_TOOLS") == "1"
    assert seen[0].get("CAIRN_PI_TOOLS") == ""
    # 任务结束后 worker.env 不能留下这次调用的临时开关
    assert "CAIRN_PI_NO_TOOLS" not in config.workers[0].env
    assert "CAIRN_PI_TOOLS" not in config.workers[0].env


def test_explore_early_plain_text_exit_uses_conclude_fallback(monkeypatch) -> None:
    config = make_config()
    intent = make_intent()
    project = make_project(intents=[intent])
    client = FakeClient(project)
    containers = FakeContainerManager()
    driver = FakeDriver()
    lease = FakeLease()
    results: Iterator[ProcessResult] = iter(
        [
            ProcessResult(0, "Need inspect files and keep working.", ""),
            ProcessResult(0, '{"accepted":true,"data":{"description":"confirmed fact"}}', ""),
        ]
    )

    monkeypatch.setattr(explore, "get_driver", lambda *_a, **_k: driver)
    monkeypatch.setattr(explore.HeartbeatLease, "for_intent", _lease_factory(lease))
    monkeypatch.setattr(explore, "_run_process", lambda *_args, **_kwargs: next(results))

    outcome = explore.run_explore_task(
        config,
        client,
        containers,
        project,
        "facts:\n- id: f001\n",
        intent,
        config.workers[0],
        TaskCancellation(),
    )

    assert outcome == "success"
    assert client.concluded == [("proj_001", "i001", "test-worker", "confirmed fact")]
    assert len(containers.writes) == 2
    assert "/explore_execute-" in containers.writes[0][1]
    assert "/explore_conclude-" in containers.writes[1][1]
    assert len(driver.execute_prompts) == 1
    assert len(driver.conclude_prompts) == 1
    assert lease.started and lease.stopped


def test_explore_terminal_json_survives_malformed_ledger_fence(monkeypatch) -> None:
    """Ledger 围栏未闭合时，任务仍应只凭终局 JSON 成功，不触发 conclude fallback。"""
    config = make_config()
    intent = make_intent()
    project = make_project(intents=[intent])
    client = FakeClient(project)
    containers = FakeContainerManager()
    driver = FakeDriver()
    lease = FakeLease()
    text = (
        "```ledger\n"
        '{"update_id": "u-bad", "ops": ['
        '{"op": "add_hypothesis", "hypothesis_id": "h1", "statement": "a claim"}]}'
        "\n"
        '{"accepted": true, "data": {"description": "confirmed fact"}}'
    )
    results: Iterator[ProcessResult] = iter([ProcessResult(0, text, "")])

    monkeypatch.setattr(explore, "get_driver", lambda *_a, **_k: driver)
    monkeypatch.setattr(explore.HeartbeatLease, "for_intent", _lease_factory(lease))
    monkeypatch.setattr(explore, "_run_process", lambda *_args, **_kwargs: next(results))

    outcome = explore.run_explore_task(
        config,
        client,
        containers,
        project,
        "facts:\n- id: f001\n",
        intent,
        config.workers[0],
        TaskCancellation(),
    )

    assert outcome == "success"
    assert client.concluded == [("proj_001", "i001", "test-worker", "confirmed fact")]
    assert driver.conclude_prompts == []
    assert lease.started and lease.stopped


def test_explore_healthcheck_failure_releases_claim(monkeypatch) -> None:
    config = make_config()
    config.runtime.worker_healthcheck = "startup_and_task"
    intent = make_intent()
    project = make_project(intents=[intent])
    client = FakeClient(project)
    containers = FakeContainerManager()
    lease = FakeLease()

    driver = FakeDriver()
    driver.health = HealthResult(ok=False, status=401, detail="unauthorized")
    monkeypatch.setattr(explore, "get_driver", lambda *_a, **_k: driver)
    monkeypatch.setattr(explore.HeartbeatLease, "for_intent", _lease_factory(lease))

    outcome = explore.run_explore_task(
        config,
        client,
        containers,
        project,
        "graph",
        intent,
        config.workers[0],
        TaskCancellation(),
    )

    assert outcome == "unhealthy"
    assert client.released == [("proj_001", "i001", "test-worker")]
    assert containers.writes == []


def test_bootstrap_success_concludes_fact_then_completes_project(monkeypatch) -> None:
    config = make_config()
    intent = make_intent()
    project = make_project(intents=[intent])
    client = FakeClient(project)
    containers = FakeContainerManager()
    driver = FakeDriver()
    lease = FakeLease()

    monkeypatch.setattr(bootstrap, "get_driver", lambda *_a, **_k: driver)
    monkeypatch.setattr(bootstrap.HeartbeatLease, "for_intent", _lease_factory(lease))
    monkeypatch.setattr(
        bootstrap,
        "run_worker_process",
        lambda *_args, **_kwargs: ProcessResult(
            0,
            '{"accepted":true,"data":{"fact":{"description":"solved"},'
            '"complete":{"description":"goal met"}}}',
            "",
        ),
    )

    outcome = bootstrap.run_bootstrap_task(
        config,
        client,
        containers,
        project,
        intent,
        config.workers[0],
        TaskCancellation(),
    )

    assert outcome == "success"
    assert client.concluded == [("proj_001", "i001", "test-worker", "solved")]
    assert client.completed == [("proj_001", ["f002"], "goal met", "test-worker")]
    assert lease.started and lease.stopped


def test_reason_complete_treats_inactive_project_as_success(monkeypatch) -> None:
    config = make_config()
    project = make_project()
    client = FakeClient(project)
    containers = FakeContainerManager()
    lease = FakeLease()

    def complete(*_args, **_kwargs) -> ApiResult:
        return ApiResult(403, text="inactive")

    client.complete = complete  # type: ignore[method-assign]
    monkeypatch.setattr(reason, "get_driver", lambda *_a, **_k: FakeDriver())
    monkeypatch.setattr(reason.HeartbeatLease, "for_reason", _lease_factory(lease))
    monkeypatch.setattr(
        reason,
        "run_worker_process",
        lambda *_args, **_kwargs: ProcessResult(
            0,
            '{"accepted":true,"data":{"complete":{"from":["f001"],"description":"done"}}}',
            "",
        ),
    )

    outcome = reason.run_reason_task(
        config,
        client,
        containers,
        project,
        "graph",
        config.workers[0],
        TaskCancellation(),
    )

    assert outcome == "success"
    assert client.released_reasons == [("proj_001", "test-worker")]


def test_reason_startup_only_mode_skips_task_healthcheck(monkeypatch) -> None:
    config = make_config()
    config.runtime.worker_healthcheck = "startup_only"
    project = make_project()
    client = FakeClient(project)
    containers = FakeContainerManager()
    lease = FakeLease()

    driver = FakeDriver()

    def _boom(*_a, **_k):
        raise AssertionError("task healthcheck should be skipped")

    driver.check_health = _boom  # type: ignore[method-assign]
    monkeypatch.setattr(reason, "get_driver", lambda *_a, **_k: driver)
    monkeypatch.setattr(reason.HeartbeatLease, "for_reason", _lease_factory(lease))
    monkeypatch.setattr(
        reason,
        "run_worker_process",
        lambda *_args, **_kwargs: ProcessResult(
            0,
            '{"accepted":true,"data":{"intents":[{"from":["f001"],"description":"next"}]}}',
            "",
        ),
    )

    outcome = reason.run_reason_task(
        config,
        client,
        containers,
        project,
        "graph",
        config.workers[0],
        TaskCancellation(),
    )

    assert outcome == "success"
    assert client.created_intents == [("proj_001", ["f001"], "next", "test-worker")]


def _run_explore_with_results(monkeypatch, results, *, driver=None, config=None):
    config = config or make_config()
    intent = make_intent()
    project = make_project(intents=[intent])
    client = FakeClient(project)
    containers = FakeContainerManager()
    driver = driver or FakeDriver()
    lease = FakeLease()

    monkeypatch.setattr(explore, "get_driver", lambda *_a, **_k: driver)
    monkeypatch.setattr(explore.HeartbeatLease, "for_intent", _lease_factory(lease))
    iterator = iter(results)
    monkeypatch.setattr(explore, "_run_process", lambda *_a, **_k: next(iterator))

    outcome = explore.run_explore_task(
        config,
        client,
        containers,
        project,
        "facts:\n- id: f001\n",
        intent,
        config.workers[0],
        TaskCancellation(),
    )
    return outcome, driver, client


def test_conclude_fallback_timeout_is_typed(monkeypatch) -> None:
    outcome, driver, _ = _run_explore_with_results(monkeypatch, [
        ProcessResult(124, "", "", timed_out=True),
        ProcessResult(124, "", "", timed_out=True),
        ProcessResult(124, "", "", timed_out=True),
    ])
    assert outcome == "failed:settlement_failure"
    assert len(driver.conclude_prompts) == 2


def test_conclude_fallback_parse_failure_is_contract_invalid(monkeypatch) -> None:
    outcome, driver, _ = _run_explore_with_results(monkeypatch, [
        ProcessResult(0, "not json", ""),
        ProcessResult(0, "not json", ""),
        ProcessResult(0, "not json", ""),
    ])
    assert outcome == "failed:settlement_failure"
    assert len(driver.conclude_prompts) == 2
    assert "Do not emit a ledger fence" in driver.conclude_prompts[1]


def test_conclude_fallback_truncation_is_typed(monkeypatch) -> None:
    driver = FakeDriver()
    driver.output_truncated = lambda *_args: True  # type: ignore[attr-defined]
    outcome, driver, _ = _run_explore_with_results(monkeypatch, [
        ProcessResult(0, "not json", ""),
        ProcessResult(0, "not json", ""),
        ProcessResult(0, '{"type":"session"}', ""),
    ], driver=driver)
    assert outcome == "failed:settlement_failure"
    assert len(driver.conclude_prompts) == 2


def test_conclude_fallback_budget_error_is_typed(monkeypatch) -> None:
    outcome, driver, _ = _run_explore_with_results(monkeypatch, [
        ProcessResult(124, "", "", timed_out=True),
        ProcessResult(1, "", "429 input_tokens"),
    ])
    assert outcome == "failed:settlement_failure"
    assert len(driver.conclude_prompts) == 1  # budget 不可重试


def test_conclude_fallback_unavailable_is_not_contract_invalid(monkeypatch) -> None:
    driver = FakeDriver()
    driver.supports_conclude = lambda: False  # type: ignore[method-assign]
    outcome, _, _ = _run_explore_with_results(monkeypatch, [
        ProcessResult(0, "not json", ""),
    ], driver=driver)
    assert outcome == "failed:settlement_unavailable"
    assert driver.conclude_prompts == []


def test_settlement_timeout_default_is_independent_30s() -> None:
    assert make_config().tasks.explore.settlement_timeout == 30


def test_137_without_timeout_is_not_upstream_timeout() -> None:
    from cairn.dispatcher.tasks.explore import _process_failure_class
    assert _process_failure_class(ProcessResult(137, "", "")) == "settlement_unavailable"


def test_137_with_timeout_is_upstream_timeout() -> None:
    from cairn.dispatcher.tasks.explore import _process_failure_class
    assert _process_failure_class(ProcessResult(137, "", "", timed_out=True)) == "upstream_timeout"


def test_retry_parses_second_independent_json_response(monkeypatch) -> None:
    outcome, driver, client = _run_explore_with_results(monkeypatch, [
        ProcessResult(0, "not json", ""),
        ProcessResult(0, "```ledger\n{\"update_id\":\"u1\",\"ops\":[", ""),
        ProcessResult(0, '{"accepted": true, "data": {"description": "second response"}}', ""),
    ])
    assert outcome == "success"
    assert client.concluded == [("proj_001", "i001", "test-worker", "second response")]
    assert len(driver.conclude_prompts) == 2
    assert "Do not emit a ledger fence" in driver.conclude_prompts[1]


def test_retry_does_not_open_a_second_ledger_channel(monkeypatch) -> None:
    calls: list[int] = []

    def _watch(*_args, **_kwargs):
        calls.append(1)
        return object()

    monkeypatch.setattr(explore, "start_watch", _watch)
    outcome, _, _ = _run_explore_with_results(monkeypatch, [
        ProcessResult(0, "not json", ""),
        ProcessResult(0, "not json", ""),
        ProcessResult(0, "not json", ""),
    ])
    assert outcome == "failed:settlement_failure"
    # execute + 第一次 settle 各一个 watch；第二次 JSON-only 不再开 Ledger 通道。
    assert len(calls) == 2


def test_settlement_retry_reuses_the_same_session(monkeypatch) -> None:
    driver = FakeDriver()
    sessions: list[str] = []
    original = driver.build_conclude

    def build(worker, prompt, session):
        sessions.append(session)
        return original(worker, prompt, session)

    driver.build_conclude = build  # type: ignore[method-assign]
    outcome, _, _ = _run_explore_with_results(monkeypatch, [
        ProcessResult(0, "not json", ""),
        ProcessResult(0, "not json", ""),
        ProcessResult(0, "not json", ""),
    ], driver=driver)
    assert outcome == "failed:settlement_failure"
    assert sessions == ["session-001", "session-001"]


def test_settlement_failure_is_recorded(monkeypatch, caplog) -> None:
    with caplog.at_level(logging.WARNING):
        outcome, _, _ = _run_explore_with_results(monkeypatch, [
            ProcessResult(0, "not json", ""),
            ProcessResult(0, "not json", ""),
            ProcessResult(0, "not json", ""),
        ])
    assert outcome == "failed:settlement_failure"
    assert any("settlement failure" in record.getMessage() for record in caplog.records)


class _AlreadyConcludedClient:
    def __init__(self, project, status: int, released: list[bool]) -> None:
        self.project = project
        self.status = status
        self.released = released

    def conclude(self, *_args, **_kwargs):
        return ApiResult(self.status, None, "Intent already concluded")

    def get_project(self, _project_id):
        return self.project

    def release(self, *_args, **_kwargs):
        self.released.append(True)
        return ApiResult(200, None, "")


def test_conclude_409_already_concluded_is_idempotent_success() -> None:
    intent = make_intent().model_copy(update={"to": "f009", "concluded_at": "2026-01-01T00:00:03Z"})
    project = make_project(intents=[intent]).model_copy(update={
        "facts": [*make_project().facts, Fact(id="f009", description="fact")]})
    released: list[bool] = []
    client = _AlreadyConcludedClient(project, 409, released)

    result = write_conclude_result_with_fact_id(
        client, "proj_001", "i001", "test-worker", "fact",
        source="test", phase_ms=1,
    )

    assert result.status == "success"
    assert result.fact_id == "f009"
    assert released == []


def test_conclude_409_missing_fact_is_not_idempotent_success() -> None:
    intent = make_intent().model_copy(update={"to": "f009", "concluded_at": "2026-01-01T00:00:03Z"})
    project = make_project(intents=[intent])  # 没有 f009
    released: list[bool] = []
    client = _AlreadyConcludedClient(project, 409, released)

    result = write_conclude_result_with_fact_id(
        client, "proj_001", "i001", "test-worker", "fact",
        source="test", phase_ms=1,
    )

    assert result.status == "failed"
    assert released == [True]


def test_conclude_409_claimed_by_other_worker_is_still_failure() -> None:
    intent = make_intent()
    project = make_project(intents=[intent])
    released: list[bool] = []
    client = _AlreadyConcludedClient(project, 409, released)

    result = write_conclude_result_with_fact_id(
        client, "proj_001", "i001", "test-worker", "fact",
        source="test", phase_ms=1,
    )

    assert result.status == "failed"
    assert result.fact_id is None
    assert released == [True]
