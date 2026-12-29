"""台账三组件接到一次 worker 进程：settings、注入渲染、watch 组合。

与 round4 recovery 完全正交：hypothesis_ledger 块独立配置；两机制可各自
开关（round5 B1 在 recovery=None 下运行；合并轮留待各自验证之后）。
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from typing import Literal

from pydantic import BaseModel, field_validator

from cairn.dispatcher.ledger.document import ACCEPTED_SCHEMAS, LABEL
from cairn.dispatcher.ledger.propagate import (
    PI_EXTENSION_ENV,
    hub_for,
)
from cairn.dispatcher.ledger.prompt import render_ledger_section, render_planner_section
from cairn.dispatcher.ledger.result_closure import RESULT_CLOSURE_OFF, ResultClosureMode
from cairn.dispatcher.ledger.store import ContainerLedger, FileLedger, encode_document
from cairn.dispatcher.ledger.v4lite import V4Error, note_prompt, prepare_turn_document
from cairn.dispatcher.ledger.watch import LedgerWatch
LOG = logging.getLogger(__name__)

V4LiteGate = Literal["off", "shadow", "enforce"]

LEDGER_PATH = "/home/kali/workspace/.cairn/hypothesis-ledger.json"
PROMPT_GROUP = "round5-ledger"
# round5-shortjson 与本组逐字节共享 bootstrap/explore/reason，只把 Conclude 换成
# 单合同（终局 JSON + 极简 attempt 登记）。A/B 只差这一份 prompt。
PROMPT_GROUPS = ("round5-ledger", "round5-shortjson")


class LedgerMisconfigured(ValueError):
    pass


class LedgerSettings(BaseModel):
    task: str
    path: str = LEDGER_PATH
    policy_version: str = LABEL
    result_closure: ResultClosureMode = RESULT_CLOSURE_OFF
    v4lite_gate: V4LiteGate = "off"
    v4lite_focus: str | None = None
    # 实验消融，不是新的 gate。False：不创建义务、不分类、不裁定、不调用 Closure Planner。
    # 默认 True，gate 仍按 off/shadow/enforce 工作。
    closure_obligations: bool = True

    @field_validator("policy_version")
    @classmethod
    def check_policy(cls, value: str) -> str:
        if value not in ACCEPTED_SCHEMAS:
            raise ValueError(f"policy_version 必须是 {sorted(ACCEPTED_SCHEMAS)} 之一")
        return value

    @field_validator("v4lite_focus")
    @classmethod
    def blank_focus_is_unset(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = value.strip()
        return text or None

    def note_injection(self, chars: int, hypotheses: int, *, revision: int | None = None) -> None:
        # 进程内 mutable 观测 stash（沿用 RecoverySettings.gate 的 object.__setattr__ 模式）。
        lock = self._observation_lock()
        with lock:
            observations = getattr(self, "_observations", None)
            if observations is None:
                observations = {}
                object.__setattr__(self, "_observations", observations)
            row = observations.setdefault("injections", {"count": 0, "chars_total": 0, "chars_max": 0})
            row["count"] += 1
            row["chars_total"] += chars
            row["chars_max"] = max(row["chars_max"], chars)
            observations.setdefault("hypotheses_at_injection", []).append(hypotheses)
        event = {"kind": "injection", "chars": chars, "hypotheses": hypotheses}
        if revision is not None:
            event["revision"] = revision
        self._emit_observation(event)

    def observations(self) -> dict:
        lock = self._observation_lock()
        with lock:
            observations = getattr(self, "_observations", None) or {}
            return {key: (list(value) if isinstance(value, list) else dict(value))
                    for key, value in observations.items()}

    def _observation_lock(self) -> threading.Lock:
        lock = getattr(self, "_observation_lock_instance", None)
        if lock is None:
            lock = threading.Lock()
            object.__setattr__(self, "_observation_lock_instance", lock)
        return lock

    def bind_observer(self, callback) -> None:
        """dispatcher 进程把观测事件引流到 run 目录（entry.py 接线）。

        callback 接收 dict（含 "kind"），异常被吞掉只计数——观测失败不得影响
        会话与台账本身。
        """
        with self._observation_lock():
            object.__setattr__(self, "_observer", callback)
            object.__setattr__(self, "_observer_errors", 0)

    def _emit_observation(self, event: dict) -> None:
        callback = getattr(self, "_observer", None)
        if callback is None:
            return
        try:
            callback(event)
        except Exception:
            errors = getattr(self, "_observer_errors", 0) + 1
            object.__setattr__(self, "_observer_errors", errors)

    def note_watch_delta(self, delta: dict) -> None:
        """watch 在每次提交/摘要后推送增量（turns/blocks/ops/store_failures/bytes）。"""
        row = {"kind": "watch_delta", **delta}
        with self._observation_lock():
            totals = getattr(self, "_watch_totals", None)
            if totals is None:
                totals = {}
                object.__setattr__(self, "_watch_totals", totals)
            for key, value in delta.items():
                if isinstance(value, (int, float)) and key != "session_id":
                    totals[key] = totals.get(key, 0) + value
        self._emit_observation(row)

    def note_closure_judgment(self, row: dict) -> None:
        """一次闭环裁定的 append-only 记录，按 closure_id 归并由分析侧完成。

        文档里的 judged_prompt / last_judgment 会被并发 watch 的整篇
        replace_document 覆盖，只有这条观测通道不会丢历史裁定。
        """
        self._emit_observation({"kind": "closure_judgment", **row})

    def observations(self) -> dict:
        lock = self._observation_lock()
        with lock:
            observations = getattr(self, "_observations", None) or {}
            result = {key: (list(value) if isinstance(value, list) else dict(value))
                      for key, value in observations.items()}
            for extra in ("_watch_totals", "_observer_errors"):
                value = getattr(self, extra, None)
                if value:
                    result[extra.strip("_")] = dict(value) if isinstance(value, dict) else value
            return result


def ledger_settings(config) -> LedgerSettings | None:
    return None if config is None else config.runtime.hypothesis_ledger


def open_ledger(settings: LedgerSettings, manager, container_name: str):
    """按执行模式选择后端：容器管理器有字节原语时走容器工作区文件。"""
    if hasattr(manager, "read_bytes") and hasattr(manager, "replace_file"):
        return ContainerLedger(manager, container_name, settings.path, task_id=settings.task)
    return FileLedger(Path(settings.path), task_id=settings.task)


def _writer_role(snapshot: dict | None) -> str:
    phase = "" if snapshot is None else str(snapshot.get("phase") or "")
    if phase.startswith("reason"):
        return "reason"
    return "explore"


def _phase_epoch(store, snapshot: dict | None) -> int | None:
    """任务开始时的阶段号。有项目门时把它接到这条台账的写入通道上。"""
    from cairn.dispatcher.collaboration.phase import project_gate
    from cairn.dispatcher.ledger.propagate import bind_phase, hub_for

    project_id = None if snapshot is None else snapshot.get("task_id")
    gate = project_gate(str(project_id)) if project_id else None
    if gate is None:
        gate = getattr(hub_for(store), "gate", None)
    if gate is None:
        return None
    bind_phase(store, gate)
    return gate.epoch


def _require_prompt_group(config) -> None:
    if config.runtime.prompt_group not in PROMPT_GROUPS:
        raise LedgerMisconfigured(
            f"hypothesis_ledger 需要 prompt_group 属于 {PROMPT_GROUPS}，当前 {config.runtime.prompt_group!r}")


def ledger_replacement(
    config, manager, container_name: str, *, snapshot: dict | None = None,
    plain: bool = False, classify: bool = True,
) -> str:
    """渲染 {hypothesis_ledger} 替换值：当前假设、尝试、证据引用与最近 revision。

    plain=True 只渲染台账本体，不附加按回合选择的 Turn 策略（classify / free）。
    短合同臂的 Conclude 用这个模式：它只该输出终局 JSON + 极简 attempt，
    Turn 策略会把维护操作重新塞回同一条消息，A/B 就不只差 Conclude 合同了。

    snapshot（可选 dict）记录本次快照的可观测字段：visible/committed revision 与
    起止时间。load 在 per-path 锁内执行，因此任何在快照开始前已完成的 commit
    都会出现在读到的文档里——commit(N) happens-before snapshot ⇒ visible >= N。
    """
    settings = ledger_settings(config)
    if settings is None:
        raise LedgerMisconfigured("未配置 hypothesis_ledger 时模板不应包含 ledger 占位符")
    _require_prompt_group(config)
    started_ns = time.time_ns()
    store = open_ledger(settings, manager, container_name)
    document = store.load()
    if plain or settings.v4lite_gate == "off":
        section = render_ledger_section(document, path=settings.path)
    else:
        before = encode_document(document)
        try:
            prepare_turn_document(
                document, gate=settings.v4lite_gate, focus=settings.v4lite_focus, now_ns=started_ns,
                obligations=settings.closure_obligations,
            )
        except V4Error as exc:
            raise LedgerMisconfigured(f"v4lite focus {settings.v4lite_focus!r}: {exc.detail}") from exc
        section = render_planner_section(
            document, path=settings.path, classify=classify,
            closure_obligations=settings.closure_obligations,
        )
        note_prompt(document)
        if encode_document(document) != before:
            from cairn.dispatcher.ledger.propagate import replace_under_gate

            replace_under_gate(store, document, _phase_epoch(store, snapshot))
        pending = 0
        closure_id = None
        for row in (document.get("obligations") or {}).values():
            if row.get("status") == "open":
                closure_id = row.get("closure_id")
                pending = sum(1 for target in row.get("targets") or [] if target.get("state") == "pending")
        settings._emit_observation({
            "kind": "v4lite_prompt",
            "gate": settings.v4lite_gate,
            "focus": settings.v4lite_focus,
            "closure_obligations": settings.closure_obligations,
            "closure_id": closure_id,
            "pending": pending,
        })
    visible = int(document.get("revision") or 0)
    committed = int(store.load().get("revision") or 0)
    finished_ns = time.time_ns()
    settings.note_injection(len(section), len(document.get("hypotheses") or {}), revision=visible)
    if snapshot is not None:
        snapshot.update({
            "ledger_revision_visible": visible,
            "ledger_revision_committed_at_snapshot": committed,
            "latest_committed_revision": committed,
            "prompt_snapshot_started_ns": started_ns,
            "prompt_snapshot_finished_ns": finished_ns,
            "prompt_snapshot_started_at": _utc_iso(started_ns),
            "prompt_snapshot_finished_at": _utc_iso(finished_ns),
        })
    return section


def maybe_ledger_replacement(config, manager, container_name: str) -> dict[str, str]:
    """渲染替换表；未配置时为空表。模板含占位符而未配置时抛错（fail-closed）。"""
    settings = ledger_settings(config)
    if settings is None:
        return {}
    return {"hypothesis_ledger": ledger_replacement(config, manager, container_name)}


def start_ledger_watch(
    config,
    manager,
    container_name: str,
    worker_id: str | None = None,
    prompt_snapshot: dict | None = None,
) -> LedgerWatch | None:
    settings = ledger_settings(config)
    if settings is None:
        return None
    _require_prompt_group(config)
    store = open_ledger(settings, manager, container_name)
    watch = LedgerWatch(
        store, settings=settings, worker_id=worker_id,
        phase_epoch=_phase_epoch(store, prompt_snapshot),
        writer_role=_writer_role(prompt_snapshot),
    )
    _install_pi_extension(config, manager, container_name, worker_id)
    if worker_id:
        # 会话开始时的全量注入已经包含当前版本。游标必须取 prompt 实际注入的
        # revision：若此处重读 store，渲染后才 commit 的 revision 会被误标为
        # 已见，该 session 就收不到这段增量的下一次边界通知。
        if prompt_snapshot is not None and prompt_snapshot.get("ledger_revision_visible") is not None:
            acknowledged = int(prompt_snapshot["ledger_revision_visible"])
        else:
            acknowledged = int(store.load().get("revision") or 0)
        hub_for(store).acknowledge(worker_id, acknowledged)
    _emit_prompt_snapshot(settings, worker_id, prompt_snapshot)
    return watch


def _emit_prompt_snapshot(settings: LedgerSettings, worker_id: str | None, snapshot: dict | None) -> None:
    """每个新 task/session 的台账快照可观测性；诊断事件不升级为 run failure。"""
    if snapshot is None or snapshot.get("ledger_revision_visible") is None:
        return
    event = {
        "kind": "prompt_ledger_snapshot",
        "worker_id": worker_id,
        "ledger_revision_visible": snapshot["ledger_revision_visible"],
        "ledger_revision_committed_at_snapshot": snapshot.get("ledger_revision_committed_at_snapshot"),
        "prompt_snapshot_started_at": snapshot.get("prompt_snapshot_started_at"),
        "prompt_snapshot_finished_at": snapshot.get("prompt_snapshot_finished_at"),
    }
    for key in ("task_id", "intent_id", "phase"):
        if snapshot.get(key) is not None:
            event[key] = snapshot[key]
    settings._emit_observation(event)
    committed = snapshot.get("ledger_revision_committed_at_snapshot")
    if committed is not None and int(committed) < int(snapshot["ledger_revision_visible"]):
        # committed 回退只可能来自损坏重置或外部写者，正常路径不可达。
        settings._emit_observation({
            "kind": "ledger_snapshot_diagnostic",
            "reason": "committed_revision_behind_visible",
            "worker_id": worker_id,
            "ledger_revision_visible": snapshot["ledger_revision_visible"],
            "ledger_revision_committed_at_snapshot": committed,
        })


def _utc_iso(nanos: int) -> str:
    moment = datetime.fromtimestamp(nanos / 1e9, tz=timezone.utc)
    return moment.isoformat(timespec="milliseconds")


def _worker_env(config, worker_id: str | None) -> dict:
    if not worker_id:
        return {}
    for worker in getattr(config, "workers", []):
        if getattr(worker, "name", None) == worker_id:
            return dict(getattr(worker, "env", {}) or {})
    return {}


def _install_pi_extension(config, manager, container_name: str, worker_id: str | None) -> None:
    """把只读台账扩展装进容器（worker env 设了 CAIRN_PI_EXTENSION 时）。

    安装失败只降级：没有扩展时 Worker 仍可用围栏写入和自己读台账文件，
    但失去 pi 进程内的 ledger_read_changes 工具与 steer 通知。
    """
    extension_path = _worker_env(config, worker_id).get(PI_EXTENSION_ENV)
    if not extension_path or not hasattr(manager, "replace_file"):
        return
    try:
        source = (Path(__file__).with_name("pi_extension.ts")).read_text(encoding="utf-8")
        manager.replace_file(container_name, extension_path, source)
    except Exception:
        LOG.exception("ledger pi extension install failed container=%s", container_name)


class CompositeWatch:
    """recovery 与 ledger 同时启用时的组合（round5/round4 不共存的防御性实现）。"""

    def __init__(self, recovery, ledger: LedgerWatch):
        self._recovery = recovery
        self._ledger = ledger

    @property
    def failure(self):
        return self._recovery.failure

    @property
    def stats(self):
        return self._ledger.stats

    def settle_reason_writes(self, *, contract_valid: bool) -> dict:
        return self._ledger.settle_reason_writes(contract_valid=contract_valid)

    def feed_text(self, text: str) -> bool:
        try:
            self._ledger.feed_text(text)
        except Exception:
            LOG.exception("ledger watch failed")
        return self._recovery.feed_text(text)
