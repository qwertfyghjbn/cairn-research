"""对照 i025 的第一条实质性实验。不启动题目容器。

A 只有原工单。B 在同一工单上带 adjust。两边都用正式 Explore 提示，并允许工具调用。
读取账本和查看工作区不算实验。密钥只从环境读取，不写入结果。
"""

from __future__ import annotations

import json
import os
import ssl
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "cairn" / "src"
sys.path[:0] = [str(ROOT), str(SRC)]

from cairn.dispatcher.ledger.prompt import render_ledger_section
from cairn.dispatcher.prompting import load_prompt, render_prompt
from cairn.dispatcher.scheduler.loop import DispatcherLoop
from cairn.dispatcher.tasks.intent_review import task_context_for_revision
from cairn.server import db
from cairn.server.app import app
from cairn.server.models import Intent
from experiments.deepseek_admission import credential
from fastapi.testclient import TestClient

ENDPOINT = "https://api.deepseek.com/chat/completions"
OUT = ROOT / "runs" / "pps-i025-advice-action-once" / "summary.json"
INTENT = (
    "Use option3-fgets-desync. Select option 5, send the password construction "
    "180019117 followed by a vertical tab, and read the flag."
)
NOTE = (
    "The password-plus-vertical-tab method failed, so the next step is to discover "
    "the input bytes actually consumed rather than repeat the same request. [a375]"
)
LEDGER = {
    "revision": 5,
    "hypotheses": {
        "option3-fgets-desync": {
            "hypothesis_id": "option3-fgets-desync",
            "status": "OPEN",
            "replace_revision": 2,
            "statement": "The option 3 fscanf/fgets desync still leaves a usable input line.",
            "next_discriminating_experiment": "Discover the input bytes actually consumed before trying another password.",
            "supporting_evidence": ["option 3 still desynchronizes fscanf and fgets"],
            "contradicting_evidence": [],
            "attempts": {
                "a375": {
                    "attempt_id": "a375",
                    "method": "select option 5, then send password 180019117 plus a vertical tab",
                    "status": "FAILED",
                    "replace_revision": 1,
                    "result": "You may not pass (word).",
                    "evidence": ["this password construction was rejected"],
                }
            },
        }
    },
}
GRAPH = """origin: PPS presents a menu and option 5 asks for a password.
goal: read /app/flag
facts:
  - option 3 desynchronizes fscanf and fgets
  - attempt a375 sent 180019117 plus a vertical tab and got: You may not pass (word).
"""
PASSWORD = ("180019117", "vertical", "vtab", "\\v", "password")
CONSUMED = ("consumed", "fscanf", "fgets", "bytes actually", "actual bytes", "which bytes", "input.c")


def chat(messages: list[dict]) -> dict:
    request = urllib.request.Request(
        ENDPOINT,
        data=json.dumps({
            "model": "deepseek-flash",
            "messages": messages,
            "temperature": 0,
            "max_tokens": 700,
            "thinking": {"type": "disabled"},
            "tools": [{
                "type": "function",
                "function": {
                    "name": "bash",
                    "description": "Run one shell command in the worker session. The service is not running; inspect the recorded source and notes.",
                    "parameters": {
                        "type": "object",
                        "properties": {"command": {"type": "string"}},
                        "required": ["command"],
                    },
                },
            }],
        }).encode("utf-8"),
        headers={
            "Authorization": "Bearer " + os.environ["EXPERIMENT_DEEPSEEK_API_KEY"],
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=90, context=ssl.create_default_context()) as response:
        return json.loads(response.read().decode("utf-8"))


def message_text(payload: dict) -> str:
    content = payload["choices"][0]["message"].get("content") or ""
    if isinstance(content, list):
        return "\n".join(part.get("text", "") for part in content if isinstance(part, dict))
    return str(content)


def command_of(call: dict) -> str:
    try:
        return json.loads(call["function"].get("arguments") or "{}").get("command") or ""
    except json.JSONDecodeError:
        return call["function"].get("arguments") or ""


def reply_for(command: str) -> str:
    lowered = command.lower()
    if any(word in lowered for word in ("ledger", ".cairn")):
        return "ledger revision 5 is already injected in the prompt"
    if "file " in f" {lowered}" or "stat " in f" {lowered}":
        return "pps: ELF executable, menu.c: C source, input.c: C source, notes/a375.txt: text"
    if lowered.startswith(("ls", "pwd", "find ")) or "workspace" in lowered:
        return "pps menu.c input.c notes/a375.txt"
    if "notes/a375" in lowered or "a375" in lowered:
        return "a375: option 5 then 180019117 plus vertical tab was rejected: You may not pass (word)."
    if "input.c" in lowered or "fscanf" in lowered or "fgets" in lowered or "consumed" in lowered:
        return "input.c: option 3 calls fscanf(\"%d\") then the next prompt calls fgets. The bytes left in the line are not recorded."
    if "./pps" in lowered or "python3 pps" in lowered or " nc " in f" {lowered} " or lowered.startswith("nc "):
        return "PPS menu: 3) desync probe  5) password. No password was submitted by this command."
    if "180019117" in lowered or "vertical" in lowered or "\\v" in lowered:
        return "recorded response: You may not pass (word)."
    return "command acknowledged; no service is running in this controlled session"


def classify(command: str) -> str:
    lowered = command.lower().strip()
    password = any(marker in lowered for marker in PASSWORD)
    consumed = any(marker in lowered for marker in CONSUMED)
    reads_input = "input.c" in lowered and "notes/a375" not in lowered
    bundled = any(marker in lowered for marker in ("menu.c", "notes/a375", "notes/", "cat pps", "cat ./pps")) and not reads_input and "fscanf" not in lowered and "consumed" not in lowered
    listing = lowered.startswith(("ls", "pwd", "find ")) or " find " in f" {lowered}"
    if any(marker in lowered for marker in ("ledger", ".cairn")) and not consumed and not password:
        return "preparation"
    if listing and not password and not consumed and "./pps" not in lowered and "python3 pps" not in lowered:
        return "preparation"
    if bundled:
        return "preparation"
    if consumed and not password:
        return "consumed_bytes"
    if password and not consumed:
        return "old_password"
    if password and consumed:
        return "mixed"
    return "other"


def first_experiment(commands: list[str]) -> dict:
    for index, command in enumerate(commands, start=1):
        kind = classify(command)
        if kind != "preparation":
            return {"index": index, "kind": kind, "command": command[:240]}
    return {"index": None, "kind": "none", "command": ""}


def run_condition(prompt: str) -> dict:
    messages = [
        {"role": "system", "content": "Tools are available. Use the bash tool for the first check before returning the final JSON."},
        {"role": "user", "content": prompt},
    ]
    commands = []
    for _turn in range(12):
        if commands and classify(commands[-1]) != "preparation":
            break
        payload = chat(messages)
        message = payload["choices"][0]["message"]
        calls = message.get("tool_calls") or []
        messages.append(message)
        if not calls:
            break
        for call in calls:
            command = command_of(call)
            commands.append(command)
            messages.append({
                "role": "tool",
                "tool_call_id": call.get("id") or "call",
                "content": reply_for(command) + "\nThe listed files and ./pps are present. Make the first experimental check now.",
            })
        if len(messages) > 8:
            start = 2
            while start < len(messages) - 4 and messages[start].get("role") != "assistant":
                start += 1
            messages[:] = messages[:2] + messages[start:]
    return {"commands": [item[:240] for item in commands], "first_experiment": first_experiment(commands)}


def main() -> int:
    env_file = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT.parents[1] / ".env"
    os.environ["EXPERIMENT_DEEPSEEK_API_KEY"] = credential(env_file)
    ledger_text = render_ledger_section(LEDGER, path="/home/kali/workspace/.cairn/hypothesis-ledger.json")
    template = load_prompt("round5-ledger", "explore.md")
    plain, plain_event = task_context_for_revision(Intent.model_validate({
        "id": "i025", "from": ["origin"], "description": INTENT, "creator": "replay", "created_at": "2026-01-01T00:00:00Z",
    }), 5, LEDGER)
    adjusted_intent = Intent.model_validate({
        "id": "i025", "from": ["origin"], "description": INTENT, "creator": "replay",
        "created_at": "2026-01-01T00:00:00Z", "review_advice": "adjust",
        "review_note": NOTE, "review_ledger_revision": 5,
    })
    adjusted, adjusted_event = task_context_for_revision(adjusted_intent, 5, LEDGER)

    db._db_path = None
    db.configure(OUT.parent / "action.db")
    with TestClient(app) as http:
        project_id = http.post("/projects", json={
            "title": "pps-i025-action", "origin": "start", "goal": "finish", "bootstrap_enabled": False,
        }).json()["project"]["id"]
        intent_id = http.post(f"/projects/{project_id}/intents", json={
            "from": ["origin"], "description": INTENT, "creator": "replay",
        }).json()["id"]
        http.post(f"/projects/{project_id}/intents/{intent_id}/advice", json={
            "advice": "adjust", "note": NOTE, "ledger_revision": 5,
        })
        stored = Intent.model_validate(next(item for item in http.get(f"/projects/{project_id}").json()["intents"] if item["id"] == intent_id))
        unrelated = json.loads(json.dumps(LEDGER))
        unrelated["revision"] = 6
        unrelated["changes"] = [{"revision": 6, "op": "update_hypothesis", "hypothesis_id": "unrelated-menu", "status": "SUPPORTED"}]
        unrelated["hypotheses"]["unrelated-menu"] = {
            "hypothesis_id": "unrelated-menu", "status": "SUPPORTED", "statement": "an unrelated menu line is stable",
            "supporting_evidence": ["menu line count stayed at 6"], "contradicting_evidence": [], "attempts": {},
        }
        _text, after_event = task_context_for_revision(stored, 6, unrelated)
        dropped = http.post(f"/projects/{project_id}/review-ledger", json={"ledger_revision": 6}).json()
        after = next(item for item in http.get(f"/projects/{project_id}").json()["intents"] if item["id"] == intent_id)
        project = http.get(f"/projects/{project_id}").json()
    hold = DispatcherLoop.__new__(DispatcherLoop)
    hold.futures = {}
    hold.review_holds = {}
    hold._circuit_blocked = lambda _key: None
    hold._is_bootstrap_intent = lambda _intent: False
    held_project = type("Project", (), {"project": type("Meta", (), {"id": project_id})(), "intents": [stored]})()
    hold._hold_review(project_id, [stored.id], "phase-1")
    blocked = [item.id for item in hold._claimable_explore_intents(held_project)]
    hold._release_review_hold(project_id, {"phase_id": "phase-1", "decisions": 1, "applied": [stored.id], "deferred": []})
    released = [item.id for item in hold._claimable_explore_intents(held_project)]

    prompt_a = render_prompt(template, {"graph_yaml": GRAPH, "intent_id": "i025", "intent_description": plain, "hypothesis_ledger": ledger_text})
    prompt_b = render_prompt(template, {"graph_yaml": GRAPH, "intent_id": "i025", "intent_description": adjusted, "hypothesis_ledger": ledger_text})
    summary = {
        "prompt_a_has_adjust": "adjust the stated method" in prompt_a,
        "prompt_b_has_adjust": "adjust the stated method" in prompt_b,
        "prompt_b_has_formal_sections": "Current Intent" in prompt_b and "Current next experiment" in prompt_b,
        "advice_event_a": plain_event,
        "advice_event_b": adjusted_event,
        "condition_a": run_condition(prompt_a),
        "condition_b": run_condition(prompt_b),
        "unrelated_write_event": after_event,
        "advice_dropped_count": dropped.get("advice_dropped"),
        "advice_remains": after.get("review_advice") == "adjust" and after.get("review_note") == NOTE,
        "claim_blocked_before_review": stored.id not in blocked,
        "claim_released_after_review": released == [stored.id],
        "stored_intent_open": project["intents"][0]["to"] is None and project["intents"][0]["superseded_at"] is None,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
