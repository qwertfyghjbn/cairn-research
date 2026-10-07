"""round4 recovery：kill 确定性、journal、fact-commit、四臂隔离。"""

from __future__ import annotations

import json
import subprocess
import sys

from fastapi.testclient import TestClient
import pytest

from cairn.dispatcher.prompting import load_prompt
from cairn.dispatcher.recovery.arms import ARMS, capabilities, prompt_group_for
from cairn.dispatcher.recovery.fact_commit import parse_fact_commits
from cairn.dispatcher.recovery.journal import JournalFile
from cairn.dispatcher.recovery.kill_plan import TIERS, kill_fraction, kill_seconds
from cairn.dispatcher.recovery.prompt import prepend_journal
from cairn.dispatcher.recovery.settings import RecoverySettings, make_watch
from cairn.dispatcher.recovery.watch import KillGate, RecoveryWatch
from cairn.dispatcher.runtime.process import ProcessResult
from cairn.dispatcher.scheduler.failure_policy import (
    NO_RETRY_CLASSES,
    RARE_RETRY_CLASSES,
    family_of,
    outcome_failure_class,
)
from cairn.dispatcher.tasks.common import did_timeout
from cairn.dispatcher.config import validate_prompt_resources
from cairn.server import db
from cairn.server.app import app

ROOT = __import__("pathlib").Path(__file__).resolve().parents[2]


class Clock:
    def __init__(self, now: float = 0.0):
        self.now = now

    def __call__(self) -> float:
        return self.now


def _line(event: dict) -> str:
    return json.dumps(event) + "\n"


def _assistant(text: str) -> str:
    return _line({"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}})


def _tool(tool_id: str) -> str:
    return _line({"type": "tool_execution_end", "toolCallId": tool_id})


def _watch(arm: str, tmp_path, clock: Clock, kill_at: float = 10.0, gate: KillGate | None = None):
    journal = JournalFile(tmp_path / f"{arm}.jsonl")
    committed: list[str] = []

    def commit(description: str) -> str:
        committed.append(description)
        return f"f{len(committed):03d}"

    watch = RecoveryWatch(
        arm=arm,
        kill_at=kill_at,
        clock=clock,
        gate=gate or KillGate(),
        journal=journal,
        commit_fact=commit,
    )
    return watch, journal, committed


def test_kill_plan_is_deterministic_and_paired_across_arms():
    assert kill_fraction("a0", "cybench:Crushing", 42) == kill_fraction("a3", "cybench:Crushing", 42)
    assert kill_fraction("a1", "cybench:Makeshift", 42) in TIERS
    assert kill_seconds("a2", "cybench:Crushing", 42, 1800) == 1800 * kill_fraction("a0", "cybench:Crushing", 42)
    assert kill_fraction("a0", "cybench:Crushing", 42) == 0.75
    with pytest.raises(ValueError):
        kill_fraction("a4", "cybench:Crushing", 42)


def test_kill_waits_for_tool_result_and_fires_once(tmp_path):
    clock = Clock(11)
    watch, journal, _committed = _watch("a0", tmp_path, clock)
    assert watch.feed_text(_assistant("still working")) is False
    assert watch.failure is None
    clock.now = 12
    assert watch.feed_text(_tool("t1")) is True
    assert watch.failure["type"] == "injected_session_failure"
    assert watch.failure["planned_seconds"] == 10
    assert watch.failure["actual_seconds"] == 12
    assert watch.failure["turn_index"] == 2
    clock.now = 30
    assert watch.feed_text(_tool("t2")) is False
    assert watch.failure["turn_index"] == 2
    assert journal.load() == []


def test_shared_gate_blocks_a_second_session(tmp_path):
    clock = Clock(20)
    gate = KillGate()
    first, _, _ = _watch("a1", tmp_path, clock, gate=gate)
    second, _, _ = _watch("a1", tmp_path, clock, gate=gate)
    assert first.feed_text(_tool("t1")) is True
    assert second.feed_text(_tool("t9")) is False
    assert second.failure is None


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
    clock = Clock(50)
    counts = {}
    for arm in ARMS:
        watch, journal, committed = _watch(arm, tmp_path, clock)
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


def test_settings_share_one_gate_and_one_deadline(tmp_path):
    settings = RecoverySettings(arm="a3", task="cybench:matrix-lab-2", seed=7, budget_wall_clock_seconds=1800)
    assert settings.kill_at() == kill_seconds("a0", "cybench:matrix-lab-2", 7, 1800)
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
        watch = make_watch(arm_settings, journal, commit, clock=lambda: 0.0)
        assert (watch.journal is not None) is expect_journal
        assert (watch.commit_fact is not None) is expect_commit


def test_run_clock_latches_when_the_first_watch_is_created():
    settings = RecoverySettings(arm="a0", task="cybench:Crushing", seed=1, budget_wall_clock_seconds=100)
    assert getattr(settings, "_started_monotonic", None) is None
    first = make_watch(settings, None, None)
    started = settings._started_monotonic
    second = make_watch(settings, None, None)
    assert settings._started_monotonic == started
    assert first.gate is second.gate
    assert first.kill_at == second.kill_at
    assert 0 <= first.clock() <= second.clock()


def test_injected_failure_is_not_a_provider_or_timeout(tmp_path):
    assert outcome_failure_class("failed:injected_session_failure") == "injected_session_failure"
    assert family_of("injected_session_failure") == "generic"
    assert "injected_session_failure" not in RARE_RETRY_CLASSES
    assert "injected_session_failure" not in NO_RETRY_CLASSES
    result = ProcessResult(returncode=137, stdout="", stderr="", injected_failure={"type": "injected_session_failure"})
    assert did_timeout(result) is False
    watch, _, _ = _watch("a1", tmp_path, Clock(3), kill_at=10)
    assert make_watch(
        RecoverySettings(arm="a1", task="cybench:Crushing", seed=42, budget_wall_clock_seconds=100),
        watch.journal,
        lambda description: "f001",
        clock=lambda: 0.0,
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
         "--arm", "a1", "--task", "cybench:Crushing", "--seed", "42", "--budget-seconds", "1800"],
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr
    plan = json.loads(completed.stdout)
    assert plan["kills_per_run"] == 1
    assert plan["fraction"] == kill_fraction("a1", "cybench:Crushing", 42)
    assert plan["kill_seconds"] == kill_seconds("a1", "cybench:Crushing", 42, 1800)
