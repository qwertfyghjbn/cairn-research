"""从 assistant 文本里解析 fact-commit 侧信道。不合规则拒绝，不抛给会话。"""

from __future__ import annotations

import json
from dataclasses import dataclass

MAX_DESCRIPTION_CHARS = 4000


@dataclass(frozen=True, slots=True)
class AcceptedFact:
    description: str


@dataclass(frozen=True, slots=True)
class RejectedFact:
    reason: str


def parse_fact_commits(text: str) -> tuple[list[AcceptedFact], list[RejectedFact]]:
    accepted: list[AcceptedFact] = []
    rejected: list[RejectedFact] = []
    for raw in _json_objects(text):
        try:
            value = json.loads(raw)
        except json.JSONDecodeError:
            rejected.append(RejectedFact("invalid_json"))
            continue
        if not isinstance(value, dict) or "fact_commit" not in value:
            continue
        commit = value["fact_commit"]
        if not isinstance(commit, dict):
            rejected.append(RejectedFact("fact_commit_not_object"))
            continue
        description = commit.get("description")
        if not isinstance(description, str) or not description.strip():
            rejected.append(RejectedFact("empty_description"))
            continue
        if len(description) > MAX_DESCRIPTION_CHARS:
            rejected.append(RejectedFact("description_too_long"))
            continue
        accepted.append(AcceptedFact(description.strip()))
    return accepted, rejected


def _json_objects(text: str) -> list[str]:
    objects: list[str] = []
    start: int | None = None
    depth = 0
    in_string = False
    escape = False
    for index, char in enumerate(text):
        if start is None:
            if char == "{":
                start = index
                depth = 1
                in_string = False
                escape = False
            continue
        if in_string:
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                objects.append(text[start : index + 1])
                start = None
    return objects
