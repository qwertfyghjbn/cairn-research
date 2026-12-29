"""round4 四臂。未配置 recovery 时调度器保持原行为。"""

from __future__ import annotations

from dataclasses import dataclass

ARMS = ("a0", "a1", "a2", "a3")
INJECTED_SESSION_FAILURE = "injected_session_failure"
INJECTED_OUTCOME = f"failed:{INJECTED_SESSION_FAILURE}"
JOURNAL_TURN_LIMIT = 20
JOURNAL_PATH = "/home/kali/workspace/.cairn/journal.jsonl"
FACT_PROMPT_GROUP = "round4-fact"
FACT_PROMPT_GROUP_V2 = "round4-fact-v2"


@dataclass(frozen=True, slots=True)
class ArmCapabilities:
    arm: str
    journal: bool
    fact_commit: bool
    kill: bool


def capabilities(arm: str) -> ArmCapabilities:
    if arm not in ARMS:
        raise ValueError(f"未知 recovery 臂：{arm}")
    return ArmCapabilities(
        arm=arm,
        journal=arm in {"a1", "a3"},
        fact_commit=arm in {"a2", "a3"},
        kill=True,
    )


def prompt_group_for(arm: str, configured: str, fact_commit_version: str = "v1") -> str:
    """A2/A3 使用 fact-commit 提示组。A0/A1 沿用 campaign 原提示组。"""
    if fact_commit_version not in {"v1", "v2"}:
        raise ValueError(f"未知 fact-commit 版本：{fact_commit_version}")
    if capabilities(arm).fact_commit:
        if fact_commit_version == "v2":
            return FACT_PROMPT_GROUP_V2
        return FACT_PROMPT_GROUP
    return configured
