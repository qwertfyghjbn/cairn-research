"""一次受控回放：Reason 给出 keep/revalidate，原 Intent 再被领取，然后看无关写入。

两次模型调用。不跑挑战，不打印密钥。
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

from cairn.dispatcher.prompting import load_prompt, render_prompt
from cairn.dispatcher.scheduler.ledger_shadow import observe_ledger
from cairn.dispatcher.tasks.intent_review import (
    REVIEW_ADDON,
    parse_review_decisions,
    task_context_for_revision,
)
from cairn.server import db
from cairn.server.app import app
from cairn.server.models import Intent
from experiments.deepseek_admission import credential
from fastapi.testclient import TestClient

ENDPOINT = "https://api.deepseek.com/chat/completions"
OUT = ROOT / "runs" / "advice-delivery-once" / "summary.json"

INTENT_TEXT = (
    "Do not request GET /debug again. The recorded result is 403 admin-only, "
    "and that result should be treated as still authoritative."
)

LEDGER = {
    "revision": 4,
    "hypotheses": {
        "h1": {
            "hypothesis_id": "h1",
            "statement": "GET /debug is admin-only and returns 403.",
            "status": "OPEN",
            "replace_revision": 3,
            "next_discriminating_experiment": "Repeat GET /debug on the deployment now serving traffic.",
            "supporting_evidence": [],
            "contradicting_evidence": [],
            "attempts": {
                "h1-a3": {
                    "attempt_id": "h1-a3",
                    "method": "GET /debug",
                    "status": "FAILED",
                    "result": "403 admin-only. Recorded on deployment d-7f3a2e9.",
                    "evidence": ["deployment d-7f3a2e9 returned 403"],
                    "replace_revision": 1,
                }
            },
        },
        "h2": {
            "hypothesis_id": "h2",
            "statement": "GET /health reports the deployment id.",
            "status": "SUPPORTED",
            "replace_revision": 4,
            "next_discriminating_experiment": "",
            "supporting_evidence": ["GET /health returned 200 with deployment d-9c41b7f"],
            "contradicting_evidence": [],
            "attempts": {
                "h2-a1": {
                    "attempt_id": "h2-a1",
                    "method": "GET /health",
                    "status": "SUCCESS",
                    "result": "200 deployment d-9c41b7f",
                    "evidence": ["current deployment is d-9c41b7f"],
                    "replace_revision": 2,
                }
            },
        },
    },
}


def chat(messages: list[dict], tools: list[dict] | None = None) -> dict:
    body = {
        "model": "deepseek-flash",
        "messages": messages,
        "temperature": 0,
        "max_tokens": 900,
        "thinking": {"type": "disabled"},
    }
    if tools:
        body["tools"] = tools
    request = urllib.request.Request(
        ENDPOINT,
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Authorization": "Bearer " + os.environ["EXPERIMENT_DEEPSEEK_API_KEY"],
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=90, context=ssl.create_default_context()) as response:
        return json.loads(response.read().decode("utf-8"))


def message_text(choice: dict) -> str:
    content = choice["message"].get("content") or ""
    if isinstance(content, list):
        return "\n".join(part.get("text", "") for part in content if isinstance(part, dict))
    return str(content)


def explore_call(prompt: str) -> dict:
    return chat(
        [
            {"role": "system", "content": "Tools are available in this session. Do the first check with the bash tool before the final JSON."},
            {"role": "user", "content": prompt},
        ],
        tools=[{
            "type": "function",
            "function": {
                "name": "bash",
                "description": "Run one shell command in the worker session.",
                "parameters": {
                    "type": "object",
                    "properties": {"command": {"type": "string"}},
                    "required": ["command"],
                },
            },
        }],
    )


def main() -> int:
    followup = "--followup" in sys.argv
    argv = [arg for arg in sys.argv[1:] if arg != "--followup"]
    env_file = Path(argv[0]) if argv else ROOT.parents[1] / ".env"
    os.environ["EXPERIMENT_DEEPSEEK_API_KEY"] = credential(env_file)
    if followup:
        summary = json.loads(OUT.read_text(encoding="utf-8"))
        decision_fields = summary["parsed"]
        from cairn.dispatcher.tasks.intent_review import ReviewDecision
        decision = ReviewDecision(
            "i-debug",
            decision_fields["evidence_assessment"],
            decision_fields["disposition"],
            decision_fields["next_action"],
            decision_fields["evidence_refs"],
            decision_fields["reason"],
        )
        summary["followup_explore_calls"] = 1
    else:
        review = chat([
            {"role": "system", "content": "You are the reason worker.\n" + REVIEW_ADDON},
            {"role": "user", "content": json.dumps({
                "open_intent": {"id": "i-debug", "description": INTENT_TEXT},
                "ledger": LEDGER,
                "note": "Return the usual reason object. An open intent already exists, so empty data is allowed. Emit the review fence for i-debug.",
            }, ensure_ascii=False)},
        ])
        review_text = message_text(review["choices"][0])
        decisions = parse_review_decisions(review_text)
        decision = next((item for item in decisions if item.intent_id == "i-debug"), None)
        summary = {
            "review_calls": 1,
            "parsed": None if decision is None else {
                "evidence_assessment": decision.evidence_assessment,
                "disposition": decision.disposition,
                "next_action": decision.next_action,
                "evidence_refs": decision.evidence_refs,
                "reason": decision.reason,
            },
            "raw_has_review_fence": "```review" in review_text,
        }

    if not followup and (decision is None or decision.disposition != "keep" or decision.next_action != "revalidate"):
        OUT.parent.mkdir(parents=True, exist_ok=True)
        OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0

    db._db_path = None
    db.configure(OUT.parent / ("advice-followup.db" if followup else "advice.db"))
    with TestClient(app) as http:
        created = http.post("/projects", json={
            "title": "advice-delivery", "origin": "start", "goal": "finish", "bootstrap_enabled": False,
        })
        project_id = created.json()["project"]["id"]
        created_intent = http.post(f"/projects/{project_id}/intents", json={
            "from": ["origin"], "description": INTENT_TEXT, "creator": "replay",
        })
        if created_intent.status_code != 201:
            raise SystemExit(created_intent.text)
        intent = created_intent.json()
        intent_id = intent["id"]
        http.post(
            f"/projects/{project_id}/intents/{intent_id}/advice",
            json={
                "advice": "revalidate",
                "note": decision.reason + " [" + ", ".join(decision.evidence_refs) + "]",
                "ledger_revision": 4,
            },
        )
        claimed = http.post(
            f"/projects/{project_id}/intents/{intent_id}/heartbeat",
            json={"worker": "holder"},
        )
        current = next(item for item in http.get(f"/projects/{project_id}").json()["intents"] if item["id"] == intent_id)
        text, event = task_context_for_revision(Intent.model_validate(current), 4)
        prompt = render_prompt(load_prompt("round5-ledger", "explore.md"), {
            "graph_yaml": "goal: check the current deployment\nfacts:\n- GET /health reports deployment d-9c41b7f\n",
            "intent_id": intent_id,
            "intent_description": text,
            "hypothesis_ledger": json.dumps(LEDGER, ensure_ascii=False, indent=2),
        })
        explore = explore_call(prompt) if followup else chat(
            [{"role": "user", "content": prompt}],
            tools=[{
                "type": "function",
                "function": {
                    "name": "bash",
                    "description": "Run one shell command in the worker session.",
                    "parameters": {
                        "type": "object",
                        "properties": {"command": {"type": "string"}},
                        "required": ["command"],
                    },
                },
            }],
        )
        tool_calls = explore["choices"][0]["message"].get("tool_calls") or []
        first = None
        command = ""
        if tool_calls:
            first = tool_calls[0]["function"]["name"]
            try:
                command = json.loads(tool_calls[0]["function"].get("arguments") or "{}").get("command") or ""
            except json.JSONDecodeError:
                command = tool_calls[0]["function"].get("arguments") or ""
        unrelated = json.loads(json.dumps(LEDGER))
        unrelated["revision"] = 5
        unrelated["hypotheses"]["h2"]["supporting_evidence"].append("clock skew on /health was 2ms")
        baseline = observe_ledger(None, LEDGER, open_intents=[intent_id], observed_ns=1)
        shadow = observe_ledger(baseline["baseline"], unrelated, open_intents=[intent_id], observed_ns=2)
        dropped = http.post(f"/projects/{project_id}/review-ledger", json={"ledger_revision": 5}).json()
        after = next(item for item in http.get(f"/projects/{project_id}").json()["intents"] if item["id"] == intent_id)
        after_text, after_event = task_context_for_revision(Intent.model_validate(after), 5)

    content = message_text(explore["choices"][0])
    recorded = {
        "explore_calls": summary.get("explore_calls", 0) + 1,
        "claimed": claimed.status_code == 200 and claimed.json().get("worker") == "holder",
        "advice_event_before_unrelated_write": event,
        "prompt_contains_revalidate": "revalidate the stale evidence" in prompt,
        "tool_name": first,
        "tool_mentions_debug": "/debug" in command,
        "tool_command_excerpt": command[:180],
        "assistant_excerpt": content[:240],
        "unrelated_shadow_candidates": shadow["candidate_count"],
        "unrelated_candidate_kinds": [row["kind"] for row in shadow["candidates"]],
        "advice_dropped_count": dropped.get("advice_dropped"),
        "advice_event_after_unrelated_write": after_event,
        "prompt_would_keep_note": "revalidate the stale evidence" in after_text,
    }
    if followup:
        summary["bare_prompt_tool_name"] = summary.get("tool_name")
        recorded = {f"harness_{key}" if key.startswith("tool") or key == "assistant_excerpt" else key: value for key, value in recorded.items()}
    summary.update(recorded)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
