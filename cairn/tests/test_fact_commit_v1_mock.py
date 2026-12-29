"""Fact-commit v1 的隔离 mock。不调用 provider，不改正式 runtime。

Mock 只证明通道在提交发生后的可见性。它不证明真实模型会主动提交或采用事实。
"""

from __future__ import annotations

import json

from cairn.dispatcher.prompting import load_prompt
from cairn.dispatcher.recovery.journal import JournalFile
from cairn.dispatcher.recovery.prompt import format_committed_facts, prepend_journal
from cairn.dispatcher.recovery.watch import KillGate, RecoveryWatch


class _Fact:
    def __init__(self, fact_id: str, description: str) -> None:
        self.id = fact_id
        self.description = description


class FactStore:
    """复现 facts 表的可见字段：只有 id 和 description，没有验证状态。"""

    def __init__(self) -> None:
        self.rows: list[dict] = [
            {"id": "origin", "description": "origin"},
            {"id": "goal", "description": "goal"},
        ]

    def commit(self, description: str) -> str:
        fact_id = f"f{sum(row['id'].startswith('f') for row in self.rows) + 1:03d}"
        self.rows.append({"id": fact_id, "description": description})
        return fact_id

    def committed(self) -> str:
        return format_committed_facts([_Fact(row["id"], row["description"]) for row in self.rows])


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
    )
    watch.feed_text(_line({"type": "session", "id": f"sess-{arm}"}))
    return watch, journal


def _bootstrap(store: FactStore) -> str:
    template = load_prompt("round4-fact", "bootstrap.md")
    return template.replace("{origin}", "origin").replace("{goal}", "goal").replace("{hints}", "none").replace(
        "{committed_facts}", store.committed()
    )


def test_early_commit_is_visible_to_the_next_bootstrap(tmp_path) -> None:
    store = FactStore()
    watch, journal = _watch("a2", tmp_path, store)
    killed = watch.feed_text(
        _assistant('progress\n{"fact_commit":{"description":"PYZ extracted count is 0"}}\nkeep working')
    )
    assert killed is False
    assert store.rows[-1]["id"] == "f001"
    killed = watch.feed_text(_tool("t1"))
    assert killed is False
    killed = watch.feed_text(_tool("t2"))
    assert killed is True
    assert watch.failure["fact_ids"] == ["f001"]
    rendered = _bootstrap(store)
    assert "PYZ extracted count is 0" in rendered
    assert journal.load() == []


def test_uncommitted_session_text_is_not_restored_by_fact_commit(tmp_path) -> None:
    store = FactStore()
    watch, _journal = _watch("a2", tmp_path, store)
    watch.feed_text(_assistant("PYZ extracted count is 0, but this sentence is only in the session."))
    assert watch.feed_text(_tool("t1")) is False
    assert watch.feed_text(_tool("t2")) is True
    assert watch.failure["fact_ids"] == []
    rendered = _bootstrap(store)
    assert "PYZ extracted count is 0, but this sentence is only in the session." not in rendered
    assert rendered[rendered.find("## Committed facts") :].count("f001") == 0


def test_unverified_description_stays_unmarked_and_is_still_visible(tmp_path) -> None:
    store = FactStore()
    watch, _journal = _watch("a2", tmp_path, store, planned_k=1)
    watch.feed_text(_assistant('{"fact_commit":{"description":"unverified guess: magic 420d means Python 3.13"}}'))
    assert watch.feed_text(_tool("t1")) is True
    stored = store.rows[-1]
    assert set(stored) == {"id", "description"}
    assert stored["description"].startswith("unverified guess:")
    parsed = json.loads(store.committed())
    assert parsed == [{"description": stored["description"], "id": "f001"}]
    assert set(parsed[0]) == {"description", "id"}


def test_sidecar_journal_workspace_and_stage_graph_stay_separate(tmp_path) -> None:
    prose = "session-only: archive already extracted"
    sidecar = "sidecar: pyc magic is 420d"
    workspace = "workspace file: dis37.py exists"
    stage_graph = "stage-graph: origin and goal only"
    store = FactStore()
    fact_watch, fact_journal = _watch("a2", tmp_path, store)
    fact_watch.feed_text(_assistant(prose + "\n" + json.dumps({"fact_commit": {"description": sidecar}})))
    fact_watch.feed_text(_tool("t1"))
    assert fact_watch.feed_text(_tool("t2")) is True

    journal_store = FactStore()
    journal_watch, journal = _watch("a3", tmp_path, journal_store)
    journal_watch.feed_text(_assistant(prose))
    journal_watch.feed_text(_tool("t1"))
    assert journal_watch.feed_text(_tool("t2")) is True

    neither = FactStore()
    plain_watch, plain_journal = _watch("a0", tmp_path, neither)
    plain_watch.feed_text(_assistant(prose + "\n" + json.dumps({"fact_commit": {"description": sidecar}})))
    plain_watch.feed_text(_tool("t1"))
    assert plain_watch.feed_text(_tool("t2")) is True

    fact_prompt = _bootstrap(store)
    assert sidecar in fact_prompt
    assert prose not in fact_prompt
    assert workspace not in fact_prompt
    assert stage_graph not in fact_prompt
    assert fact_journal.load() == []

    journal_text = prepend_journal("a3", "PROMPT", journal, conclude=False)
    assert prose in journal_text
    assert journal_store.committed() == "[]"
    assert prepend_journal("a3", "PROMPT", journal, conclude=True) == "PROMPT"

    assert neither.committed() == "[]"
    assert plain_journal.load() == []
    assert "Intermediate fact commit" not in load_prompt("round4-fact", "bootstrap_conclude.md")
