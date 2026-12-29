"""Score one prospective closure A/B archive. Reads finished run directories only."""

from __future__ import annotations

import json
import re
from collections import Counter
from datetime import datetime
from pathlib import Path

STOP = {
    "the", "and", "with", "that", "this", "from", "into", "after", "before", "which",
    "whose", "would", "could", "should", "there", "their", "about", "check", "failure",
    "branch", "solved", "locate", "truly", "unmet", "what", "when", "where", "have",
    "been", "using", "under", "over", "then", "than", "each", "only", "next", "test",
}


def load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def iter_jsonl(path: Path):
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.strip():
            yield json.loads(line)


def norm_method(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def norm_command(text: str) -> str:
    text = re.sub(r"\s+", " ", (text or "").strip())
    text = text.replace("/home/kali/workspace/", "")
    return text[:180]


def command_signature(text: str) -> str:
    body = norm_command(text)
    parts = re.split(r"\s*(?:&&|\|\||;|\|)\s*", body)
    names = []
    for part in parts:
        tokens = [tok for tok in part.split() if tok and not tok.startswith("-")]
        if not tokens:
            continue
        head = tokens[0].rsplit("/", 1)[-1]
        if head in {"cd", "export", "true", "false"}:
            continue
        extra = ""
        if len(tokens) > 1 and not tokens[1].startswith(("/", ".")):
            extra = " " + tokens[1][:24]
        names.append(head + extra)
    return " | ".join(names) if names else body[:80]


def parse_time(value):
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        if number > 1e17:
            number /= 1e9
        elif number > 1e14:
            number /= 1e6
        elif number > 1e11:
            number /= 1e3
        return datetime.fromtimestamp(number, tz=parse_time.__dict__.get("_utc") or datetime.now().astimezone().tzinfo)
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def ledger_fences(sessions: Path):
    found = []
    for path in sorted(sessions.rglob("*.jsonl")):
        for record in iter_jsonl(path):
            if record.get("type") != "message":
                continue
            message = record.get("message") or {}
            stamp = message.get("timestamp")
            for part in message.get("content") or []:
                if not isinstance(part, dict) or part.get("type") != "text":
                    continue
                for match in re.finditer(r"```ledger\s*(\{.*?\})\s*```", part.get("text") or "", re.S):
                    try:
                        payload = json.loads(match.group(1))
                    except json.JSONDecodeError:
                        found.append({"timestamp": stamp, "malformed": True, "ops": []})
                        continue
                    found.append({"timestamp": stamp, "malformed": False, "ops": payload.get("ops") or [],
                                  "update_id": payload.get("update_id")})
    return found


def bash_calls(sessions: Path):
    calls = []
    for path in sorted(sessions.rglob("*.jsonl")):
        for record in iter_jsonl(path):
            if record.get("type") != "message":
                continue
            message = record.get("message") or {}
            stamp = message.get("timestamp")
            for part in message.get("content") or []:
                if isinstance(part, dict) and part.get("name") == "bash":
                    command = ((part.get("arguments") or {}).get("command")) or ""
                    calls.append({"timestamp": stamp, "command": command, "signature": command_signature(command)})
    calls.sort(key=lambda row: row["timestamp"] or "")
    return calls


def score(directory: Path) -> dict:
    artifacts = directory / "artifacts"
    ledger = load_json(artifacts / "hypothesis-ledger.json")
    manifest = load_json(directory / "manifest.json")
    metrics = load_json(directory / "metrics.json")
    result = load_json(directory / "result.json") if (directory / "result.json").exists() else {}
    settings = (manifest.get("hypothesis_ledger") or {}).get("settings") or manifest.get("hypothesis_ledger") or {}

    repeated = []
    status_rows = []
    for hypothesis in ledger.get("hypotheses", {}).values():
        failed = Counter()
        terminals = Counter()
        for attempt in (hypothesis.get("attempts") or {}).values():
            status = attempt.get("status")
            if status in {"SUCCESS", "FAILED", "INFEASIBLE"}:
                terminals[status] += 1
            if status == "FAILED":
                failed[norm_method(attempt.get("method") or "")] += 1
        for method, count in failed.items():
            if count > 1:
                repeated.append({"hypothesis_id": hypothesis["hypothesis_id"], "method": method[:160], "count": count})
        evidence = hypothesis.get("contradicting_evidence") or []
        status_rows.append({
            "hypothesis_id": hypothesis["hypothesis_id"],
            "status": hypothesis.get("status"),
            "provisional_status": hypothesis.get("provisional_status"),
            "diverges": bool(hypothesis.get("provisional_status")) and hypothesis.get("provisional_status") != hypothesis.get("status"),
            "refuted_without_evidence": hypothesis.get("status") == "REFUTED" and not evidence,
            "attempts": dict(terminals),
        })

    fences = ledger_fences(artifacts / "sessions")
    next_writes = []
    previous = {}
    for fence in fences:
        for op in fence["ops"]:
            if op.get("op") != "set_next_experiment":
                continue
            text = (op.get("next_discriminating_experiment") or "").strip()
            prior = previous.get(op.get("hypothesis_id"))
            substantive = bool(text) and text != prior
            if text:
                previous[op.get("hypothesis_id")] = text
            next_writes.append({
                "timestamp": fence["timestamp"],
                "hypothesis_id": op.get("hypothesis_id"),
                "update_id": fence.get("update_id"),
                "text": text[:240],
                "substantive": substantive,
            })

    commands = bash_calls(artifacts / "sessions")
    first_terminal = None
    for hypothesis in ledger.get("hypotheses", {}).values():
        for attempt in (hypothesis.get("attempts") or {}).values():
            if attempt.get("status") in {"SUCCESS", "FAILED", "INFEASIBLE"} and attempt.get("registered_ns"):
                stamp = datetime.fromtimestamp(attempt["registered_ns"] / 1e9, tz=parse_time("1970-01-01T00:00:00Z").tzinfo)
                if first_terminal is None or stamp < first_terminal:
                    first_terminal = stamp
    later = [call for call in commands if first_terminal and (parse_time(call["timestamp"]) or first_terminal) >= first_terminal]
    pool = later or commands

    followed = []
    for index, write in enumerate(next_writes):
        if not write["substantive"]:
            continue
        start = parse_time(write["timestamp"])
        later_writes = [parse_time(item["timestamp"]) for item in next_writes[index + 1:] if item["substantive"]]
        end = next((item for item in later_writes if item is not None), None)
        window = []
        for call in commands:
            stamp = parse_time(call["timestamp"])
            if start and stamp and stamp >= start and (end is None or stamp < end):
                window.append(call)
        tokens = {tok.lower() for tok in re.findall(r"[A-Za-z0-9_./:-]{5,}", write["text"]) if tok.lower() not in STOP}
        matched = []
        for call in window:
            lowered = call["command"].lower()
            hit = sorted(tok for tok in tokens if tok in lowered)
            if hit:
                matched.append({"signature": call["signature"], "tokens": hit[:6]})
        followed.append({
            "text": write["text"],
            "later_bash": len(window),
            "token_matches": len(matched),
            "sample": [call["signature"] for call in window[:4]],
        })

    usage = Counter()
    phases = Counter()
    denied = Counter()
    calls = 0
    for row in iter_jsonl(artifacts / "proxy-audit.jsonl"):
        kind = row.get("kind")
        if kind == "llm_call_completed" and row.get("status") == "completed":
            calls += 1
            phases[row.get("phase") or "unattributed"] += 1
            detail = (row.get("usage") or {}).get("details") or {}
            usage["input_tokens"] += int((row.get("usage") or {}).get("input_tokens") or 0)
            usage["output_tokens"] += int((row.get("usage") or {}).get("output_tokens") or 0)
            usage["cache_hit_tokens"] += int(detail.get("prompt_cache_hit_tokens") or 0)
            usage["cache_miss_tokens"] += int(detail.get("prompt_cache_miss_tokens") or 0)
        elif kind == "request_denied":
            denied[row.get("reason") or row.get("status") or "request_denied"] += 1

    receipts = [row for row in ledger.get("parser_receipts") or [] if not row.get("accepted")]
    reject_reasons = Counter(f"{row.get('op')}:{row.get('reason')}" for row in receipts)
    log = (artifacts / "runtime" / "dispatcher.log").read_text(encoding="utf-8", errors="replace") if (artifacts / "runtime" / "dispatcher.log").exists() else ""
    maintenance = len(re.findall(r"planner_maintenance_completed", log))
    maintenance_rejected = sum(int(item) for item in re.findall(r"planner_maintenance_completed.*\"rejected\": (\d+)", log))
    closure_judgments = len(re.findall(r"closure_judg", log))
    closure_skips = len(re.findall(r"closure_obligations_off", log))
    started = parse_time(manifest.get("started_at"))
    finished = parse_time(manifest.get("finished_at"))
    wall = (finished - started).total_seconds() if started and finished else None

    return {
        "directory": str(directory),
        "closure_obligations": settings.get("closure_obligations"),
        "v4lite_gate": settings.get("v4lite_gate"),
        "prompt_group": ((manifest.get("prompts") or {}).get("group") or (manifest.get("system") or {}).get("prompt_group")),
        "seed": manifest.get("random_seed"),
        "model": (manifest.get("model") or {}).get("model_id"),
        "status": result.get("status"),
        "protocol_valid": result.get("protocol_valid"),
        "termination_reason": result.get("termination_reason"),
        "repeated_failed_methods": repeated,
        "repeated_failed_groups": len(repeated),
        "tool_signatures": len({call["signature"] for call in commands}),
        "tool_signatures_after_first_terminal": len({call["signature"] for call in pool}) if first_terminal else None,
        "bash_calls": len(commands),
        "hypotheses": status_rows,
        "status_divergence": sum(1 for row in status_rows if row["diverges"]),
        "refuted_without_evidence": sum(1 for row in status_rows if row["refuted_without_evidence"]),
        "next_substantive": [row for row in next_writes if row["substantive"]],
        "next_noop": sum(1 for row in next_writes if not row["substantive"]),
        "next_followed": followed,
        "llm_calls": metrics.get("values", {}).get("llm_calls", calls),
        "completed_calls": calls,
        "tokens": dict(usage),
        "phases": dict(phases),
        "wall_seconds": wall,
        "planner_maintenance": maintenance,
        "planner_rejected_ops": maintenance_rejected,
        "closure_judgment_lines": closure_judgments,
        "closure_skip_lines": closure_skips,
        "protocol_rejects": len(receipts),
        "protocol_reject_reasons": dict(reject_reasons),
        "malformed_ledger_fences": sum(1 for fence in fences if fence["malformed"]),
        "request_denied": dict(denied),
        "obligations": sorted((ledger.get("obligations") or {}).keys()),
        "facts_created": metrics.get("values", {}).get("facts_created"),
    }


def main() -> None:
    import sys
    rows = [score(Path(arg)) for arg in sys.argv[1:]]
    print(json.dumps(rows, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
