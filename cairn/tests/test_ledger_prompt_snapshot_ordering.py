"""Hypothesis Ledger commit 与新 task/session prompt 快照的 happens-before 契约。

只保证一条 invariant：

    ledger commit(N) happens-before prompt snapshot(T)
        => visible_revision(T) >= N

不要求运行中的 session 实时收到更新，也不要求 scheduler 等待未来 commit。
覆盖 pps 模式：reason 同一 completion 里的 ledger 围栏与下游 intents，
两个 explore 的初始 prompt 都必须看到该 revision。零 API、零 Docker。
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from cairn.dispatcher.config import DispatchConfig
from cairn.dispatcher.ledger.prompt import render_planner_section
from cairn.dispatcher.ledger.propagate import hub_for
from cairn.dispatcher.ledger.runtime import start_ledger_watch
from cairn.dispatcher.ledger.store import FileLedger
from cairn.dispatcher.ledger.watch import LedgerWatch
from cairn.dispatcher.recovery.runtime import render_recovery_prompt, start_watch
from cairn.dispatcher.runtime import local_process
from cairn.dispatcher.runtime.local_process import LocalProcess

ADD_H1 = {
    "update_id": "u-0001",
    "ops": [{
        "op": "add_hypothesis",
        "hypothesis_id": "h1",
        "statement": "option 4 can resolve a path alias to the flag",
        "next_discriminating_experiment": "enumerate alias encodings",
    }],
}
SET_NEXT_H1 = {
    "update_id": "u-0002",
    "ops": [{
        "op": "set_next_experiment",
        "hypothesis_id": "h1",
        "observed_replace_revision": 1,
        "next_discriminating_experiment": "craft the option-4 bypass input",
    }],
}
ADD_H2 = {
    "update_id": "u-0003",
    "ops": [{
        "op": "add_hypothesis",
        "hypothesis_id": "h2",
        "statement": "a second hypothesis to bump the revision",
    }],
}
REASON_INTENTS = {
    "accepted": True,
    "data": {
        "intents": [
            {"from": ["f001"], "description": "test alias encodings for option 4"},
            {"from": ["f001"], "description": "audit menu options for other read channels"},
        ],
    },
}


def _config(tmp_path: Path, *, with_ledger: bool = True) -> DispatchConfig:
    ledger = None
    if with_ledger:
        ledger = {"task": "t", "path": str(tmp_path / "ledger.json")}
    return DispatchConfig.model_validate(
        {
            "server": "http://127.0.0.1:8000",
            "runtime": {
                "interval": 5,
                "max_workers": 1,
                "max_running_projects": 1,
                "max_project_workers": 1,
                "healthcheck_timeout": 5,
                "execution": "local",
                "prompt_group": "round5-ledger" if with_ledger else "default",
                "hypothesis_ledger": ledger,
            },
            "tasks": {
                "bootstrap": {"timeout": 10, "conclude_timeout": 5},
                "reason": {"timeout": 10, "max_intents": 3},
                "explore": {"timeout": 10, "conclude_timeout": 5},
            },
            "workers": [
                {
                    "name": "w1",
                    "type": "mock",
                    "task_types": ["bootstrap", "reason", "explore"],
                    "max_running": 1,
                    "priority": 0,
                }
            ],
        }
    )


def _store(tmp_path: Path) -> FileLedger:
    return FileLedger(tmp_path / "ledger.json", task_id="t")


def _render_explore(config: DispatchConfig, snapshot: dict, intent_id: str = "i014") -> str:
    # manager 无 read_bytes/replace_file 原语 => FileLedger 本地后端，与配置路径一致。
    return render_recovery_prompt(
        config,
        "explore.md",
        {
            "graph_yaml": "(graph snapshot)",
            "intent_id": intent_id,
            "intent_description": "test the ledger-driven next step",
        },
        None,
        None,
        None,
        ledger_snapshot=snapshot,
    )


# ---------------------------------------------------------------- Test A


def test_commit_before_prompt_snapshot_sees_revision(tmp_path):
    config = _config(tmp_path)
    store = _store(tmp_path)
    store.submit(ADD_H1)
    store.submit(SET_NEXT_H1)  # revision 2 已 commit

    snapshot: dict = {}
    text = _render_explore(config, snapshot)

    assert snapshot["ledger_revision_visible"] == 2
    assert snapshot["ledger_revision_committed_at_snapshot"] >= 2
    assert "revision 2" in text
    assert "craft the option-4 bypass input" in text
    assert snapshot["prompt_snapshot_started_ns"] <= snapshot["prompt_snapshot_finished_ns"]
    assert snapshot["prompt_snapshot_started_at"]
    assert snapshot["prompt_snapshot_finished_at"]


# ---------------------------------------------------------------- Test B


def test_prompt_snapshot_before_commit_records_the_old_revision(tmp_path):
    config = _config(tmp_path)
    store = _store(tmp_path)
    store.submit(ADD_H1)  # revision 1

    snapshot: dict = {}
    text = _render_explore(config, snapshot)
    assert snapshot["ledger_revision_visible"] == 1
    assert "revision 1" in text

    store.submit(SET_NEXT_H1)  # revision 2 在快照之后 commit
    assert snapshot["ledger_revision_visible"] == 1  # 快照记录不回溯

    later: dict = {}
    _render_explore(config, later)
    assert later["ledger_revision_visible"] == 2


# ---------------------------------------------------------------- Test C


def test_concurrent_commit_and_snapshot_follows_happens_before(tmp_path):
    config = _config(tmp_path)
    store = _store(tmp_path)
    store.submit(ADD_H1)  # revision 1

    # 排序一：commit 完成（submit 返回 = 原子落盘）之后再开始快照。
    committed = threading.Event()

    def commit() -> None:
        store.submit(SET_NEXT_H1)
        committed.set()

    worker = threading.Thread(target=commit)
    worker.start()
    assert committed.wait(timeout=10)
    worker.join()

    first: dict = {}
    _render_explore(config, first)
    assert first["ledger_revision_visible"] >= 2

    # 排序二：快照完成之后再 commit，记录停留在旧 revision。
    second: dict = {}
    _render_explore(config, second)
    visible_before = second["ledger_revision_visible"]

    committed_again = threading.Event()

    def commit_again() -> None:
        store.submit(ADD_H2)
        committed_again.set()

    worker = threading.Thread(target=commit_again)
    worker.start()
    assert committed_again.wait(timeout=10)
    worker.join()

    assert second["ledger_revision_visible"] == visible_before
    assert store.load()["revision"] > visible_before  # 新 commit 确实发生，但快照不受影响


# ---------------------------------------------------------------- Test D（pps 模式）


def _reason_stdout() -> str:
    """一次 reason completion：同一 assistant 消息里 ledger 围栏 + intents JSON。"""
    text = "```ledger\n" + json.dumps(ADD_H1) + "\n```\n" + json.dumps(REASON_INTENTS)
    message = {"role": "assistant", "content": [{"type": "text", "text": text}]}
    lines = [
        json.dumps({"type": "session", "id": "sess-reason", "version": 3}),
        json.dumps({"type": "message_end", "message": message}),
        json.dumps({"type": "agent_end", "messages": [message]}),
    ]
    return "\n".join(lines) + "\n"


def test_reason_ledger_commit_precedes_both_explore_prompt_snapshots(tmp_path):
    config = _config(tmp_path)
    store = _store(tmp_path)
    watch = LedgerWatch(store, worker_id="w1")

    # reader 线程语义：watch 在流式喂入中提交；communicate() join 之后 reason 才创建 intents。
    watch.feed_text(_reason_stdout())
    committed_revision = int(store.load()["revision"])
    assert committed_revision == 1

    # reason 完成 → 两条 intents 入队 → 各自派发的 explore 构造初始 prompt。
    for intent_id in ("i014", "i016"):
        snapshot = {"task_id": "proj_001", "worker_id": "w1", "intent_id": intent_id, "phase": "explore.md"}
        text = _render_explore(config, snapshot, intent_id=intent_id)
        assert snapshot["ledger_revision_visible"] >= committed_revision
        assert "option 4 can resolve a path alias to the flag" in text


def test_local_process_communicate_waits_for_pending_watch_callbacks(tmp_path, monkeypatch):
    """正常退出路径：communicate 必须等 on_stdout（含台账提交）全部跑完才返回。

    旧实现对 drain 线程只有 5 秒有界 join：慢提交会让任务在 revision commit
    之前就创建下游 intents。把 join 上限压到 50ms 模拟慢回调，断言 communicate
    仍然等待——旧代码在此断言上失败，新代码与墙钟无关。
    """
    monkeypatch.setattr(local_process, "STREAM_JOIN_TIMEOUT_SECONDS", 0.05)
    script = "print('one'); print('two'); print('three')"
    callback_blocked = threading.Event()
    last_chunk_seen = threading.Event()
    release = threading.Event()
    chunks: list[str] = []

    def on_stdout(text: str) -> None:
        chunks.append(text)
        if "three" in text:
            last_chunk_seen.set()
            assert release.wait(timeout=10)

    process = LocalProcess(
        [sys.executable, "-c", script],
        cwd=str(tmp_path),
        env={**os.environ},
        timeout_seconds=10,
        on_stdout=on_stdout,
    )
    process.start()
    executor = ThreadPoolExecutor(max_workers=1)
    try:
        result_future = executor.submit(process.communicate, 15.0)
        assert last_chunk_seen.wait(timeout=10)
        # 回调仍阻塞（release 未置位）=> drain 线程未结束 => communicate 不得返回。
        # 观察窗远大于修补后的 join 上限（0.05s）：旧的有界 join 实现会在窗内
        # 提前返回而被捕获；新实现是无限期 join，窗内必然仍未完成。
        became_done_early = False
        deadline = time.monotonic() + 0.5
        while time.monotonic() < deadline:
            if result_future.done():
                became_done_early = True
                break
            time.sleep(0.02)
        assert not became_done_early, "communicate() returned while watch callbacks were still pending"
        release.set()
        result = result_future.result(timeout=10)
    finally:
        executor.shutdown(wait=True)
    assert result.returncode == 0
    assert "".join(chunks) == result.stdout
    assert result.stdout.count("\n") == 3


# ------------------------------------------------- acknowledge 游标对齐


def test_session_start_acknowledges_the_prompt_injected_revision(tmp_path):
    config = _config(tmp_path)
    store = _store(tmp_path)
    store.submit(ADD_H1)  # revision 1

    snapshot: dict = {}
    _render_explore(config, snapshot)  # prompt 注入 revision 1
    store.submit(SET_NEXT_H1)  # revision 2 在 prompt 渲染之后 commit

    watch = start_ledger_watch(config, None, None, worker_id="w1", prompt_snapshot=snapshot)
    assert watch is not None
    hub = hub_for(watch.store)
    assert hub._seen["w1"] == 1  # 游标 = prompt 实际注入的版本，而不是事后重读
    notice = hub.boundary("w1")
    assert notice is not None and notice["revision"] == 2  # 该增量仍会被通知


def test_session_start_without_snapshot_keeps_legacy_acknowledge(tmp_path):
    config = _config(tmp_path)
    store = _store(tmp_path)
    store.submit(ADD_H1)
    store.submit(SET_NEXT_H1)  # revision 2

    watch = start_ledger_watch(config, None, None, worker_id="w2")
    assert watch is not None
    hub = hub_for(watch.store)
    assert hub._seen["w2"] == 2
    assert hub.boundary("w2") is None


# ------------------------------------------------------------ 可观测性


def test_prompt_snapshot_observation_event_fields(tmp_path):
    config = _config(tmp_path)
    events: list[dict] = []
    config.runtime.hypothesis_ledger.bind_observer(events.append)
    store = _store(tmp_path)
    store.submit(ADD_H1)

    snapshot = {"task_id": "proj_001", "worker_id": "w1", "intent_id": "i014", "phase": "explore.md"}
    _render_explore(config, snapshot)
    start_ledger_watch(config, None, None, worker_id="w1", prompt_snapshot=snapshot)

    snapshots = [event for event in events if event.get("kind") == "prompt_ledger_snapshot"]
    assert len(snapshots) == 1
    event = snapshots[0]
    assert event["task_id"] == "proj_001"
    assert event["worker_id"] == "w1"
    assert event["intent_id"] == "i014"
    assert event["phase"] == "explore.md"
    assert event["ledger_revision_visible"] == 1
    assert event["ledger_revision_committed_at_snapshot"] >= 1
    assert event["prompt_snapshot_started_at"]
    assert event["prompt_snapshot_finished_at"]

    injections = [event for event in events if event.get("kind") == "injection"]
    assert injections and injections[-1]["revision"] == 1


def test_committed_revision_regression_emits_diagnostic(tmp_path):
    config = _config(tmp_path)
    events: list[dict] = []
    config.runtime.hypothesis_ledger.bind_observer(events.append)

    # committed 回退只可能来自损坏重置或外部写者；正常路径不可达。
    snapshot = {
        "task_id": "proj_001",
        "phase": "explore.md",
        "ledger_revision_visible": 5,
        "ledger_revision_committed_at_snapshot": 4,
        "prompt_snapshot_started_at": "2026-10-15T12:00:00.000+00:00",
        "prompt_snapshot_finished_at": "2026-10-15T12:00:00.100+00:00",
    }
    start_ledger_watch(config, None, None, worker_id="w1", prompt_snapshot=snapshot)

    diagnostics = [event for event in events if event.get("kind") == "ledger_snapshot_diagnostic"]
    assert len(diagnostics) == 1
    assert diagnostics[0]["reason"] == "committed_revision_behind_visible"
    assert diagnostics[0]["ledger_revision_visible"] == 5
    assert diagnostics[0]["ledger_revision_committed_at_snapshot"] == 4


# ------------------------------------------------------------ Test E（无台账回归）


def test_without_ledger_prompt_and_watch_behaviour_is_unchanged(tmp_path):
    config = _config(tmp_path, with_ledger=False)
    snapshot: dict = {}
    text = render_recovery_prompt(
        config,
        "explore.md",
        {"graph_yaml": "(graph snapshot)", "intent_id": "i001", "intent_description": "d"},
        None,
        None,
        None,
        ledger_snapshot=snapshot,
    )
    assert "Hypothesis Ledger" not in text
    assert "{hypothesis_ledger}" not in text
    assert snapshot == {}  # 未配置台账时快照字典不被触碰
    assert start_watch(config, None, None, None, worker_id="w1") is None
    assert not (tmp_path / "ledger.json").exists()


def test_misconfigurations_still_fail_closed(tmp_path):
    from cairn.dispatcher.ledger.runtime import LedgerMisconfigured

    config = _config(tmp_path)
    assert config.runtime.prompt_group == "round5-ledger"

    # 模板含占位符但未配置台账。
    no_ledger = config.model_copy(deep=True)
    no_ledger.runtime.hypothesis_ledger = None
    with pytest.raises(ValueError, match="未配置 hypothesis_ledger"):
        render_recovery_prompt(
            no_ledger,
            "explore.md",
            {"graph_yaml": "g", "intent_id": "i", "intent_description": "d"},
            None,
            None,
            None,
        )

    # 台账配置与 prompt_group 不匹配。
    mismatch = config.model_copy(deep=True)
    mismatch.runtime.prompt_group = "default"
    with pytest.raises(ValueError, match="hypothesis_ledger 需要 prompt_group"):
        _render_explore(mismatch, {})
    with pytest.raises(LedgerMisconfigured):
        start_ledger_watch(mismatch, None, None, worker_id="w1")


def test_reason_reads_closure_without_classify_commands(tmp_path):
    config = _config(tmp_path)
    config.runtime.hypothesis_ledger.v4lite_gate = "enforce"
    store = _store(tmp_path)
    store.submit(ADD_H1, v4lite_gate="enforce")
    store.submit({
        "update_id": "u-att",
        "ops": [{
            "op": "register_attempt",
            "hypothesis_id": "h1",
            "attempt_id": "a1",
            "method": "read",
            "status": "FAILED",
            "result": "still closed",
            "evidence": ["a1 log"],
        }],
    }, v4lite_gate="enforce")
    reason = render_recovery_prompt(
        config, "reason.md",
        {"graph_yaml": "g", "fact_ids": "[]", "open_intents": "(none)", "max_intents": "3"},
        None, None, None,
    )
    explore = render_recovery_prompt(
        config, "explore.md",
        {"graph_yaml": "g", "intent_id": "i1", "intent_description": "look"},
        None, None, None,
    )
    planner = render_planner_section(store.load(), path="ledger.json")
    assert "## Closure" in reason
    assert "Pending:" in reason
    assert "This turn classifies" not in reason
    assert "classify_target" not in reason
    assert "This turn classifies every Pending ref" in explore
    assert "classify_target" in explore
    assert "This turn classifies every Pending ref" in planner
    assert "classify_target" in planner
