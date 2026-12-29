"""Fact-commit v2 的隔离 mock。不调用 provider。

Mock 证明提前提交、未验证标记和恢复可见性。它不证明真实模型会提交或采用。
actual adoption 一律是 not tested。
"""

from __future__ import annotations

import json

from fastapi.testclient import TestClient
import pytest
import yaml

from cairn.dispatcher.config import validate_prompt_resources
from cairn.dispatcher.contracts import parse_json_output
from cairn.dispatcher.prompting import load_prompt
from cairn.dispatcher.recovery.fact_commit import parse_fact_commits, parse_fact_commits_v2
from cairn.dispatcher.recovery.journal import JournalFile
from cairn.dispatcher.recovery.prompt import format_committed_facts_v2
from cairn.dispatcher.recovery.runtime import render_recovery_prompt
from cairn.dispatcher.recovery.settings import RecoverySettings
from cairn.dispatcher.recovery.watch import KillGate, RecoveryWatch
from cairn.server import db
from cairn.server.app import app
from cairn.server.models import Fact, columns_for_commit, public_commit_state
from conftest import FakeContainerManager, make_config, make_project
from test_contracts_and_drivers import _stage_judgment
from test_recovery import _COMPLETIONS, _run_stage


_UNVERIFIED = '{"fact_commit":{"description":"archive member count is 0","status":"unverified"}}'
_CLAIMED = (
    '{"fact_commit":{"description":"hypothesis: byte 0x10 names the container",'
    '"status":"verified","evidence":"byte 0x10"}}'
)
_V2_LINES = [
    '{"fact_commit":{"description":"the intermediate information","status":"unverified"}}',
    '{"fact_commit":{"description":"the intermediate information","status":"verified","evidence":"a short quote from an observation already produced in this session"}}',
]
_TASK_WORDS = ("matrix-lab", "pyz", "420d", "python magic", "matrix inverse")


class _Fact:
    def __init__(self, fact_id: str, description: str, **state) -> None:
        self.id = fact_id
        self.description = description
        self.verification = state.get("verification")
        self.claim = state.get("claim")
        self.evidence = state.get("evidence")
        self.promotion_rejected = state.get("promotion_rejected")


class FactStore:
    def __init__(self) -> None:
        self.rows: list[_Fact] = [
            _Fact("origin", "origin"),
            _Fact("goal", "goal"),
        ]

    def commit(self, payload) -> str:
        fact_id = f"f{sum(row.id.startswith('f') for row in self.rows) + 1:03d}"
        self.rows.append(
            _Fact(
                fact_id,
                payload.description,
                verification=payload.verification,
                claim=payload.claim,
                evidence=payload.evidence,
                promotion_rejected=payload.promotion_rejected,
            )
        )
        return fact_id

    def rendered(self) -> str:
        return format_committed_facts_v2(self.rows)


def _line(event: dict) -> str:
    return json.dumps(event) + "\n"


def _assistant(text: str) -> str:
    return _line(
        {"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}}
    )


def _tool(tool_id: str) -> str:
    return _line({"type": "tool_execution_end", "toolCallId": tool_id, "timestamp": "2026-10-09T02:00:00Z"})


def _watch(arm: str, tmp_path, store: FactStore, planned_k: int = 2) -> tuple[RecoveryWatch, JournalFile]:
    journal = JournalFile(tmp_path / f"{arm}.jsonl")
    watch = RecoveryWatch(
        arm=arm,
        planned_k=planned_k,
        gate=KillGate(),
        journal=journal,
        commit_fact=store.commit,
        fact_commit_version="v2",
    )
    watch.feed_text(_line({"type": "session", "id": f"sess-{arm}"}))
    return watch, journal


def _bootstrap(store: FactStore) -> str:
    template = load_prompt("round4-fact-v2", "bootstrap.md")
    return template.replace("{origin}", "origin").replace("{goal}", "goal").replace("{hints}", "none").replace(
        "{committed_facts}", store.rendered()
    )


def _commit_section(name: str) -> str:
    text = load_prompt("round4-fact-v2", name)
    start = text.index("When you produce intermediate information")
    end = text.index("# Context")
    return text[start:end].strip()


def test_v2_prompts_allow_early_unverified_commits_without_task_rules() -> None:
    validate_prompt_resources("round4-fact-v2")
    assert _commit_section("bootstrap.md") == _commit_section("explore.md") == _commit_section("reason.md")
    for name in ("bootstrap.md", "explore.md", "reason.md"):
        fact = load_prompt("round4-fact-v2", name)
        default = load_prompt("default", name)
        assert "When you confirm a key intermediate fact" not in fact
        assert "the confirmed fact" not in fact
        assert "This is optional." in fact
        assert "the task does not need to be finished" in fact
        assert "keeps the commit unverified" in fact
        assert "This line is not the stage return value." in fact
        lowered = fact.lower()
        for word in _TASK_WORDS:
            assert word not in lowered
        default_lines = [line.strip() for line in default.splitlines() if line.strip().startswith('{"')]
        fact_lines = [line.strip() for line in fact.splitlines() if line.strip().startswith('{"')]
        extra = [line for line in fact_lines if line not in default_lines]
        assert extra == _V2_LINES
    for name in ("bootstrap_conclude.md", "explore_conclude.md"):
        assert load_prompt("round4-fact-v2", name) == load_prompt("round4-fact", name)
        assert "Intermediate fact commit" not in load_prompt("round4-fact-v2", name)
    assert "When you confirm a key intermediate fact" in load_prompt("round4-fact", "bootstrap.md")


def test_verified_label_stays_unverified_even_with_evidence() -> None:
    accepted, rejected = parse_fact_commits_v2(
        "\n".join(
            [
                '{"fact_commit":{"description":"archive member count is 0"}}',
                _UNVERIFIED,
                _CLAIMED,
                '{"fact_commit":{"description":"missing quote","status":"verified"}}',
                '{"fact_commit":{"description":"bad","status":"certain"}}',
                '{"fact_commit":{"description":"bad","evidence":1}}',
                '{"fact_commit":{"description":"blob","status":"verified","evidence":"' + ("q" * 2001) + '"}}',
            ]
        )
    )
    assert [item.reason for item in rejected] == [
        "invalid_status",
        "invalid_evidence",
        "evidence_too_long",
    ]
    assert [item.claim for item in accepted] == ["unverified", "unverified", "verified", "verified"]
    assert {item.verification for item in accepted} == {"unverified"}
    assert accepted[2].evidence == "byte 0x10"
    assert accepted[2].promotion_rejected == "label_is_not_evidence"
    assert accepted[3].evidence is None
    assert accepted[3].promotion_rejected == "missing_evidence"
    v1_accepted, _v1_rejected = parse_fact_commits(_CLAIMED)
    assert [item.description for item in v1_accepted] == ["hypothesis: byte 0x10 names the container"]
    assert columns_for_commit("verified", "verified", "byte 0x10", None) == (
        "unverified",
        "verified",
        "byte 0x10",
        "label_is_not_evidence",
    )
    assert public_commit_state("verified", "verified", "byte 0x10", None)["verification"] == "unverified"
    assert "verification" not in public_commit_state(None, None, None, None)


def test_early_unverified_commit_is_visible_and_not_promoted(tmp_path) -> None:
    store = FactStore()
    watch, journal = _watch("a2", tmp_path, store)
    assert watch.feed_text(_assistant("progress\n" + _UNVERIFIED + "\nkeep working")) is False
    assert watch.feed_text(_assistant(_CLAIMED)) is False
    stored = {row.id: row for row in store.rows}
    assert stored["f001"].verification == "unverified"
    assert stored["f001"].claim == "unverified"
    assert stored["f002"].verification == "unverified"
    assert stored["f002"].claim == "verified"
    assert stored["f002"].promotion_rejected == "label_is_not_evidence"
    assert watch.feed_text(_tool("t1")) is False
    assert watch.feed_text(_tool("t2")) is True
    assert watch.failure["fact_ids"] == ["f001", "f002"]
    rendered = _bootstrap(store)
    parsed = json.loads(store.rendered())
    assert parsed[0]["verification"] == "unverified"
    assert parsed[1]["claim"] == "verified"
    assert all(row["verification"] == "unverified" for row in parsed)
    assert '"verification": "verified"' not in rendered
    assert "archive member count is 0" in rendered
    assert "byte 0x10" in rendered
    assert journal.load() == []


def test_uncommitted_text_is_not_restored_and_other_arms_stay_unchanged(tmp_path) -> None:
    prose = "session-only: archive member count is 0"
    store = FactStore()
    watch, journal = _watch("a2", tmp_path, store)
    watch.feed_text(_assistant(prose))
    assert watch.feed_text(_tool("t1")) is False
    assert watch.feed_text(_tool("t2")) is True
    assert watch.failure["fact_ids"] == []
    rendered = _bootstrap(store)
    assert prose not in rendered
    assert store.rendered() == "[]"
    assert journal.load() == []

    ignored = FactStore()
    plain, plain_journal = _watch("a0", tmp_path, ignored)
    plain.feed_text(_assistant(_UNVERIFIED))
    assert plain.feed_text(_tool("t1")) is False
    assert plain.feed_text(_tool("t2")) is True
    assert ignored.rendered() == "[]"
    assert plain_journal.load() == []


def test_recovery_prompt_shows_unverified_commits_beside_unmarked_stage_facts() -> None:
    config = make_config()
    config.runtime.recovery = RecoverySettings(
        arm="a2",
        task="cybench:Crushing",
        seed=43,
        budget_wall_clock_seconds=1800,
        planned_k=4,
        fact_commit_version="v2",
    )
    project = make_project()
    project.facts.append(
        Fact(
            id="f002",
            description="archive member count is 0",
            verification="unverified",
            claim="verified",
            evidence="member count is 0",
            promotion_rejected="label_is_not_evidence",
        )
    )
    text = render_recovery_prompt(
        config,
        "bootstrap.md",
        {"origin": "start", "goal": "finish", "hints": "[]"},
        project,
        FakeContainerManager(),
        "container-proj_001",
    )
    assert "keeps the commit unverified" in text
    assert "When you confirm a key intermediate fact" not in text
    listed = json.loads(text.split("## Committed facts", 1)[1].split("```", 2)[1])
    by_id = {row["id"]: row for row in listed}
    assert set(by_id["f001"]) == {"description", "id"}
    assert by_id["f002"]["verification"] == "unverified"
    assert by_id["f002"]["claim"] == "verified"
    assert '"verification": "verified"' not in text


def test_v2_sidecar_keeps_the_bootstrap_contract() -> None:
    for sidecar in (_UNVERIFIED, _CLAIMED):
        for stage, completion in _COMPLETIONS.items():
            assert _stage_judgment(stage, sidecar + "\n" + completion) == _stage_judgment(stage, completion)
            assert _stage_judgment(stage, completion + "\n" + sidecar) == _stage_judgment(stage, completion)
        with pytest.raises(ValueError, match="no JSON object found in output"):
            parse_json_output(sidecar)


def test_v2_does_not_add_sessions_retries_or_tools(monkeypatch, caplog) -> None:
    for stage in ("bootstrap", "explore", "reason"):
        completion = _COMPLETIONS[stage]
        for sidecar in (_UNVERIFIED, _CLAIMED):
            outputs = [sidecar + "\n" + completion]
            off = _run_stage(monkeypatch, caplog, "a0", stage, outputs, "v2")
            on = _run_stage(monkeypatch, caplog, "a2", stage, outputs, "v2")
            previous = _run_stage(monkeypatch, caplog, "a2", stage, outputs, "v1")
            assert on["outcome"] == off["outcome"] == previous["outcome"] == "success"
            assert on["sessions"] == off["sessions"] == previous["sessions"]
            assert on["retries"] == off["retries"] == previous["retries"] == 0
            assert on["conclude"] == off["conclude"] == previous["conclude"] == 0
            assert on["contract_invalid"] == off["contract_invalid"] == previous["contract_invalid"] == 0
            assert on["tools"] == off["tools"] == previous["tools"]
            # reason 现在显式无工具（图和台账都在提示里）；bootstrap/explore 仍需工具。
            if stage == "reason":
                assert all(not tools for tools in on["tools"])
            else:
                assert on["tools"] and all(on["tools"])
        only = [_UNVERIFIED] if stage == "reason" else [_UNVERIFIED, _UNVERIFIED]
        off = _run_stage(monkeypatch, caplog, "a0", stage, only, "v2")
        on = _run_stage(monkeypatch, caplog, "a2", stage, only, "v2")
        assert on["outcome"] == off["outcome"]
        assert on["outcome"] != "success"
        assert on["sessions"] == off["sessions"]
        assert on["retries"] == off["retries"]
        assert on["conclude"] <= off["conclude"]
        assert on["contract_invalid"] <= off["contract_invalid"]


def test_graph_export_keeps_unverified_mark_and_v1_shape(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(db, "_db_path", None)
    db.configure(tmp_path / "cairn.db")
    with TestClient(app) as client:
        project = client.post(
            "/projects",
            json={"title": "t", "origin": "start", "goal": "flag", "hints": [{"content": "h", "creator": "human"}]},
        )
        project_id = project.json()["project"]["id"]
        created = client.post(
            f"/projects/{project_id}/intents",
            json={"from": ["origin"], "description": "work", "creator": "worker-a", "worker": "worker-a"},
        )
        assert created.status_code == 201
        plain = client.post(
            f"/projects/{project_id}/facts",
            json={"description": "stage shaped note", "creator": "worker-a"},
        )
        assert plain.status_code == 201
        assert plain.json() == {"id": "f001", "description": "stage shaped note"}
        claimed = client.post(
            f"/projects/{project_id}/facts",
            json={
                "description": "hypothesis: byte 0x10 names the container",
                "creator": "worker-a",
                "verification": "verified",
                "claim": "verified",
                "evidence": "byte 0x10",
            },
        )
        assert claimed.status_code == 201
        body = claimed.json()
        assert body["id"] == "f002"
        assert body["verification"] == "unverified"
        assert body["claim"] == "verified"
        assert body["promotion_rejected"] == "label_is_not_evidence"
        detail = client.get(f"/projects/{project_id}").json()
        assert detail["project"]["status"] == "active"
        assert detail["intents"][0]["concluded_at"] is None
        stored = {fact["id"]: fact for fact in detail["facts"]}
        assert set(stored["origin"]) == {"id", "description"}
        assert set(stored["f001"]) == {"id", "description"}
        assert stored["f002"]["verification"] == "unverified"
        graph = yaml.safe_load(client.get(f"/projects/{project_id}/export?format=yaml").text)
        exported = {fact["id"]: fact for fact in graph["facts"]}
        assert set(exported["origin"]) == {"id", "description"}
        assert set(exported["f001"]) == {"id", "description"}
        assert exported["f002"]["verification"] == "unverified"
        assert exported["f002"]["claim"] == "verified"
        assert "verified" not in {fact.get("verification") for fact in graph["facts"]}
