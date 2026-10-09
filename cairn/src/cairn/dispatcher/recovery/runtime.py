"""把 recovery 接到一次 worker 进程：提示、journal 存储、turn 监视。"""

from __future__ import annotations

from pathlib import Path

from cairn.dispatcher.prompting import load_prompt, render_prompt
from cairn.dispatcher.recovery.arms import capabilities
from cairn.dispatcher.recovery.journal import JournalFile, JournalStore, decode_turns, encode_turn, tail_turns
from cairn.dispatcher.recovery.prompt import format_committed_facts, prepend_journal, select_prompt_group
from cairn.dispatcher.recovery.settings import RecoverySettings, make_watch
from cairn.dispatcher.recovery.watch import RecoveryWatch


class ContainerJournal:
    def __init__(self, manager, container_name: str, path: str, limit: int):
        self._manager = manager
        self._container_name = container_name
        self._path = path
        self._limit = limit

    def append(self, record: dict) -> None:
        self._manager.append_bytes(self._container_name, self._path, encode_turn(record))

    def tail(self):
        return tail_turns(decode_turns(self._manager.read_bytes(self._container_name, self._path)), self._limit)


def open_journal(settings: RecoverySettings, manager, container_name: str) -> JournalStore | None:
    if not capabilities(settings.arm).journal:
        return None
    if hasattr(manager, "append_bytes") and hasattr(manager, "read_bytes"):
        return ContainerJournal(manager, container_name, settings.journal_path, settings.turn_limit)
    return JournalFile(Path(settings.journal_path), limit=settings.turn_limit)


def render_recovery_prompt(config, filename: str, replacements: dict[str, str], project, manager, container_name: str) -> str:
    from cairn.dispatcher.ledger.prompt import assert_prompt_clean
    from cairn.dispatcher.ledger.runtime import PROMPT_GROUP as LEDGER_PROMPT_GROUP
    from cairn.dispatcher.ledger.runtime import ledger_replacement

    recovery = config.runtime.recovery
    arm = None if recovery is None else recovery.arm
    if config.runtime.hypothesis_ledger is not None and config.runtime.prompt_group != LEDGER_PROMPT_GROUP:
        raise ValueError(
            f"hypothesis_ledger 需要 prompt_group={LEDGER_PROMPT_GROUP}，当前 {config.runtime.prompt_group!r}")
    template = load_prompt(select_prompt_group(arm, config.runtime.prompt_group), filename)
    if config.runtime.hypothesis_ledger is not None:
        # 禁词门禁只作用于 B1 静态指令模板（v2.1 A2）：台账内容、任务输入、
        # 历史消息与工具输出是动态材料，不扫——held-out 题正当含有这些词时，
        # 扫动态内容会拒绝 Agent 的正当推理记录或令渲染失败。
        assert_prompt_clean(template)
    values = dict(replacements)
    if "{committed_facts}" in template:
        facts = [] if project is None else project.facts
        values["committed_facts"] = format_committed_facts(facts)
    if "{hypothesis_ledger}" in template:
        if config.runtime.hypothesis_ledger is None:
            raise ValueError("模板含 {hypothesis_ledger} 但未配置 hypothesis_ledger")
        values["hypothesis_ledger"] = ledger_replacement(config, manager, container_name)
    text = render_prompt(template, values)
    if recovery is None:
        return text
    return prepend_journal(
        recovery.arm,
        text,
        open_journal(recovery, manager, container_name),
        conclude=filename.endswith("conclude.md"),
    )


def fact_committer(client, project_id: str, creator: str):
    def commit(description: str) -> str:
        result = client.commit_fact(project_id, creator, description)
        if not result.ok or not isinstance(result.data, dict) or not isinstance(result.data.get("id"), str):
            raise RuntimeError(result.text or "fact commit failed")
        return result.data["id"]

    return commit


def start_watch(config, manager, container_name: str, commit_fact):
    from cairn.dispatcher.ledger.runtime import CompositeWatch, start_ledger_watch

    ledger = start_ledger_watch(config, manager, container_name)
    recovery = config.runtime.recovery
    if recovery is None:
        return ledger
    watch = make_watch(recovery, open_journal(recovery, manager, container_name), commit_fact)
    if ledger is None:
        return watch
    return CompositeWatch(watch, ledger)
