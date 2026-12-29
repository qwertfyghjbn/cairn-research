"""把 recovery 接到一次 worker 进程：提示、journal 存储、turn 监视。"""

from __future__ import annotations

from pathlib import Path

from cairn.dispatcher.prompting import load_prompt, render_prompt
from cairn.dispatcher.recovery.arms import capabilities
from cairn.dispatcher.recovery.journal import JournalFile, JournalStore, decode_turns, encode_turn, tail_turns
from cairn.dispatcher.recovery.prompt import (
    format_committed_facts,
    format_committed_facts_v2,
    prepend_journal,
    select_prompt_group,
)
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


def render_recovery_prompt(
    config,
    filename: str,
    replacements: dict[str, str],
    project,
    manager,
    container_name: str,
    ledger_snapshot: dict | None = None,
) -> str:
    from cairn.dispatcher.ledger.prompt import assert_prompt_clean
    from cairn.dispatcher.ledger.runtime import PROMPT_GROUP as LEDGER_PROMPT_GROUP
    from cairn.dispatcher.ledger.runtime import PROMPT_GROUPS as LEDGER_PROMPT_GROUPS
    from cairn.dispatcher.ledger.runtime import ledger_replacement

    SHORT_JSON_GROUP = "round5-shortjson"
    recovery = config.runtime.recovery
    arm = None if recovery is None else recovery.arm
    version = "v1" if recovery is None else recovery.fact_commit_version
    if config.runtime.hypothesis_ledger is not None and config.runtime.prompt_group not in LEDGER_PROMPT_GROUPS:
        raise ValueError(
            f"hypothesis_ledger 需要 prompt_group 属于 {LEDGER_PROMPT_GROUPS}，当前 {config.runtime.prompt_group!r}")
    template = load_prompt(select_prompt_group(arm, config.runtime.prompt_group, version), filename)
    if config.runtime.hypothesis_ledger is not None:
        from cairn.dispatcher.ledger.result_closure import closure_addon

        # gate 打开时，写入说明由 planner 按本回合状态选择。这里不再把阶段附加段接在后面。
        if config.runtime.hypothesis_ledger.v4lite_gate == "off":
            # 禁词门禁只作用于静态指令（模板与 Result Closure 策略）。台账内容、
            # 任务输入、历史消息与工具输出是动态材料，不扫——held-out 题正当含有
            # 这些词时，扫动态内容会拒绝 Agent 的正当推理记录或令渲染失败。
            addon = closure_addon(config.runtime.hypothesis_ledger.result_closure, filename)
            assert_prompt_clean(template + addon)
            template = template + addon
        else:
            assert_prompt_clean(template)
    values = dict(replacements)
    if "{committed_facts}" in template:
        facts = [] if project is None else project.facts
        formatter = format_committed_facts_v2 if version == "v2" else format_committed_facts
        values["committed_facts"] = formatter(facts)
    if "{hypothesis_ledger}" in template:
        if config.runtime.hypothesis_ledger is None:
            raise ValueError("模板含 {hypothesis_ledger} 但未配置 hypothesis_ledger")
        # 短合同臂的 Conclude 只输出终局 JSON + 极简 attempt；Turn 策略（classify /
        # free）会把维护操作重新压进同一条消息，A/B 就不再只差 Conclude。
        values["hypothesis_ledger"] = ledger_replacement(
            config, manager, container_name, snapshot=ledger_snapshot,
            plain=(SHORT_JSON_GROUP == config.runtime.prompt_group and filename == "explore_conclude.md"),
            # Reason 只读 Closure。分类命令仍留给 Planner 和 Worker。
            classify=filename != "reason.md",
        )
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
    def commit(payload) -> str:
        if isinstance(payload, str):
            description = payload
            state = None
        else:
            description = payload.description
            state = payload
        result = client.commit_fact(project_id, creator, description, state=state)
        if not result.ok or not isinstance(result.data, dict) or not isinstance(result.data.get("id"), str):
            raise RuntimeError(result.text or "fact commit failed")
        return result.data["id"]

    return commit


def start_watch(
    config,
    manager,
    container_name: str,
    commit_fact,
    worker_id: str | None = None,
    prompt_snapshot: dict | None = None,
):
    from cairn.dispatcher.ledger.runtime import CompositeWatch, start_ledger_watch

    ledger = start_ledger_watch(
        config, manager, container_name, worker_id=worker_id, prompt_snapshot=prompt_snapshot,
    )
    recovery = config.runtime.recovery
    if recovery is None:
        return ledger
    watch = make_watch(recovery, open_journal(recovery, manager, container_name), commit_fact)
    if ledger is None:
        return watch
    return CompositeWatch(watch, ledger)
