"""Scheduler Failure Circuit Breaker（w2-s42 修复阶段三）。

验收：
- 同一 Intent 连续 failure → 达到上限后不再 claim；
- 不同 failure class → 不同 retry policy（不重试/极少重试/格式重试/通用）；
- 成功一次 → 重置连续失败计数；
- worker 切换 → 不得绕过同一 Intent 的失败计数；
- explore/reason 调度键同样受熔断约束；
- 退避窗口内不派发。
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from cairn.dispatcher.models import RunningTask
from cairn.dispatcher.runtime.cancellation import TaskCancellation
from cairn.dispatcher.scheduler.failure_policy import (
    DEFAULT_RETRY_LIMITS,
    FailurePolicy,
    family_of,
    outcome_failure_class,
)
from cairn.dispatcher.scheduler.loop import DispatcherLoop
from cairn.server.models import Fact, ProjectSummary

from conftest import make_config, make_intent, make_project


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _loop() -> DispatcherLoop:
    loop = DispatcherLoop.__new__(DispatcherLoop)
    loop.config = make_config()
    loop.reason_checkpoints = {}
    loop.runtime_project_ids = set()
    loop.cleanup_futures = {}
    loop._cleanup_pending = set()
    loop._inactive_cleanup_done = {}
    loop.worker_unhealthy_until = {}
    loop.worker_rejected_until = {}
    loop.hard_budget_exhausted_projects = set()
    loop.failure_policy = FailurePolicy(clock=FakeClock())
    loop._log_state = {}
    loop.project_cursor = 0
    loop.futures = {}
    return loop


def _summary(project_id: str = "proj_001", status: str = "active") -> ProjectSummary:
    return ProjectSummary(
        id=project_id,
        title=project_id,
        status=status,
        bootstrap_enabled=True,
        created_at="2026-01-01T00:00:00Z",
        fact_count=2,
        intent_count=0,
        working_intent_count=0,
        unclaimed_intent_count=0,
        hint_count=0,
    )


def _reap(
    loop: DispatcherLoop,
    outcome: str,
    *,
    worker: str = "pi-001",
    intent_id: str | None = "i001",
    task_type: str = "bootstrap",
) -> dict:
    """喂一个已完成的 future 结局给 _reap_futures，返回策略事件字段。"""
    executor = ThreadPoolExecutor(max_workers=1)
    try:
        future = executor.submit(lambda: outcome)
        future.result()
        loop.futures = {
            future: RunningTask("proj_001", task_type, worker, None, intent_id=intent_id)
        }
        loop._reap_futures()
    finally:
        executor.shutdown(wait=False)
    key = ("proj_001", task_type, intent_id)
    circuits = loop.failure_policy.circuits.get(key, {})
    klass = outcome_failure_class(outcome) or "generic"
    return circuits[klass].last_event


class TestFailurePolicyMatrix:
    def test_family_of_classification(self) -> None:
        assert family_of("budget_exhausted") == "no_retry"
        assert family_of("price_contract_expired") == "no_retry"
        assert family_of("no_model_output") == "rare"
        assert family_of("upstream_timeout") == "rare"
        assert family_of("client_disconnected") == "rare"
        assert family_of("provider_error") == "rare"
        assert family_of("contract_invalid") == "format"
        assert family_of("output_truncated") == "no_retry"
        assert family_of("provider_auth_failed") == "no_retry"
        assert family_of("settlement_unavailable") == "no_retry"
        assert family_of("settlement_failure") == "no_retry"
        assert family_of(None) == "generic"
        assert family_of("something_new") == "generic"

    def test_outcome_failure_class_parsing(self) -> None:
        assert outcome_failure_class("failed:provider_error") == "provider_error"
        assert outcome_failure_class("failed") is None
        assert outcome_failure_class("success") is None
        assert outcome_failure_class("rejected") is None

    def test_retry_limits_have_explicit_defaults(self) -> None:
        assert DEFAULT_RETRY_LIMITS == {"no_retry": 0, "rare": 2, "format": 2, "generic": 3}

    def test_no_retry_class_opens_circuit_immediately(self) -> None:
        policy = FailurePolicy(clock=FakeClock())
        event = policy.record_failure(("p", "bootstrap", "i1"), "budget_exhausted", "pi-001")
        assert event["retry_count"] == 1
        assert event["retry_limit"] == 0
        assert event["circuit_opened"] is True
        assert event["terminal_reason"] == "circuit_open:budget_exhausted"

    def test_rare_class_opens_after_limit(self) -> None:
        policy = FailurePolicy(clock=FakeClock())
        key = ("p", "bootstrap", "i1")
        first = policy.record_failure(key, "no_model_output", "pi-001")
        assert first["circuit_opened"] is False
        assert first["retry_count"] == 1
        assert first["backoff"] > 0
        second = policy.record_failure(key, "no_model_output", "pi-001")
        assert second["retry_count"] == 2
        assert second["circuit_opened"] is False
        third = policy.record_failure(key, "no_model_output", "pi-001")
        assert third["retry_count"] == 3
        assert third["circuit_opened"] is True

    def test_success_resets_consecutive_count(self) -> None:
        policy = FailurePolicy(clock=FakeClock())
        key = ("p", "bootstrap", "i1")
        policy.record_failure(key, "provider_error", "pi-001")
        policy.record_failure(key, "provider_error", "pi-001")
        policy.record_success(key)
        assert policy.circuits.get(key) is None
        event = policy.record_failure(key, "provider_error", "pi-001")
        assert event["retry_count"] == 1, "成功后计数必须从头开始"

    def test_worker_switch_does_not_bypass_counter(self) -> None:
        policy = FailurePolicy(clock=FakeClock())
        key = ("p", "bootstrap", "i1")
        policy.record_failure(key, "provider_error", "pi-001")
        event = policy.record_failure(key, "provider_error", "pi-002")
        assert event["retry_count"] == 2, "换 worker 不得重置计数"
        assert event["worker_switch"] is True
        policy.record_failure(key, "provider_error", "pi-001")
        opened = policy.record_failure(key, "provider_error", "pi-002")
        assert opened["circuit_opened"] is True

    def test_backoff_window_blocks_then_clears(self) -> None:
        clock = FakeClock()
        policy = FailurePolicy(clock=clock)
        key = ("p", "bootstrap", "i1")
        policy.record_failure(key, "no_model_output", "pi-001")  # backoff 5s
        assert policy.in_backoff(key) is not None
        assert policy.blocked_circuit(key) is None, "未达上限不是熔断"
        clock.now += 5.1
        assert policy.in_backoff(key) is None

    def test_different_classes_track_independently(self) -> None:
        policy = FailurePolicy(clock=FakeClock())
        key = ("p", "bootstrap", "i1")
        policy.record_failure(key, "provider_error", "pi-001")
        policy.record_failure(key, "provider_error", "pi-001")
        event = policy.record_failure(key, "contract_invalid", "pi-001")
        assert event["retry_count"] == 1, "不同 failure class 独立计数"


class TestSchedulerCircuitIntegration:
    def _initial_project(self, intents=None):
        # initial 项目：恰好 origin+goal 两个 fact。
        project = make_project(intents=intents)
        project.facts = [f for f in project.facts if f.id in ("origin", "goal")]
        return project

    def test_consecutive_failures_stop_bootstrap_claim(self) -> None:
        loop = _loop()
        project = self._initial_project(intents=[make_intent()])
        project.intents[0].worker = None
        project.intents[0].description = "bootstrap"
        project.intents[0].creator = "dispatcher.bootstrap"
        project.intents[0].from_ = ["origin"]
        # no_model_output 限 2：失败 3 次后熔断打开。
        for worker in ("pi-001", "pi-002", "pi-001"):
            _reap(loop, "failed:no_model_output", worker=worker)

        loop.container_manager = type(
            "Containers", (), {"container_name": lambda _self, project_id: project_id}
        )()
        calls: list[str] = []

        def _no_dispatch(*_a, **_k):
            calls.append("dispatch")
            return False

        loop._dispatch_bootstrap = _no_dispatch
        loop.client = type(
            "Client",
            (),
            {
                "get_project": lambda _self, _p: project,
                "heartbeat": lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("claim attempted")),
                "update_project_status": lambda *_a, **_k: None,
            },
        )()
        assert loop._try_dispatch_project(_summary()) is False
        assert calls == [], "熔断打开后不得再 claim bootstrap"

    def test_below_limit_still_dispatches_after_backoff(self) -> None:
        loop = _loop()
        project = self._initial_project(intents=[make_intent()])
        project.intents[0].worker = None
        project.intents[0].description = "bootstrap"
        project.intents[0].creator = "dispatcher.bootstrap"
        project.intents[0].from_ = ["origin"]
        _reap(loop, "failed:no_model_output")  # 1/2，退避 5s

        loop.container_manager = type(
            "Containers", (), {"container_name": lambda _self, project_id: project_id}
        )()
        dispatched: list[tuple] = []
        loop._dispatch_bootstrap = lambda project, intent: dispatched.append((project, intent)) or True
        loop.client = type("Client", (), {"get_project": lambda _self, _p: project})()

        # 退避窗口内不派发。
        assert loop._try_dispatch_project(_summary()) is False
        assert dispatched == []
        # 退避窗口过后恢复派发。
        loop.failure_policy.clock.now += 5.1
        assert loop._try_dispatch_project(_summary()) is True
        assert dispatched, "未达上限且退避已过时应正常派发"

    def test_blocked_explore_intent_filtered_others_dispatchable(self) -> None:
        from cairn.dispatcher.models import ReasonCheckpoint

        loop = _loop()
        project = make_project(intents=[make_intent("i001"), make_intent("i002")])
        for intent in project.intents:
            intent.worker = None
            intent.creator = "reasoner"
        project.facts.append(Fact(id="f002", description="new"))
        # i002 熔断（3 次 provider_error）。
        for _ in range(3):
            _reap(loop, "failed:provider_error", intent_id="i002")
        # reason checkpoint 与当前图一致 → 不触发 reason，进入 explore 分支。
        loop.reason_checkpoints["proj_001"] = ReasonCheckpoint(
            fact_count=4, hint_count=1, open_intent_count=2,
        )
        loop.container_manager = type(
            "Containers", (), {"container_name": lambda _self, project_id: project_id}
        )()
        chosen: list[str] = []
        loop._dispatch_explore = lambda _project, _graph, intent: chosen.append(intent.id) or True
        loop.client = type("Client", (), {"get_project": lambda _self, _p: project, "export_project": lambda _s, _p: "yaml"})()
        assert loop._try_dispatch_project(_summary()) is True
        assert chosen == ["i001"], "被熔断的 intent 不得被选中，其他 intent 正常派发"

    def test_settlement_failure_blocks_same_phase_reclaim(self) -> None:
        loop = _loop()
        project = make_project(intents=[make_intent("i001")])
        project.intents[0].worker = None
        _reap(loop, "failed:settlement_failure", intent_id="i001", task_type="explore")
        assert loop._claimable_explore_intents(project) == []
        assert loop._circuit_blocked(("proj_001", "explore", "i001")) is not None

    def test_reason_circuit_blocks_reason_dispatch(self) -> None:
        loop = _loop()
        project = self._initial_project()
        # reason 键：(project, "reason", None)；generic 限 3。
        for _ in range(4):
            _reap(loop, "failed", intent_id=None, task_type="reason")
        loop.container_manager = type(
            "Containers", (), {"container_name": lambda _self, project_id: project_id}
        )()
        loop._dispatch_reason = lambda *_a: (_ for _ in ()).throw(AssertionError("reason dispatch attempted"))
        # bootstrap_enabled=False → initial reason path。
        project.project.bootstrap_enabled = False
        loop.client = type(
            "Client",
            (),
            {
                "get_project": lambda _self, _p: project,
                "update_project_status": lambda *_a, **_k: None,
            },
        )()
        assert loop._try_dispatch_project(_summary()) is False

    def test_budget_exhausted_still_hard_stops_project(self) -> None:
        loop = _loop()
        _reap(loop, "failed:budget_exhausted")
        assert "proj_001" in loop.hard_budget_exhausted_projects
        loop.container_manager = type(
            "Containers", (), {"container_name": lambda _self, project_id: project_id}
        )()
        loop.client = type(
            "Client", (), {"get_project": lambda *_a: (_ for _ in ()).throw(AssertionError("polled after exhaustion"))}
        )()
        assert loop._try_dispatch_project(_summary()) is False

    def test_permanent_stall_stops_when_nothing_can_resume(self) -> None:
        """全部剩余任务永久熔断且没有活跃 Worker 时，把项目标为 stopped。"""
        from cairn.dispatcher.models import RunningTask

        loop = _loop()
        project = make_project(intents=[])
        for _ in range(4):
            _reap(loop, "failed", intent_id=None, task_type="reason")
        stopped: list[str] = []
        loop.container_manager = type(
            "Containers", (), {"container_name": lambda _self, project_id: project_id}
        )()
        loop._dispatch_reason = lambda *_a: (_ for _ in ()).throw(AssertionError("reason dispatch attempted"))
        loop.client = type(
            "Client",
            (),
            {
                "get_project": lambda _self, _p: project,
                "update_project_status": lambda _self, _project_id, status: stopped.append(status),
            },
        )()
        loop.futures[object()] = RunningTask("proj_001", "reason", "pi-002", None, intent_id=None)
        assert loop._try_dispatch_project(_summary()) is False
        assert stopped == [], "仍有 Worker 在执行时不得结束"
        loop.futures.clear()
        assert loop._try_dispatch_project(_summary()) is False
        assert stopped == ["stopped"]

    def test_reason_circuit_still_dispatches_other_explore(self) -> None:
        """reason 已永久熔断时，其他尚未熔断的 explore 继续执行，项目不结束。"""
        from cairn.dispatcher.models import ReasonCheckpoint

        loop = _loop()
        project = make_project(intents=[make_intent("i001")])
        project.intents[0].worker = None
        for _ in range(4):
            _reap(loop, "failed", intent_id=None, task_type="reason")
        loop.reason_checkpoints["proj_001"] = ReasonCheckpoint(
            fact_count=2, hint_count=1, open_intent_count=1,
        )
        stopped: list[str] = []
        chosen: list[str] = []
        loop.container_manager = type(
            "Containers", (), {"container_name": lambda _self, project_id: project_id}
        )()
        loop._dispatch_reason = lambda *_a: (_ for _ in ()).throw(AssertionError("reason dispatch attempted"))
        loop._dispatch_explore = lambda _project, _graph, intent: chosen.append(intent.id) or True
        loop.client = type(
            "Client",
            (),
            {
                "get_project": lambda _self, _p: project,
                "export_project": lambda _self, _p: "yaml",
                "update_project_status": lambda _self, _project_id, status: stopped.append(status),
            },
        )()
        assert loop._try_dispatch_project(_summary()) is True
        assert chosen == ["i001"]
        assert stopped == []

    def test_backoff_keeps_the_project_waiting(self) -> None:
        """未达熔断上限、仍在退避窗口内时继续等待，退避结束后恢复派发。"""
        loop = _loop()
        project = make_project(intents=[])
        _reap(loop, "failed", intent_id=None, task_type="reason")
        stopped: list[str] = []
        dispatched: list[str] = []
        loop.container_manager = type(
            "Containers", (), {"container_name": lambda _self, project_id: project_id}
        )()
        loop._dispatch_reason = lambda _project, _graph, trigger: dispatched.append(trigger) or True
        loop.client = type(
            "Client",
            (),
            {
                "get_project": lambda _self, _p: project,
                "export_project": lambda _self, _p: "yaml",
                "update_project_status": lambda _self, _project_id, status: stopped.append(status),
            },
        )()
        assert loop._try_dispatch_project(_summary()) is False
        assert dispatched == []
        assert stopped == []
        loop.failure_policy.clock.now += 2.1
        assert loop._try_dispatch_project(_summary()) is True
        assert dispatched == ["initial"]
        assert stopped == []
