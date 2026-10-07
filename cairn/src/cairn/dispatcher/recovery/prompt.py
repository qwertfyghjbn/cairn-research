"""按臂组装会话提示。A2/A3 改提示组；A1/A3 在新会话前注入 journal 尾部。"""

from __future__ import annotations

import json

from cairn.dispatcher.recovery.arms import capabilities, prompt_group_for
from cairn.dispatcher.recovery.journal import JournalStore, journal_preamble


def select_prompt_group(arm: str | None, configured: str) -> str:
    if arm is None:
        return configured
    return prompt_group_for(arm, configured)


def format_committed_facts(facts: list) -> str:
    rows = []
    for fact in facts:
        fact_id = fact.id if hasattr(fact, "id") else fact["id"]
        if fact_id in {"origin", "goal"}:
            continue
        description = fact.description if hasattr(fact, "description") else fact["description"]
        rows.append({"description": description, "id": fact_id})
    return json.dumps(rows, ensure_ascii=False, indent=2)


def prepend_journal(arm: str, prompt: str, journal: JournalStore | None, *, conclude: bool) -> str:
    if conclude or journal is None or not capabilities(arm).journal:
        return prompt
    tail = journal.tail()
    if not tail.turns:
        return prompt
    return journal_preamble(tail) + "\n\n" + prompt
