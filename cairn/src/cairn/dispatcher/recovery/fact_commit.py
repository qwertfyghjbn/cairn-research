"""从 assistant 文本里解析 fact-commit 侧信道。不合规则拒绝，不抛给会话。"""

from __future__ import annotations

import json
from dataclasses import dataclass

MAX_DESCRIPTION_CHARS = 4000
MAX_EVIDENCE_CHARS = 2000


@dataclass(frozen=True, slots=True)
class AcceptedFact:
    description: str


@dataclass(frozen=True, slots=True)
class CommitState:
    """v2 提交。verification 由系统决定，不复制模型的 status。"""

    description: str
    verification: str
    claim: str
    evidence: str | None
    promotion_rejected: str | None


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


def parse_fact_commits_v2(text: str) -> tuple[list[CommitState], list[RejectedFact]]:
    """允许未验证中间信息。模型写的 verified 只记成 claim，不升成 verification。"""
    accepted: list[CommitState] = []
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
        state, reason = _commit_state(commit)
        if reason is not None or state is None:
            rejected.append(RejectedFact(reason or "invalid_commit"))
            continue
        accepted.append(state)
    return accepted, rejected


def _commit_state(commit: dict) -> tuple[CommitState | None, str | None]:
    description = commit.get("description")
    if not isinstance(description, str) or not description.strip():
        return None, "empty_description"
    if len(description) > MAX_DESCRIPTION_CHARS:
        return None, "description_too_long"
    if "status" in commit:
        status = commit["status"]
        if status not in {"unverified", "verified"}:
            return None, "invalid_status"
        claim = status
    else:
        claim = "unverified"
    evidence: str | None = None
    if "evidence" in commit and commit["evidence"] is not None:
        raw_evidence = commit["evidence"]
        if not isinstance(raw_evidence, str):
            return None, "invalid_evidence"
        stripped = raw_evidence.strip()
        if stripped:
            if len(stripped) > MAX_EVIDENCE_CHARS:
                return None, "evidence_too_long"
            evidence = stripped
    promotion_rejected = None
    if claim == "verified":
        promotion_rejected = "missing_evidence" if evidence is None else "label_is_not_evidence"
    return CommitState(
        description=description.strip(),
        verification="unverified",
        claim=claim,
        evidence=evidence,
        promotion_rejected=promotion_rejected,
    ), None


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
