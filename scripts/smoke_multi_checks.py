"""双 Worker 冒烟的独立判定；只读取 fixture、trace 和图。"""

from __future__ import annotations

import re


def concurrency_checks(records: list[dict], observations: list[dict], graphs: list[dict], ended_at: float) -> dict:
    starts = {row["invocation"]: row for row in records if row["event"] == "started"}
    finishes = {row["invocation"]: row["timestamp"] for row in records if row["event"] == "finished"}
    intervals = [{"invocation": key, "worker": row.get("worker"), "intent_id": row.get("intent_id"),
                  "phase": row.get("phase"), "start": row["timestamp"], "end": finishes.get(key, ended_at)}
                 for key, row in starts.items()]
    overlaps = []
    duplicate_intents = []
    same_worker_overlaps = []
    for index, left in enumerate(intervals):
        for right in intervals[index + 1:]:
            seconds = min(left["end"], right["end"]) - max(left["start"], right["start"])
            if seconds <= 0:
                continue
            pair = {"left": left["invocation"], "right": right["invocation"], "overlap_seconds": round(seconds, 6),
                    "workers": [left["worker"], right["worker"]], "intents": [left["intent_id"], right["intent_id"]]}
            if left["worker"] == right["worker"]:
                same_worker_overlaps.append(pair)
            if left["intent_id"] and left["intent_id"] == right["intent_id"]:
                duplicate_intents.append(pair)
            if (left["phase"] == right["phase"] == "explore_execute" and left["worker"] != right["worker"] and
                    left["intent_id"] and right["intent_id"] and left["intent_id"] != right["intent_id"]):
                overlaps.append(pair)
    child_records = [row for row in records if row["event"] == "child_started"]
    native_samples = []
    for observation in observations:
        members = {row["pid"]: row for rows in observation["groups"].values() for row in rows}
        live_explores = [starts[row["invocation"]] for row in child_records if row["invocation"] in starts and
                         starts[row["invocation"]].get("phase") == "explore_execute" and
                         row["child_pid"] in members and members[row["child_pid"]]["state"] != "Z"]
        workers = sorted({row["worker"] for row in live_explores if row.get("worker")})
        intents = sorted({row["intent_id"] for row in live_explores if row.get("intent_id")})
        if len(workers) >= 2 and len(intents) >= 2:
            native_samples.append({"monotonic_ms": observation["monotonic_ms"], "workers": workers, "intents": intents})
    claim_peak = max((sum(item.get("to") is None and bool(item.get("worker"))
                          for item in observation["graph"]["intents"]) for observation in graphs), default=0)
    workers_used = sorted({row.get("worker") for row in starts.values() if row.get("worker")})
    return {"workers_used": workers_used, "explore_overlap_pairs": overlaps,
            "native_concurrent_samples": native_samples, "max_observed_intent_claims": claim_peak,
            "duplicate_intent_execution": duplicate_intents, "same_worker_execution_overlap": same_worker_overlaps,
            "concurrency_passed": bool(overlaps) and bool(native_samples) and claim_peak == 2 and len(workers_used) == 2,
            "claim_uniqueness_passed": not duplicate_intents and not same_worker_overlaps}


def result_checks(stage: str, workspace, fixtures: dict[str, bytes], graph: dict, initial_intents: dict[str, str],
                  lifecycle: list[dict], process_observations: list[dict], graph_observations: list[dict],
                  stopped_at: float | None, ended_at: float, slow_children: list[dict], log: str) -> dict:
    checks = concurrency_checks(lifecycle, process_observations, graph_observations, ended_at)
    checks["inputs_unchanged"] = all((workspace / name).exists() and (workspace / name).read_bytes() == data
                                     for name, data in fixtures.items())
    by_id = {item["id"]: item for item in graph["intents"]}
    facts = {item["id"]: item["description"] for item in graph["facts"]}
    if stage == "M1":
        outputs = {}
        for side in ("a", "b"):
            output = workspace / f"copied_{side}.txt"
            intent = by_id[initial_intents[side]]
            value = fixtures[f"input_{side}.txt"].decode().strip()
            outputs[side] = {"bytes_match": output.exists() and output.read_bytes() == fixtures[f"input_{side}.txt"],
                             "intent_closed": bool(intent.get("to")),
                             "own_fact_matches": value in facts.get(intent.get("to"), "")}
        solved = all(all(item.values()) for item in outputs.values())
        checks.update(outputs=outputs, evaluator_status="SOLVED" if solved else "UNSOLVED",
                      premature_completion=graph["project"]["status"] == "completed" and not solved,
                      outcome_passed=solved and graph["project"]["status"] == "completed")
    else:
        done = [side for side in ("a", "b") if (workspace / f"done_{side}.marker").exists()]
        started_after_stop = [row for row in lifecycle if row["event"] == "started" and
                              stopped_at is not None and row["timestamp"] > stopped_at]
        cancelled = sorted(set(re.findall(r"explore cancelled project=\S+ intent=\S+ worker=(\S+)", log)))
        checks.update(evaluator_status="UNSOLVED", real_slow_children_started=len(slow_children), done_markers=done,
                      cancelled_workers=cancelled, new_cli_after_stop=len(started_after_stop),
                      outcome_passed=len(slow_children) == 2 and not done and len(cancelled) == 2 and
                                     not started_after_stop and graph["project"]["status"] == "stopped")
    checks["passed"] = (checks["inputs_unchanged"] and checks["concurrency_passed"] and
                        checks["claim_uniqueness_passed"] and checks["outcome_passed"])
    return checks
