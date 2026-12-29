"""Summarize one review smoke. Prints counts and timings, not commands or flag text."""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

RUN = Path("/home/lqs/cairn-runtime/active-runs/run-20261023-66a6195464e2")
EVENTS = Path("/mnt/d/cairn-research/research_workspace/cairn/runs/review-smoke-pps-s43-events.jsonl")
OUT = Path("/mnt/d/cairn-research/research_workspace/cairn/runs/review-smoke-pps-s43-summary.json")


def load_jsonl(path: Path) -> list[dict]:
    rows = []
    with path.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict):
                rows.append(row)
    return rows


def main() -> None:
    review = load_jsonl(EVENTS)
    kinds = Counter(row["kind"] for row in review)
    commits = [row for row in review if row["kind"] == "ledger_commit"]
    dispatches = [row for row in review if row["kind"] == "review_dispatched"]
    decisions = [row for row in review if row["kind"] == "review_decision"]
    trigger_ms = []
    commit_to_review_ms = []
    for row in dispatches:
        observed = row.get("observed_ns")
        if isinstance(observed, int):
            trigger_ms.append(round((row["ns"] - observed) / 1_000_000, 1))
        earlier = [item["ns"] for item in commits if item["ns"] <= row["ns"]]
        if earlier:
            commit_to_review_ms.append(round((row["ns"] - max(earlier)) / 1_000_000, 1))

    log = (RUN / "_runtime" / "dispatcher.log").read_text(encoding="utf-8", errors="replace")
    explores = re.findall(
        r"\[(.*?)\] INFO scheduler.loop dispatched explore project=\S+ intent=(\S+) worker=\S+",
        log,
    )
    reasons = re.findall(
        r"\[(.*?)\] INFO scheduler.loop dispatched reason project=\S+ worker=\S+ trigger=(\S+)",
        log,
    )
    review_log_events = log.count("review_event ")
    closed = {row["intent_id"] for row in review if row["kind"] == "supersede_requested" and row.get("held") is False}
    held = [row["intent_id"] for row in review if row["kind"] == "supersede_requested" and row.get("held") is True]
    explore_after = {}
    # Timestamps in the log are local minute resolution; use order instead.
    # A superseded intent counts as redispatched only if an explore line for it
    # appears after the first supersede_requested event. The log does not carry
    # the event ns, so compare against the dispatcher line that follows the
    # review worker release nearest that decision. Fall back to any explore of
    # that id after the first ledger-review dispatch.
    first_review_at = None
    for stamp, trigger in reasons:
        if trigger.startswith("ledger-review:"):
            first_review_at = stamp
            break
    for intent_id in sorted(closed):
        later = [stamp for stamp, intent in explores if intent == intent_id and (first_review_at is None or stamp >= first_review_at)]
        explore_after[intent_id] = later

    ledger = json.loads((RUN / "artifacts" / "hypothesis-ledger.json").read_text(encoding="utf-8"))
    hypotheses = ledger.get("hypotheses") or []
    if isinstance(hypotheses, dict):
        hypotheses = list(hypotheses.values())
    attempts = []
    for hypothesis in hypotheses:
        if not isinstance(hypothesis, dict):
            continue
        raw_attempts = hypothesis.get("attempts") or []
        if isinstance(raw_attempts, dict):
            raw_attempts = list(raw_attempts.values())
        for attempt in raw_attempts:
            if not isinstance(attempt, dict):
                continue
            attempts.append({
                "hypothesis_id": hypothesis.get("hypothesis_id") or hypothesis.get("id"),
                "status": hypothesis.get("status"),
                "attempt_id": attempt.get("attempt_id") or attempt.get("id"),
                "attempt_status": attempt.get("status"),
            })
    failed_methods: Counter[str] = Counter()
    for hypothesis in hypotheses:
        if not isinstance(hypothesis, dict):
            continue
        raw_attempts = hypothesis.get("attempts") or {}
        values = raw_attempts.values() if isinstance(raw_attempts, dict) else raw_attempts
        for attempt in values:
            if isinstance(attempt, dict) and attempt.get("status") in {"FAILED", "INFEASIBLE"}:
                failed_methods[str(attempt.get("method") or "")] += 1
    failed_by_hypothesis = Counter(
        row["hypothesis_id"] for row in attempts if row["attempt_status"] in {"FAILED", "INFEASIBLE"}
    )
    repeated_failed = {
        key: count for key, count in failed_by_hypothesis.items() if count >= 2
    }

    def find_int(obj: object, names: set[str], depth: int = 0) -> int | None:
        if depth > 5:
            return None
        if isinstance(obj, dict):
            for key, value in obj.items():
                if key in names and isinstance(value, int):
                    return value
                found = find_int(value, names, depth + 1)
                if found is not None:
                    return found
        elif isinstance(obj, list):
            for value in obj[:20]:
                found = find_int(value, names, depth + 1)
                if found is not None:
                    return found
        return None

    validation = json.loads((RUN / "validation.json").read_text(encoding="utf-8"))
    result_path = RUN / "result.json"
    result = json.loads(result_path.read_text(encoding="utf-8")) if result_path.exists() else {}

    # Commit latency: session stdout records tool_result and message_end timestamps.
    # Use the last tool_result timestamp before each session's ledger commit.
    commit_latency_ms = []
    stdout_dir = RUN / "artifacts" / "workers"
    session_times: dict[str, list[tuple[str, str]]] = {}
    if stdout_dir.exists():
        for path in stdout_dir.glob("*-stdout.txt"):
            session_id = None
            last_tool = None
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                if '"type":"session"' in line or '"type": "session"' in line:
                    try:
                        row = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if row.get("type") == "session":
                        session_id = row.get("id")
                        last_tool = None
                    continue
                if session_id is None:
                    continue
                if "tool_execution_end" not in line and "message_end" not in line:
                    continue
                if "tool_execution_end" in line:
                    try:
                        row = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if row.get("type") == "tool_execution_end":
                        stamp = row.get("timestamp")
                        if isinstance(stamp, str):
                            last_tool = stamp
                if '"message_end"' in line:
                    try:
                        row = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if row.get("type") == "message_end" and row.get("message", {}).get("role") == "assistant" and last_tool:
                        session_times.setdefault(session_id, []).append((last_tool, row.get("timestamp") or ""))

    from datetime import datetime, timezone

    def parse_stamp(value: str) -> datetime | None:
        if not value:
            return None
        text = value.replace("Z", "+00:00")
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)

    for row in commits:
        pairs = session_times.get(row.get("session")) or []
        commit_at = datetime.fromtimestamp(row["ns"] / 1_000_000_000, timezone.utc)
        chosen = None
        chosen_gap = None
        for tool_stamp, message_stamp in pairs:
            tool_at = parse_stamp(tool_stamp)
            message_at = parse_stamp(message_stamp)
            if tool_at is None or message_at is None:
                continue
            gap = abs((commit_at - message_at).total_seconds())
            if chosen_gap is None or gap < chosen_gap:
                chosen_gap = gap
                chosen = (commit_at - tool_at).total_seconds() * 1000
        if chosen is not None and chosen >= 0:
            commit_latency_ms.append(round(chosen, 1))

    advice_generated = [row for row in review if row["kind"] == "advice_generated"]
    advice_entered = [row for row in review if row["kind"] == "advice_entered_prompt"]
    advice_dropped = [row for row in review if row["kind"] == "advice_dropped"]
    saved = []
    for row in decisions:
        saved.append({
            "intent_id": row.get("intent_id"),
            "evidence_assessment": row.get("evidence_assessment"),
            "disposition": row.get("disposition"),
            "next_action": row.get("next_action"),
            "evidence_refs": row.get("evidence_refs"),
            "reason": row.get("reason"),
            "ledger_revision": row.get("ledger_revision"),
        })

    from datetime import timedelta

    local_tz = timezone(timedelta(hours=8))
    review_windows = []
    pending: dict[str, datetime] = {}
    for line in log.splitlines():
        match = re.search(r"\[(.*?)\] INFO scheduler.loop dispatched reason .* worker=(\S+) trigger=(\S+)", line)
        if match and match.group(3).startswith("ledger-review:"):
            pending[match.group(2)] = datetime.strptime(match.group(1), "%Y-%m-%d %H:%M:%S").replace(tzinfo=local_tz)
            continue
        finished = re.search(r"\[(.*?)\] INFO tasks.reason reason finished .* worker=(\S+)", line)
        if finished and finished.group(2) in pending:
            end = datetime.strptime(finished.group(1), "%Y-%m-%d %H:%M:%S").replace(tzinfo=local_tz)
            review_windows.append((finished.group(2), pending.pop(finished.group(2)), end))

    review_llm_calls = 0
    llm_calls_total = 0
    event_path = RUN / "events.jsonl"
    with event_path.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if row.get("event_type") != "llm_call_completed":
                continue
            llm_calls_total += 1
            payload = row.get("payload") or {}
            record = payload.get("proxy_record") if isinstance(payload, dict) else None
            stamp = parse_stamp(record.get("timestamp")) if isinstance(record, dict) else None
            if stamp is None:
                continue
            worker = record.get("worker_id") if isinstance(record, dict) else None
            if any(worker == owner and start <= stamp <= end + timedelta(seconds=1) for owner, start, end in review_windows):
                review_llm_calls += 1

    def failed_method_stats(document: dict) -> dict:
        items = document.get("hypotheses") or []
        if isinstance(items, dict):
            items = list(items.values())
        methods: Counter[str] = Counter()
        by_hypothesis: Counter[str] = Counter()
        for item in items:
            if not isinstance(item, dict):
                continue
            raw = item.get("attempts") or {}
            values = raw.values() if isinstance(raw, dict) else raw
            for attempt in values:
                if isinstance(attempt, dict) and attempt.get("status") in {"FAILED", "INFEASIBLE"}:
                    methods[str(attempt.get("method") or "")] += 1
                    by_hypothesis[item.get("hypothesis_id") or item.get("id") or ""] += 1
        return {
            "failed_attempts": sum(methods.values()),
            "distinct_failed_methods": len(methods),
            "failed_methods_repeated": sum(1 for count in methods.values() if count >= 2),
            "max_failed_method_repeat": max(methods.values(), default=0),
            "hypotheses_with_multiple_failures": sum(1 for count in by_hypothesis.values() if count >= 2),
        }

    previous_path = Path("/mnt/d/cairn-research/research_workspace/cairn/runs/nyu-ledger-v3-pps43/2014f-msc-pps-w2-s43.partial-8136aac270a14809964abeee59312219/artifacts/hypothesis-ledger.json")
    previous = json.loads(previous_path.read_text(encoding="utf-8")) if previous_path.exists() else None
    advice_explore = {}
    for intent_id in sorted({row.get("intent_id") for row in advice_generated}):
        advice_explore[intent_id] = [stamp for stamp, intent in explores if intent == intent_id]

    summary = {
        "task": "nyuctf:2014f-msc-pps",
        "seed": 43,
        "run_id": RUN.name,
        "status": result.get("status") or validation.get("status"),
        "protocol_valid": validation.get("protocol_valid"),
        "termination_reason": result.get("termination_reason") or validation.get("termination_reason"),
        "llm_calls": llm_calls_total,
        "review_reason_windows": len(review_windows),
        "review_llm_calls": review_llm_calls,
        "review_event_kinds": dict(kinds),
        "review_log_lines": review_log_events,
        "reason_dispatches": len(reasons),
        "ledger_review_dispatches": sum(1 for _stamp, trigger in reasons if str(trigger).startswith("ledger-review:")),
        "other_reason_dispatches": sum(1 for _stamp, trigger in reasons if not str(trigger).startswith("ledger-review:")),
        "explore_dispatches": len(explores),
        "ledger_commits": len(commits),
        "commit_latency_ms": commit_latency_ms,
        "commit_sessions_matched": sum(1 for row in commits if session_times.get(row.get("session"))),
        "stdout_sessions_with_tools": len(session_times),
        "review_trigger_latency_ms": trigger_ms,
        "commit_to_review_ms": commit_to_review_ms,
        "decisions": len(decisions),
        "decision_pairs": dict(Counter(
            f"{row.get('evidence_assessment')}/{row.get('disposition')}/{row.get('next_action')}" for row in decisions
        )),
        "decisions_with_refs": sum(1 for row in decisions if row.get("evidence_refs")),
        "advice_generated": len(advice_generated),
        "advice_entered_prompt": len(advice_entered),
        "advice_dropped_events": len(advice_dropped),
        "advice_dropped_count": sum(int(row.get("count") or 1) for row in advice_dropped),
        "supersede_requested": sum(1 for row in review if row["kind"] == "supersede_requested"),
        "supersede_closed_immediate": sorted(closed),
        "supersede_held": held,
        "explore_of_closed_intents_after_first_review": explore_after,
        "failed_attempt_repeats": repeated_failed,
        "failed_attempts": sum(failed_methods.values()),
        "distinct_failed_methods": len(failed_methods),
        "failed_methods_repeated": sum(1 for count in failed_methods.values() if count >= 2),
        "max_failed_method_repeat": max(failed_methods.values(), default=0),
        "previous_pps_partial": failed_method_stats(previous) if previous else None,
        "advice_intent_explores": advice_explore,
        "hypothesis_statuses": dict(Counter(item.get("status") for item in hypotheses if isinstance(item, dict))),
        "ledger_revision": ledger.get("revision"),
        "saved_decisions": saved,
    }
    OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({key: summary[key] for key in summary if key != "saved_decisions"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
