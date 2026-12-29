from __future__ import annotations

import json
from importlib import resources
from typing import Any


# 组只覆盖自己改过的模板；缺的资源回落到这个基线组。round5-shortjson 因此
# 与 round5-ledger 逐字节共享 bootstrap/explore/reason，A/B 只差 Conclude 一份。
PROMPT_GROUP_FALLBACK = {"round5-shortjson": "round5-ledger"}


def resolve_prompt_file(group: str, name: str, root=None):
    """返回 load_prompt 会读的文件，以及该文件所在的组。

    root 只给测试换一套目录。缺文件时仍返回候选路径，读的时候再失败。
    """
    base = resources.files("cairn.dispatcher.prompts") if root is None else root
    candidate = base.joinpath(group).joinpath(name)
    if candidate.is_file():
        return candidate, group
    fallback = PROMPT_GROUP_FALLBACK.get(group)
    if fallback:
        return base.joinpath(fallback).joinpath(name), fallback
    return candidate, group


def load_prompt(group: str, name: str) -> str:
    path, _source = resolve_prompt_file(group, name)
    return path.read_text(encoding="utf-8")


def render_prompt(template: str, replacements: dict[str, str]) -> str:
    text = template
    for key, value in replacements.items():
        text = text.replace("{" + key + "}", value)
    return text


def format_fact_ids(fact_ids: list[str]) -> str:
    return format_json_block(fact_ids)


def format_open_intents(intents: list[dict[str, Any]]) -> str:
    return format_json_block(intents)


def format_hints(hints: list[dict[str, Any]]) -> str:
    return format_json_block(hints)


def format_json_block(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)
