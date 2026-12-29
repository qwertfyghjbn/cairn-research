"""一条脚本化模型输出驱动的调度循环。

Bootstrap、Reason、Explore、Conclude、台账、PhaseGate 和 Planner 走现有任务入口。
进程不启动真实 pi，只记录它已经组装好的 argv，并回放预先写好的模型文本。
"""

from __future__ import annotations

import importlib.util
import json
import sys
import time
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from cairn.dispatcher.config import DispatchConfig
from cairn.dispatcher.ledger.prompt import render_planner_section
from cairn.dispatcher.runtime.process import ProcessResult
from cairn.dispatcher.scheduler.loop import DispatcherLoop
from cairn.dispatcher.scheduler.failure_policy import FailurePolicy
from cairn.server import db
from cairn.server.app import app


def _sibling(module_name: str):
    path = Path(__file__).with_name(module_name + ".py")
    spec = importlib.util.spec_from_file_location(module_name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


_pi_stdout = _sibling("test_ledger_runtime_integration")._pi_stdout
_InProcessClient = _sibling("test_mock_end_to_end").InProcessClient


class InProcessClient(_InProcessClient):
    """补上正式客户端会带的阶段号。服务端用它判断这次领取是否属于当前阶段。"""

    def heartbeat(self, project_id: str, intent_id: str, worker: str):
        from cairn.dispatcher.collaboration.phase import project_gate

        payload = {"worker": worker}
        gate = project_gate(project_id)
        if gate is not None:
            payload["phase_epoch"] = gate.epoch
        return self._post(f"/projects/{project_id}/intents/{intent_id}/heartbeat", payload)

    def create_intent(self, project_id: str, from_ids: list[str], description: str, creator: str, source_next: str | None = None):
        payload = {"from": from_ids, "description": description, "creator": creator, "worker": None}
        if source_next:
            payload["source_next"] = source_next
        return self._post(f"/projects/{project_id}/intents", payload)

_REPO = Path(__file__).resolve().parents[2]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))

from experiments.runner import manifest, prompt_record  # noqa: E402
from experiments.tests.test_prompt_identity import IDENTITY, RUNTIME, short_spec  # noqa: E402

RECHECK_SENTENCE = "This turn emits one ledger fence with the hypothesis judgment and set_next_experiment."


@pytest.fixture
def http_client(tmp_path, monkeypatch) -> TestClient:
    monkeypatch.setattr(db, "_db_path", None)
    db.configure(tmp_path / "cairn.db")
    with TestClient(app) as client:
        yield client


class ScriptedProcess:
    def __init__(self, stdout: str, on_stdout) -> None:
        self._stdout = stdout
        self._on_stdout = on_stdout
        self._cancel_reason = None

    def start(self) -> None:
        if self._on_stdout is not None and self._stdout:
            self._on_stdout(self._stdout)

    def communicate(self, timeout: float | None) -> ProcessResult:
        return ProcessResult(0, self._stdout, "", False, self._cancel_reason is not None, self._cancel_reason)

    def kill(self) -> None:
        return None

    def cancel(self, reason: str) -> None:
        self._cancel_reason = reason
        self.kill()


class ScriptedContainers:
    """记录现有 PiDriver 组装的 argv，并按提示内容回放模型文本。"""

    def __init__(self, ledger_path: Path) -> None:
        self.ledger_path = ledger_path
        self.calls: list[dict] = []
        self._reason_calls = 0
        self._explore_calls = 0
        self.writes: list[tuple[str, str, str]] = []

    def close(self) -> None:
        return None

    def container_name(self, project_id: str) -> str:
        return f"scripted-{project_id}"

    def ensure_running(self, project_id: str) -> str:
        return self.container_name(project_id)

    def needs_completed_cleanup(self, _project_id: str) -> bool:
        return False

    def needs_stopped_cleanup(self, _project_id: str) -> bool:
        return False

    def managed_container_names(self) -> list[str]:
        return []

    def write_text_file(self, container_name: str, path: str, content: str) -> None:
        self.writes.append((container_name, path, content))

    def build_exec_process(self, _container_name, _env, argv, timeout_seconds=None, kill_after_seconds=5, on_stdout=None):
        assert timeout_seconds is not None
        assert kill_after_seconds == 5
        prompt = argv[argv.index("-p") + 1]
        kind = self._kind(prompt)
        self.calls.append({"kind": kind, "argv": list(argv), "prompt": prompt})
        return ScriptedProcess(self._stdout(kind, prompt), on_stdout)

    def _kind(self, prompt: str) -> str:
        if "This turn classifies" in prompt:
            return "planner"
        if "Return exactly two things" in prompt:
            return "explore_conclude"
        if "This is the conclude phase" in prompt and "context bundle" in prompt:
            return "bootstrap_conclude"
        if "Whether the current facts already satisfy Goal" in prompt:
            self._reason_calls += 1
            return "reason_budget" if self._reason_calls == 3 else "reason"
        if "Current Intent" in prompt:
            self._explore_calls += 1
            return "explore_conclude_trigger" if self._explore_calls == 1 else "explore_fact"
        if "Only return the following after you have confirmed that Goal" in prompt:
            return "bootstrap"
        raise AssertionError(prompt[:240])

    def _stdout(self, kind: str, prompt: str) -> str:
        if kind == "bootstrap":
            return _pi_stdout("still reading the origin")
        if kind == "bootstrap_conclude":
            return _pi_stdout('{"accepted": true, "data": {"fact": {"description": "the service answers"}}}' )
        if kind == "reason":
            fact_id = _latest_fact_id(self.writes)
            payload = {"accepted": True, "data": {"intents": [{"from": [fact_id], "description": "read the service banner"}]}}
            return _pi_stdout(json.dumps(payload))
        if kind == "explore_conclude_trigger":
            return _pi_stdout("the banner is still being read")
        if kind == "explore_conclude":
            body = '{"accepted": true, "data": {"description": "the banner text is fixed"}}'
            fence = _fence({
                "update_id": "conclude-a1",
                "ops": [
                    {
                        "op": "add_hypothesis",
                        "hypothesis_id": "h1",
                        "statement": "the banner names the service",
                        "next_discriminating_experiment": "read the first banner",
                    },
                    {
                        "op": "register_attempt",
                        "hypothesis_id": "h1",
                        "attempt_id": "a1",
                        "method": "read banner",
                        "status": "SUCCESS",
                        "result": "banner text is fixed",
                        "evidence": ["banner.txt"],
                    },
                ],
            })
            return _pi_stdout(body + "\n" + fence)
        if kind == "planner":
            return _pi_stdout(_planner_fence(self.ledger_path))
        if kind == "explore_fact":
            return _pi_stdout('{"accepted": true, "data": {"description": "the second banner differs"}}')
        message = {"role": "assistant", "content": [], "stopReason": "error", "errorMessage": "429 input_tokens"}
        return "\n".join([
            json.dumps({"type": "session", "id": "sess-budget", "version": 3}),
            json.dumps({"type": "message_end", "message": message}),
            json.dumps({"type": "agent_end", "messages": [message]}),
        ]) + "\n"


def _fence(payload: dict) -> str:
    return "```ledger\n" + json.dumps(payload) + "\n```"


def _latest_fact_id(writes: list[tuple[str, str, str]]) -> str:
    graph = ""
    for _container, path, content in reversed(writes):
        if path.endswith("graph.yaml"):
            graph = content
            break
    found = []
    for line in graph.splitlines():
        text = line.strip().strip("-").strip()
        if text.startswith("id:"):
            found.append(text.split(":", 1)[1].strip().strip("'\""))
    usable = [item for item in found if item not in {"origin", "goal"}]
    if not usable:
        raise AssertionError(f"reason graph has no fact id: {graph[:400]}")
    return usable[-1]


def _planner_fence(path: Path) -> str:
    document = json.loads(path.read_text(encoding="utf-8"))
    obligation = next(row for row in document["obligations"].values() if row.get("status") == "open")
    hypothesis_id = next(iter(document["hypotheses"]))
    hypothesis = document["hypotheses"][hypothesis_id]
    ops = [{
        "op": "set_next_experiment",
        "hypothesis_id": hypothesis_id,
        "observed_replace_revision": hypothesis["replace_revision"],
        "next_discriminating_experiment": "read the second banner",
    }]
    for target in obligation["targets"]:
        if target.get("state") != "pending":
            continue
        ref = target["ref"]
        if "/next@" in ref:
            classification = "replace_next"
        else:
            classification = "unaffected"
        ops.append({
            "op": "classify_target",
            "closure_id": obligation["closure_id"],
            "ref": ref,
            "classification": classification,
        })
    return _fence({"update_id": "c1-classify", "ops": ops})


def _loop(config: DispatchConfig, client: InProcessClient, containers: ScriptedContainers) -> DispatcherLoop:
    loop = DispatcherLoop.__new__(DispatcherLoop)
    loop.config = config
    loop.client = client
    loop.container_manager = containers
    from concurrent.futures import ThreadPoolExecutor

    loop.executor = ThreadPoolExecutor(max_workers=config.runtime.max_workers)
    loop.cleanup_executor = ThreadPoolExecutor(max_workers=1)
    loop.futures = {}
    loop.cleanup_futures = {}
    loop.reason_checkpoints = {}
    loop.runtime_project_ids = set()
    loop.worker_unhealthy_until = {}
    loop.worker_rejected_until = {}
    loop.hard_budget_exhausted_projects = set()
    loop.failure_policy = FailurePolicy()
    loop._log_state = {}
    loop._cleanup_pending = set()
    loop._inactive_cleanup_done = {}
    loop.project_cursor = 0
    loop.ledger_shadow_records = []
    loop._ledger_shadow_seen = {}
    loop.review_batches = {}
    loop.phase_gates = {}
    loop.phase_signals = {}
    loop.phase_baselines = {}
    loop.planning_decisions = {}
    loop.advice_events = {}
    loop._last_ledger_document = {}
    loop._ledger_revision = {}
    loop._settings_checked = True
    loop._startup_healthchecks_checked = True
    return loop


def _config(ledger_path: Path, prompt_group: str) -> DispatchConfig:
    return DispatchConfig.model_validate({
        "server": "in-process",
        "runtime": {
            "interval": 30,
            "max_workers": 1,
            "max_running_projects": 1,
            "max_project_workers": 1,
            "healthcheck_timeout": 2,
            "worker_healthcheck": "disabled",
            "prompt_group": prompt_group,
            "hypothesis_ledger": {"task": "t", "path": str(ledger_path), "v4lite_gate": "enforce"},
        },
        "tasks": {
            "bootstrap": {"timeout": 2, "conclude_timeout": 2},
            "reason": {"timeout": 2, "max_intents": 1},
            "explore": {"timeout": 2, "conclude_timeout": 2},
        },
        "container": {"image": "unused", "network_mode": "host", "completed_action": "stop"},
        "workers": [{
            "name": "pi-001",
            "type": "pi",
            "task_types": ["bootstrap", "reason", "explore"],
            "max_running": 1,
            "priority": 0,
            "env": {
                "PI_MODEL": "scripted",
                "PI_BASE_URL": "http://127.0.0.1:9/v1",
                "PI_API_KEY": "scripted",
                "PI_PROVIDER_API": "openai-completions",
            },
        }],
    })


def _tick(loop: DispatcherLoop) -> list[str]:
    loop._reap_futures()
    summaries = loop.client.list_projects()
    loop._initialize_reason_checkpoints(summaries)
    loop._refresh_runtime_projects(summaries)
    loop._cancel_inactive_tasks(summaries)
    loop._queue_container_cleanups(summaries)
    loop._dispatch_available(summaries)
    if not loop.futures:
        return []
    outcomes = [future.result(timeout=5) for future in list(loop.futures)]
    loop._reap_futures()
    return outcomes


def test_scripted_round_connects_bootstrap_through_budget_stop(http_client: TestClient, tmp_path: Path) -> None:
    spec = short_spec()
    recorded = prompt_record(spec)
    assert recorded["prompt_group"] == "round5-shortjson"
    assert manifest(spec, IDENTITY, RUNTIME, "run-connected", "t0", "t1", False)["prompts"] == recorded

    ledger_path = tmp_path / "hypothesis-ledger.json"
    containers = ScriptedContainers(ledger_path)
    loop = _loop(_config(ledger_path, recorded["prompt_group"]), InProcessClient(http_client), containers)
    response = http_client.post("/projects", json={"title": "connected", "origin": "start", "goal": "finish"})
    assert response.status_code == 201
    project_id = response.json()["project"]["id"]

    try:
        outcomes: list[str] = []
        for _ in range(8):
            outcomes.extend(_tick(loop))
            if project_id in loop.hard_budget_exhausted_projects:
                break
        else:
            raise AssertionError(f"budget stop did not arrive; outcomes={outcomes} kinds={[row['kind'] for row in containers.calls]}")

        started = time.perf_counter()
        assert _tick(loop) == []
        assert _tick(loop) == []
        assert time.perf_counter() - started < 1
        assert not loop.futures
    finally:
        loop.close()

    kinds = [row["kind"] for row in containers.calls]
    assert kinds == [
        "bootstrap", "bootstrap_conclude",
        "reason",
        "explore_conclude_trigger", "explore_conclude",
        "planner", "reason",
        "explore_fact",
        "reason_budget",
    ]
    assert outcomes == ["success", "success", "success", "success", "success", "failed:budget_exhausted"]

    for row in containers.calls:
        prompt = row["prompt"]
        assert RECHECK_SENTENCE not in prompt
        assert "add_dependency" not in prompt
        if row["kind"] in {"reason", "reason_budget", "planner"}:
            assert "--no-tools" in row["argv"]
            assert "-e" not in row["argv"]
        if row["kind"] in {"bootstrap", "explore_conclude_trigger", "explore_fact"}:
            assert "--no-tools" not in row["argv"]
            assert "--tools" in row["argv"]

    planner = next(row for row in containers.calls if row["kind"] == "planner")
    assert "This turn classifies every Pending ref" in planner["prompt"]
    conclude = next(row for row in containers.calls if row["kind"] == "explore_conclude")
    assert "Return exactly two things" in conclude["prompt"]
    assert "attempts per block" in conclude["prompt"]

    document = json.loads(ledger_path.read_text(encoding="utf-8"))
    hypothesis = next(iter(document["hypotheses"].values()))
    attempt = next(iter(hypothesis["attempts"].values()))
    assert attempt["status"] == "SUCCESS"
    assert attempt["result"] == "banner text is fixed"
    assert len(hypothesis["attempts"]) == 1
    obligation = next(iter(document["obligations"].values()))
    assert obligation["status"] == "complete"
    assert hypothesis["next_discriminating_experiment"] == "read the second banner"
    assert "dependencies" not in document
    assert "add_dependency" not in json.dumps(document)
    free = render_planner_section(document, path=str(ledger_path))
    assert "No open closure. An empty ledger reply is allowed." in free
    assert "This turn classifies every Pending ref" not in free
    assert RECHECK_SENTENCE not in free

    project = InProcessClient(http_client).get_project(project_id)
    descriptions = [fact.description for fact in project.facts]
    assert "the service answers" in descriptions
    assert "the banner text is fixed" in descriptions
    assert "the second banner differs" in descriptions

    from cairn.dispatcher.prompting import resolve_prompt_file
    import hashlib

    for name, digest in recorded["hashes"].items():
        path, source = resolve_prompt_file(recorded["prompt_group"], name)
        assert digest == hashlib.sha256(path.read_bytes()).hexdigest()
        assert recorded["template_sources"][name] == source
    assert recorded["template_sources"]["explore_conclude.md"] == "round5-shortjson"
    assert recorded["template_sources"]["bootstrap.md"] == "round5-ledger"
    assert recorded["rendered_requests"] == "artifacts/proxy/*-request.json"
