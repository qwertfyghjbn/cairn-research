"""Ledger 重规划影子记录。

只比较上一轮已经见过的台账和这一轮读到的台账。第一次见到某份台账时建立基线，
不把历史上已经存在的终态 Attempt 当成新候选。不写台账，不派发 Reason。
"""

from __future__ import annotations

import json
from pathlib import Path

TERMINAL_ATTEMPTS = frozenset({"SUCCESS", "FAILED", "INFEASIBLE"})


def read_configured_ledger(config, manager, project_id: str) -> dict | None:
    """调度轮询用的只读入口。没有台账配置、文件不存在或读失败时返回 None。"""
    runtime = getattr(config, "runtime", None)
    settings = None if runtime is None else getattr(runtime, "hypothesis_ledger", None)
    if settings is None or manager is None:
        return None
    path = getattr(settings, "path", None)
    if not isinstance(path, str) or not path:
        return None
    try:
        if hasattr(manager, "read_bytes") and hasattr(manager, "container_name"):
            raw = manager.read_bytes(manager.container_name(project_id), path)
        else:
            file_path = Path(path)
            if not file_path.is_file():
                return None
            raw = file_path.read_bytes()
    except Exception:
        return None
    if not raw or not raw.strip():
        return None
    try:
        document = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError):
        return None
    return document if isinstance(document, dict) else None


def observe_ledger(previous: dict | None, document: dict, *, open_intents: list[str],
                   observed_ns: int) -> dict:
    current = _view(document)
    if previous is None:
        return {
            "baseline": current,
            "observed_ns": observed_ns,
            "candidate_count": 0,
            "open_intents": list(open_intents),
            "candidates": [],
        }
    candidates = _diff(previous, current, open_intents=open_intents, observed_ns=observed_ns)
    return {
        "baseline": current,
        "observed_ns": observed_ns,
        "candidate_count": len(candidates),
        "open_intents": list(open_intents),
        "candidates": candidates,
    }


def _view(document: dict) -> dict:
    rows = {}
    hypotheses = document.get("hypotheses") or {}
    if not isinstance(hypotheses, dict):
        return rows
    for hypothesis_id, hypothesis in hypotheses.items():
        if not isinstance(hypothesis, dict):
            continue
        attempts = {}
        raw_attempts = hypothesis.get("attempts") or {}
        if isinstance(raw_attempts, dict):
            for attempt_id, attempt in raw_attempts.items():
                if isinstance(attempt, dict):
                    attempts[attempt_id] = {
                        "status": attempt.get("status"),
                        "written_ns": _written_ns(attempt),
                    }
        rows[hypothesis_id] = {
            "status": hypothesis.get("status"),
            "next": _text(hypothesis.get("next_discriminating_experiment")),
            "written_ns": _written_ns(hypothesis),
            "attempts": attempts,
        }
    return rows


def _diff(previous: dict, current: dict, *, open_intents: list[str], observed_ns: int) -> list[dict]:
    found = []
    for hypothesis_id, row in current.items():
        if not isinstance(row, dict) or "attempts" not in row:
            continue
        before = previous.get(hypothesis_id)
        if before is None:
            found.extend(_new_row(hypothesis_id, row, open_intents=open_intents, observed_ns=observed_ns))
            continue
        if before.get("status") != row.get("status"):
            found.append(_candidate(
                "status", hypothesis_id, None, before.get("status"), row.get("status"),
                written_ns=row.get("written_ns"), open_intents=open_intents, observed_ns=observed_ns,
            ))
        if before.get("next") != row.get("next"):
            found.append(_candidate(
                "next", hypothesis_id, None, before.get("next"), row.get("next"),
                written_ns=row.get("written_ns"), open_intents=open_intents, observed_ns=observed_ns,
            ))
        for attempt_id, attempt in row["attempts"].items():
            old = (before.get("attempts") or {}).get(attempt_id)
            status = attempt.get("status")
            if status not in TERMINAL_ATTEMPTS:
                continue
            if old is not None and old.get("status") == status:
                continue
            if old is not None and old.get("status") in TERMINAL_ATTEMPTS:
                continue
            found.append(_candidate(
                "attempt", hypothesis_id, attempt_id,
                None if old is None else old.get("status"), status,
                written_ns=attempt.get("written_ns"), open_intents=open_intents, observed_ns=observed_ns,
            ))
    return found


def _new_row(hypothesis_id: str, row: dict, *, open_intents: list[str], observed_ns: int) -> list[dict]:
    """新行只保留已经终态的 Attempt，以及一出现就不是 OPEN 的状态。

    新建的 OPEN 假设自带 next，那是登记，不是既有 next 的实质变化。
    """
    found = []
    if row.get("status") not in (None, "OPEN"):
        found.append(_candidate(
            "status", hypothesis_id, None, None, row.get("status"),
            written_ns=row.get("written_ns"), open_intents=open_intents, observed_ns=observed_ns,
        ))
    for attempt_id, attempt in row["attempts"].items():
        if attempt.get("status") in TERMINAL_ATTEMPTS:
            found.append(_candidate(
                "attempt", hypothesis_id, attempt_id, None, attempt.get("status"),
                written_ns=attempt.get("written_ns"), open_intents=open_intents, observed_ns=observed_ns,
            ))
    return found


def _candidate(kind: str, hypothesis_id: str, attempt_id: str | None, before, after, *,
               written_ns: int | None, open_intents: list[str], observed_ns: int) -> dict:
    delay = None if written_ns is None else observed_ns - written_ns
    return {
        "kind": kind,
        "hypothesis_id": hypothesis_id,
        "attempt_id": attempt_id,
        "before": before,
        "after": after,
        "written_ns": written_ns,
        "observed_ns": observed_ns,
        "delay_ns": delay,
        "open_intents": list(open_intents),
    }


def _text(value: object) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip()


def _written_ns(row: dict) -> int | None:
    for key in ("updated_ns", "registered_ns"):
        value = row.get(key)
        if isinstance(value, int):
            return value
    return None
