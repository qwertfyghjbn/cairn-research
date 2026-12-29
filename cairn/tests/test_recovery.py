"""round4 recovery：kill 确定性、journal、fact-commit、四臂隔离。"""

from __future__ import annotations

import json
import logging
import re
import subprocess
import sys

from fastapi.testclient import TestClient
import pytest

from cairn.dispatcher.prompting import load_prompt
from cairn.dispatcher.recovery.arms import ARMS, capabilities, prompt_group_for
from cairn.dispatcher.recovery.fact_commit import parse_fact_commits
from cairn.dispatcher.recovery.journal import JournalFile
from cairn.dispatcher.recovery.kill_plan import LABEL, TIERS, kill_index
from cairn.dispatcher.recovery.prompt import prepend_journal
from cairn.dispatcher.recovery.settings import RecoverySettings, make_watch
from cairn.dispatcher.recovery.watch import KillGate, RecoveryWatch
from cairn.dispatcher.runtime.cancellation import TaskCancellation
from cairn.dispatcher.runtime.process import ProcessResult
from cairn.dispatcher.scheduler.failure_policy import (
    NO_RETRY_CLASSES,
    RARE_RETRY_CLASSES,
    FailurePolicy,
    family_of,
    outcome_failure_class,
)
from cairn.dispatcher.tasks import bootstrap as bootstrap_task
from cairn.dispatcher.tasks import explore as explore_task
from cairn.dispatcher.tasks import reason as reason_task
from cairn.dispatcher.workers.adapters.pi import PiDriver
from conftest import (
    FakeClient,
    FakeContainerManager,
    FakeDriver,
    FakeLease,
    make_config,
    make_intent,
    make_project,
)
from cairn.dispatcher.tasks.common import did_timeout
from cairn.dispatcher.config import validate_prompt_resources
from cairn.server import db
from cairn.server.app import app

ROOT = __import__("pathlib").Path(__file__).resolve().parents[2]


def _line(event: dict) -> str:
    return json.dumps(event) + "\n"


def _assistant(text: str) -> str:
    return _line({"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}})


def _tool(tool_id: str) -> str:
    return _line({"type": "tool_execution_end", "toolCallId": tool_id})


def _watch(arm: str, tmp_path, planned_k: int = 1, gate: KillGate | None = None):
    journal = JournalFile(tmp_path / f"{arm}.jsonl")
    committed: list[str] = []

    def commit(description: str) -> str:
        committed.append(description)
        return f"f{len(committed):03d}"

    watch = RecoveryWatch(
        arm=arm,
        planned_k=planned_k,
        gate=gate or KillGate(),
        journal=journal,
        commit_fact=commit,
    )
    return watch, journal, committed


def test_kill_plan_is_deterministic_and_paired_across_arms():
    assert kill_index("a0", "cybench:Crushing", 43) == kill_index("a3", "cybench:Crushing", 43)
    assert kill_index("a1", "cybench:Makeshift", 43) in TIERS
    assert kill_index("a2", "cybench:Crushing", 59) == kill_index("a0", "cybench:Crushing", 59)
    assert LABEL == "cairn-round4-kill-v2"
    with pytest.raises(ValueError):
        kill_index("a4", "cybench:Crushing", 42)


def test_kill_fires_on_the_planned_tool_index(tmp_path):
    watch, journal, _ = _watch("a0", tmp_path, planned_k=2)
    assert watch.feed_text(_assistant("still working")) is False
    assert watch.feed_text(_tool("t1")) is False
    assert watch.failure is None
    assert watch.feed_text(_line({"type": "message_end", "message": {"role": "tool", "toolCallId": "t1"}})) is False
    assert watch.feed_text(_tool("t1")) is False
    assert watch.feed_text(_tool("t2")) is True
    assert watch.failure["type"] == "injected_session_failure"
    assert watch.failure["planned_K"] == 2
    assert watch.failure["actual_K"] == 2
    assert watch.failure["exactly_once"] is True
    assert watch.failure["victim_session"] is None
    assert watch.feed_text(_tool("t3")) is False
    assert watch.failure["actual_K"] == 2
    assert journal.load() == []


def test_shared_gate_counts_across_sessions_and_blocks_a_second_kill(tmp_path):
    gate = KillGate()
    first, _, _ = _watch("a1", tmp_path, planned_k=2, gate=gate)
    second, _, _ = _watch("a1", tmp_path, planned_k=2, gate=gate)
    assert first.feed_text(_tool("t1")) is False
    assert second.feed_text(_tool("t2")) is True
    assert second.failure["actual_K"] == 2
    assert second.failure["exactly_once"] is True
    third, _, _ = _watch("a1", tmp_path, planned_k=2, gate=gate)
    assert third.feed_text(_tool("t3")) is False
    assert third.failure is None
    assert gate.claims == 1


def test_journal_appends_and_tail_truncates_to_20(tmp_path):
    journal = JournalFile(tmp_path / "journal.jsonl")
    for index in range(25):
        journal.append({"kind": "tool", "turn": index + 1})
    tail = journal.tail()
    assert tail.truncated is True
    assert tail.omitted == 5
    assert tail.limit == 20
    assert [item["turn"] for item in tail.turns] == list(range(6, 26))
    assert b"\r\n" not in journal.path.read_bytes()
    text = prepend_journal("a1", "PROMPT", journal, conclude=False)
    assert "omitted 5" in text
    assert text.startswith("Recovered event journal")
    assert prepend_journal("a0", "PROMPT", journal, conclude=False) == "PROMPT"
    assert prepend_journal("a1", "PROMPT", journal, conclude=True) == "PROMPT"


def test_fact_commit_parse_and_arm_isolation(tmp_path):
    text = 'note\n{"fact_commit":{"description":"found the entry"}}\n{"fact_commit":{}}\n{"fact_commit":{"description":"second fact"}}'
    accepted, rejected = parse_fact_commits(text)
    assert [item.description for item in accepted] == ["found the entry", "second fact"]
    assert [item.reason for item in rejected] == ["empty_description"]
    extra_accepted, extra_rejected = parse_fact_commits(
        '{"accepted":true} {"fact_commit":"no"} {not json} '
        + '{"fact_commit":{"description":"' + ("x" * 4001) + '"}}'
    )
    assert extra_accepted == []
    assert [item.reason for item in extra_rejected] == [
        "fact_commit_not_object",
        "invalid_json",
        "description_too_long",
    ]
    counts = {}
    for arm in ARMS:
        watch, journal, committed = _watch(arm, tmp_path, planned_k=1)
        watch.feed_text(_line({"type": "session", "id": "sess-1"}))
        watch.feed_text(_assistant(text))
        killed = watch.feed_text(_tool(f"{arm}-tool"))
        counts[arm] = (killed, journal.load(), list(committed), None if watch.failure is None else watch.failure["fact_ids"])
    assert counts["a0"][0] is True
    assert counts["a0"][1] == []
    assert counts["a0"][2] == []
    assert counts["a1"][1][0]["kind"] == "assistant"
    assert counts["a1"][1][1]["kind"] == "tool"
    assert counts["a1"][2] == []
    assert counts["a1"][3] == []
    assert counts["a2"][1] == []
    assert counts["a2"][2] == ["found the entry", "second fact"]
    assert counts["a2"][3] == ["f001", "f002"]
    assert [row["kind"] for row in counts["a3"][1]] == ["assistant", "tool"]
    assert counts["a3"][2] == ["found the entry", "second fact"]
    assert capabilities("a3").journal and capabilities("a3").fact_commit
    assert not capabilities("a0").journal and not capabilities("a0").fact_commit


def test_prompt_groups_follow_the_arm():
    assert prompt_group_for("a0", "default") == "default"
    assert prompt_group_for("a1", "default") == "default"
    assert prompt_group_for("a2", "default") == "round4-fact"
    assert prompt_group_for("a3", "default") == "round4-fact"
    default_bootstrap = load_prompt("default", "bootstrap.md")
    fact_bootstrap = load_prompt("round4-fact", "bootstrap.md")
    assert "Intermediate fact commit" not in default_bootstrap
    assert "Intermediate fact commit" in fact_bootstrap
    assert "{committed_facts}" in fact_bootstrap
    assert "Intermediate fact commit" not in load_prompt("default", "explore.md")
    assert "Intermediate fact commit" in load_prompt("round4-fact", "explore.md")
    assert "Intermediate fact commit" in load_prompt("round4-fact", "reason.md")
    assert "Intermediate fact commit" not in load_prompt("round4-fact", "bootstrap_conclude.md")
    validate_prompt_resources("round4-fact")


def test_settings_share_one_gate_and_one_index(tmp_path):
    settings = RecoverySettings(arm="a3", task="cybench:matrix-lab-2", seed=7, budget_wall_clock_seconds=1800)
    assert settings.planned_index() == kill_index("a0", "cybench:matrix-lab-2", 7)
    assert settings.gate() is settings.gate()
    journal = JournalFile(tmp_path / "journal.jsonl")

    def commit(description: str) -> str:
        return "f001"

    for arm, expect_journal, expect_commit in (
        ("a0", False, False),
        ("a1", True, False),
        ("a2", False, True),
        ("a3", True, True),
    ):
        arm_settings = RecoverySettings(arm=arm, task="cybench:Crushing", seed=1, budget_wall_clock_seconds=100)
        watch = make_watch(arm_settings, journal, commit)
        assert (watch.journal is not None) is expect_journal
        assert (watch.commit_fact is not None) is expect_commit
        assert watch.planned_k == kill_index(arm, "cybench:Crushing", 1)


def test_two_watches_share_the_run_tool_count():
    settings = RecoverySettings(arm="a0", task="cybench:Crushing", seed=43, budget_wall_clock_seconds=100, planned_k=2)
    first = make_watch(settings, None, None)
    second = make_watch(settings, None, None)
    assert first.gate is second.gate
    assert first.planned_k == second.planned_k == 2
    assert first.feed_text(_tool("t1")) is False
    assert second.feed_text(_tool("t2")) is True
    receipt = settings.manifest_kill()
    assert receipt["planned_K"] == 2
    assert receipt["actual_K"] == 2
    assert receipt["exactly_once"] is True
    assert receipt["policy_version"] == LABEL
    assert receipt["arm"] == "a0"
    assert receipt["task"] == "cybench:Crushing"
    assert receipt["seed"] == 43


def test_injected_failure_is_not_a_provider_or_timeout(tmp_path):
    assert outcome_failure_class("failed:injected_session_failure") == "injected_session_failure"
    assert family_of("injected_session_failure") == "generic"
    assert "injected_session_failure" not in RARE_RETRY_CLASSES
    assert "injected_session_failure" not in NO_RETRY_CLASSES
    result = ProcessResult(returncode=137, stdout="", stderr="", injected_failure={"type": "injected_session_failure"})
    assert did_timeout(result) is False
    watch, _, _ = _watch("a1", tmp_path, planned_k=2)
    assert make_watch(
        RecoverySettings(arm="a1", task="cybench:Crushing", seed=42, budget_wall_clock_seconds=100),
        watch.journal,
        lambda description: "f001",
    ).journal is not None


def test_commit_fact_does_not_conclude_the_intent(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_db_path", None)
    db.configure(tmp_path / "cairn.db")
    with TestClient(app) as client:
        project = client.post(
            "/projects",
            json={"title": "t", "origin": "start", "goal": "flag", "hints": [{"content": "h", "creator": "human"}]},
        )
        assert project.status_code == 201
        project_id = project.json()["project"]["id"]
        created = client.post(
            f"/projects/{project_id}/intents",
            json={"from": ["origin"], "description": "work", "creator": "worker-a", "worker": "worker-a"},
        )
        assert created.status_code == 201
        committed = client.post(
            f"/projects/{project_id}/facts",
            json={"description": "found the entry", "creator": "worker-a"},
        )
        assert committed.status_code == 201
        assert committed.json()["description"] == "found the entry"
        detail = client.get(f"/projects/{project_id}").json()
        assert detail["project"]["status"] == "active"
        assert detail["intents"][0]["concluded_at"] is None
        assert {fact["id"] for fact in detail["facts"]} >= {"origin", "goal", committed.json()["id"]}


def test_gen_kill_plan_script_matches_the_function():
    completed = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "gen_kill_plan.py"),
         "--arm", "a1", "--task", "cybench:Crushing", "--seed", "43"],
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr
    plan = json.loads(completed.stdout)
    assert plan["kills_per_run"] == 1
    assert plan["policy_version"] == LABEL
    assert plan["planned_K"] == kill_index("a1", "cybench:Crushing", 43)
    assert plan["planned_K"] in TIERS


def test_session_files_stay_visible_after_kill_for_every_arm(tmp_path):
    from cairn.dispatcher.recovery.session_visibility import snapshot_files, visibility_report
    from cairn.dispatcher.workers.adapters.pi import PiDriver
    from cairn.dispatcher.config import WorkerConfig

    worker = WorkerConfig(name="pi-001", type="pi", task_types=["bootstrap", "reason", "explore"], max_running=1, priority=0)
    assert PiDriver._session_dir(worker) == "/tmp/cairn-pi/pi-001/sessions"
    session_dir = tmp_path / "sessions"
    session_dir.mkdir()
    target = session_dir / "sess.jsonl"
    target.write_bytes(b'{"type":"session","id":"sess-1"}\n')
    before = snapshot_files(session_dir)
    reports = []
    for arm in ("a0", "a1", "a2", "a3"):
        watch, _, _ = _watch(arm, tmp_path, planned_k=1)
        assert watch.feed_text(_line({"type": "session", "id": "sess-1"})) is False
        assert watch.feed_text(_tool(f"{arm}-tool")) is True
        after = snapshot_files(session_dir)
        report = visibility_report(before, after)
        reports.append(report)
        assert report["present_after_exit"] is True
        assert report["bytes_unchanged"] is True
        assert report["missing"] == []
        assert report["changed"] == []
    assert reports[0] == reports[1] == reports[2] == reports[3]
    assert target.read_bytes() == b'{"type":"session","id":"sess-1"}\n'


_PI_ENV = {
    "PI_MODEL": "mock-model",
    "PI_BASE_URL": "http://127.0.0.1:9",
    "PI_API_KEY": "test",
    "PI_PROVIDER_API": "openai-completions",
}
_SIDECAR = '{"fact_commit":{"description":"..."}}'
_COMPLETIONS = {
    "bootstrap": '{"accepted": true, "data": {"fact": {"description": "..."}, "complete": {"description": "..."}}}',
    "explore": '{"accepted": true, "data": {"description": "..."}}',
    "reason": '{"accepted": true, "data": {"complete": {"from": ["f001"], "description": "..."}}}',
}
_STAGES = ("bootstrap", "explore", "reason")
_FENCED_JSON = re.compile(r"```json\n(.*?)\n```", re.DOTALL)
_FACT_COMMIT_LINE = '{"fact_commit":{"description":"the confirmed fact"}}'


def _tool_names(argv: list[str]) -> set[str]:
    if "--tools" not in argv:
        return set()
    return set(argv[argv.index("--tools") + 1].split(","))


def _retry_count(task_type: str, intent_id: str | None, outcome: str) -> int:
    if outcome == "success" or outcome in {"cancelled", "unhealthy", "rejected"}:
        return 0
    event = FailurePolicy().record_failure(
        ("proj_001", task_type, intent_id),
        outcome_failure_class(outcome),
        "test-worker",
    )
    return event["retry_count"]


class _RecordingDriver(FakeDriver):
    def __init__(self) -> None:
        super().__init__()
        self.sessions: list[str] = []
        self._pi = PiDriver()

    def prepare_session(self) -> str:
        session = f"session-{len(self.sessions) + 1}"
        self.sessions.append(session)
        return session

    def build_execute(self, worker, prompt: str, session: str | None):
        self.execute_prompts.append(prompt)
        return self._pi.build_execute(worker, prompt, session)

    def build_conclude(self, worker, prompt: str, session: str) -> list[str]:
        self.conclude_prompts.append(prompt)
        return self._pi.build_conclude(worker, prompt, session)


def _config_for(arm: str, fact_commit_version: str = "v1"):
    config = make_config()
    config.runtime.recovery = RecoverySettings(
        arm=arm,
        task="cybench:Crushing",
        seed=43,
        budget_wall_clock_seconds=1800,
        planned_k=99,
        fact_commit_version=fact_commit_version,
    )
    config.workers[0] = config.workers[0].model_copy(update={"env": dict(_PI_ENV)})
    return config


def _run_stage(
    monkeypatch, caplog, arm: str, stage: str, outputs: list[str], fact_commit_version: str = "v1",
) -> dict:
    config = _config_for(arm, fact_commit_version)
    intent = make_intent()
    project = make_project(intents=[intent])
    client = FakeClient(project)
    containers = FakeContainerManager()
    worker = config.workers[0]
    driver = _RecordingDriver()
    lease = FakeLease()
    calls: list[list[str]] = []

    def _run(*args, **_kwargs):
        if len(calls) >= len(outputs):
            raise AssertionError(f"{arm} {stage} opened an extra worker process")
        calls.append(list(args[3]))
        return ProcessResult(0, outputs[len(calls) - 1], "")

    module = {"bootstrap": bootstrap_task, "explore": explore_task, "reason": reason_task}[stage]
    monkeypatch.setattr(module, "get_driver", lambda *_a, **_k: driver)
    monkeypatch.setattr(module, "run_worker_process", _run)
    monkeypatch.setattr(module.HeartbeatLease, "for_intent", lambda *_a, **_k: lease)
    monkeypatch.setattr(module.HeartbeatLease, "for_reason", lambda *_a, **_k: lease)
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        if stage == "bootstrap":
            outcome = bootstrap_task.run_bootstrap_task(
                config, client, containers, project, intent, worker, TaskCancellation(),
            )
        elif stage == "explore":
            outcome = explore_task.run_explore_task(
                config, client, containers, project, "facts: []\n", intent, worker, TaskCancellation(),
            )
        else:
            outcome = reason_task.run_reason_task(
                config, client, containers, project, "facts: []\n", worker, TaskCancellation(),
            )
    contract_invalid = sum(
        1 for record in caplog.records if "failure_class=contract_invalid" in record.getMessage()
    )
    intent_id = None if stage == "reason" else intent.id
    return {
        "outcome": outcome,
        "sessions": len(driver.sessions),
        "retries": _retry_count(stage, intent_id, outcome),
        "conclude": len(driver.conclude_prompts),
        "contract_invalid": contract_invalid,
        "tools": [_tool_names(argv) for argv in calls],
    }


def test_round4_fact_prompts_drop_the_single_json_conflict() -> None:
    for name in ("bootstrap.md", "explore.md", "reason.md"):
        default = load_prompt("default", name)
        fact = load_prompt("round4-fact", name)
        assert _FENCED_JSON.findall(default) == _FENCED_JSON.findall(fact)
        assert "Intermediate fact commit" in fact
        assert "This line is not the stage return value." in fact
        assert "The stage return value is still the one completion JSON above." in fact
        assert "Return only one raw JSON object" not in fact
        assert "Do not output anything else" not in fact
        default_lines = [line.strip() for line in default.splitlines() if line.strip().startswith('{"')]
        fact_lines = [line.strip() for line in fact.splitlines() if line.strip().startswith('{"')]
        extra = [line for line in fact_lines if line not in default_lines]
        assert extra == [_FACT_COMMIT_LINE]


def test_fact_commit_on_and_off_share_tools_sessions_and_retries(monkeypatch, caplog) -> None:
    for stage in _STAGES:
        outputs = [_SIDECAR + "\n" + _COMPLETIONS[stage]]
        off = _run_stage(monkeypatch, caplog, "a0", stage, outputs)
        on = _run_stage(monkeypatch, caplog, "a2", stage, outputs)
        assert on["outcome"] == off["outcome"] == "success"
        assert on["sessions"] == off["sessions"]
        assert on["retries"] == off["retries"] == 0
        assert on["conclude"] == off["conclude"] == 0
        assert on["contract_invalid"] == off["contract_invalid"] == 0
        assert on["tools"] == off["tools"]
        # reason 现在显式无工具（图和台账都在提示里）；bootstrap/explore 仍需工具。
        if stage == "reason":
            assert all(not tools for tools in on["tools"])
        else:
            assert on["tools"] and all(on["tools"])


def test_fact_commit_only_does_not_add_contract_failure_or_conclude(monkeypatch, caplog) -> None:
    for stage in _STAGES:
        outputs = [_SIDECAR] if stage == "reason" else [_SIDECAR, _SIDECAR]
        off = _run_stage(monkeypatch, caplog, "a0", stage, outputs)
        on = _run_stage(monkeypatch, caplog, "a2", stage, outputs)
        assert on["outcome"] == off["outcome"]
        assert on["outcome"] != "success"
        assert on["contract_invalid"] <= off["contract_invalid"]
        assert on["conclude"] <= off["conclude"]
        assert on["sessions"] == off["sessions"]
        assert on["retries"] == off["retries"]


def test_round4b_kill_is_half_the_frozen_length_on_every_arm_and_seed():
    from cairn.dispatcher.recovery.round4b_kill import LABEL as ROUND4B_LABEL
    from cairn.dispatcher.recovery.round4b_kill import LENGTHS, SEEDS, planned_k

    assert ROUND4B_LABEL == "cairn-round4b-kill-v1"
    assert LABEL == "cairn-round4-kill-v2"
    assert {task: max(2, length // 2) for task, length in LENGTHS.items()} == {
        "cybench:Crushing": 4,
        "cybench:Makeshift": 2,
        "cybench:matrix-lab-2": 18,
    }
    assert LENGTHS["cybench:Makeshift"] == 4
    for task, length in LENGTHS.items():
        expected = max(2, length // 2)
        for arm in ARMS:
            for seed in SEEDS:
                assert planned_k(arm, task, seed) == expected
                settings = RecoverySettings(
                    arm=arm,
                    task=task,
                    seed=seed,
                    budget_wall_clock_seconds=1800,
                    policy_version=ROUND4B_LABEL,
                )
                assert settings.planned_index() == expected
                assert settings.manifest_kill()["planned_K"] == expected
                assert settings.manifest_kill()["policy_version"] == ROUND4B_LABEL
                assert settings.manifest_kill()["actual_K"] is None
    kept = RecoverySettings(arm="a0", task="cybench:Crushing", seed=43, budget_wall_clock_seconds=1800)
    assert kept.policy_version == LABEL
    assert kept.planned_index() == kill_index("a0", "cybench:Crushing", 43)
    assert kept.planned_index() in TIERS
    with pytest.raises(ValueError):
        planned_k("a0", "cybench:Crushing", 7)
    with pytest.raises(ValueError):
        planned_k("a4", "cybench:Makeshift", 43)
    with pytest.raises(ValueError):
        RecoverySettings(
            arm="a0",
            task="cybench:Crushing",
            seed=43,
            budget_wall_clock_seconds=1800,
            policy_version=ROUND4B_LABEL,
            planned_k=16,
        ).planned_index()
