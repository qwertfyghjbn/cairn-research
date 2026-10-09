"""台账三组件接到一次 worker 进程：settings、注入渲染、watch 组合。

与 round4 recovery 完全正交：hypothesis_ledger 块独立配置；两机制可各自
开关（round5 B1 在 recovery=None 下运行；合并轮留待各自验证之后）。
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path

from pydantic import BaseModel, field_validator

from cairn.dispatcher.ledger.document import LABEL
from cairn.dispatcher.ledger.prompt import render_ledger_section
from cairn.dispatcher.ledger.store import ContainerLedger, FileLedger
from cairn.dispatcher.ledger.watch import LedgerWatch

LOG = logging.getLogger(__name__)

LEDGER_PATH = "/home/kali/workspace/.cairn/hypothesis-ledger.json"
PROMPT_GROUP = "round5-ledger"


class LedgerMisconfigured(ValueError):
    pass


class LedgerSettings(BaseModel):
    task: str
    path: str = LEDGER_PATH
    policy_version: str = LABEL

    @field_validator("policy_version")
    @classmethod
    def check_policy(cls, value: str) -> str:
        if value != LABEL:
            raise ValueError(f"policy_version 必须是 {LABEL}")
        return value

    def note_injection(self, chars: int, hypotheses: int) -> None:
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


def ledger_settings(config) -> LedgerSettings | None:
    return None if config is None else config.runtime.hypothesis_ledger


def open_ledger(settings: LedgerSettings, manager, container_name: str):
    """按执行模式选择后端：容器管理器有字节原语时走容器工作区文件。"""
    if hasattr(manager, "read_bytes") and hasattr(manager, "replace_file"):
        return ContainerLedger(manager, container_name, settings.path, task_id=settings.task)
    return FileLedger(Path(settings.path), task_id=settings.task)


def _require_prompt_group(config) -> None:
    if config.runtime.prompt_group != PROMPT_GROUP:
        raise LedgerMisconfigured(
            f"hypothesis_ledger 需要 prompt_group={PROMPT_GROUP}，当前 {config.runtime.prompt_group!r}")


def ledger_replacement(config, manager, container_name: str) -> str:
    """渲染 {hypothesis_ledger} 替换值：全量当前台账 + 上一 session 结论摘要。"""
    settings = ledger_settings(config)
    if settings is None:
        raise LedgerMisconfigured("未配置 hypothesis_ledger 时模板不应包含 ledger 占位符")
    _require_prompt_group(config)
    document = open_ledger(settings, manager, container_name).load()
    section = render_ledger_section(document, path=settings.path)
    settings.note_injection(len(section), len(document.get("hypotheses") or {}))
    return section


def maybe_ledger_replacement(config, manager, container_name: str) -> dict[str, str]:
    """渲染替换表；未配置时为空表。模板含占位符而未配置时抛错（fail-closed）。"""
    settings = ledger_settings(config)
    if settings is None:
        return {}
    return {"hypothesis_ledger": ledger_replacement(config, manager, container_name)}


def start_ledger_watch(config, manager, container_name: str) -> LedgerWatch | None:
    settings = ledger_settings(config)
    if settings is None:
        return None
    _require_prompt_group(config)
    return LedgerWatch(open_ledger(settings, manager, container_name))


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

    def feed_text(self, text: str) -> bool:
        try:
            self._ledger.feed_text(text)
        except Exception:
            LOG.exception("ledger watch failed")
        return self._recovery.feed_text(text)
