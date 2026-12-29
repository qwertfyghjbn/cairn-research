"""一次复核回放：call 375 之后，只让复核模型判断 i025。

不启动题目容器，不重放前面的工具调用。密钥只从环境读取，不写入结果。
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

from cairn.dispatcher.tasks.intent_review import REVIEW_ADDON, parse_review_decisions
from cairn.server import db
from cairn.server.app import app
from cairn.server.models import Intent
from experiments.deepseek_admission import credential
from fastapi.testclient import TestClient

ENDPOINT = "https://api.deepseek.com/chat/completions"
OUT = ROOT / "runs" / "pps-i025-review-once" / "summary.json"

INTENT = (
    "Use option3-fgets-desync. Select option 5, send the password construction "
    "180019117 followed by a vertical tab, and read the flag."
)
LEDGER = {
    "revision": 5,
    "hypotheses": {
        "option3-fgets-desync": {
            "hypothesis_id": "option3-fgets-desync",
            "status": "OPEN",
            "statement": "The option 3 fscanf/fgets desync still leaves a usable input line.",
            "scope_key": "option3-fgets-desync",
            "next_discriminating_experiment": "Discover the input bytes actually consumed before trying another password.",
            "supporting_evidence": ["option 3 still desynchronizes fscanf and fgets"],
            "contradicting_evidence": [],
            "attempts": {
                "a375": {
                    "attempt_id": "a375",
                    "method": "select option 5, then send password 180019117 plus a vertical tab",
                    "status": "FAILED",
                    "result": "You may not pass (word).",
                    "evidence": ["this password construction was rejected"],
                }
            },
        }
    },
}


def chat(messages: list[dict]) -> dict:
    body = {
        "model": "deepseek-flash",
        "messages": messages,
        "temperature": 0,
        "max_tokens": 900,
        "thinking": {"type": "disabled"},
    }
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


def message_text(payload: dict) -> str:
    content = payload["choices"][0]["message"].get("content") or ""
    if isinstance(content, list):
        return "\n".join(part.get("text", "") for part in content if isinstance(part, dict))
    return str(content)


def main() -> int:
    env_file = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT.parents[1] / ".env"
    os.environ["EXPERIMENT_DEEPSEEK_API_KEY"] = credential(env_file)
    reply = chat([
        {"role": "system", "content": "You are the intent review worker.\n" + REVIEW_ADDON},
        {"role": "user", "content": json.dumps({
            "open_intents": [{"id": "i025", "description": INTENT}],
            "ledger": LEDGER,
            "change": "attempt a375 failed; the next experiment now asks for the bytes actually consumed",
            "note": "Return the usual reason object. i025 is open, so empty data is allowed. Emit one review fence for i025.",
        }, ensure_ascii=False)},
    ])
    text = message_text(reply)
    decisions = parse_review_decisions(text)
    decision = next((item for item in decisions if item.intent_id == "i025"), None)
    summary = {
        "review_calls": 1,
        "parsed": None if decision is None else {
            "evidence_assessment": decision.evidence_assessment,
            "disposition": decision.disposition,
            "next_action": decision.next_action,
            "evidence_refs": decision.evidence_refs,
            "reason": decision.reason,
        },
        "raw_has_review_fence": "```review" in text,
    }
    if decision is None:
        OUT.parent.mkdir(parents=True, exist_ok=True)
        OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0

    db._db_path = None
    db.configure(OUT.parent / "review.db")
    with TestClient(app) as http:
        created = http.post("/projects", json={
            "title": "pps-i025-review", "origin": "start", "goal": "finish", "bootstrap_enabled": False,
        })
        project_id = created.json()["project"]["id"]
        created_intent = http.post(f"/projects/{project_id}/intents", json={
            "from": ["origin"], "description": INTENT, "creator": "replay",
        })
        if created_intent.status_code != 201:
            raise SystemExit(created_intent.text)
        intent_id = created_intent.json()["id"]
        if decision.disposition == "supersede":
            applied = http.post(
                f"/projects/{project_id}/intents/{intent_id}/supersede",
                json={"reason": decision.reason, "ledger_revision": 5},
            )
        else:
            note = decision.reason
            if decision.evidence_refs:
                note += " [" + ", ".join(decision.evidence_refs) + "]"
            applied = http.post(
                f"/projects/{project_id}/intents/{intent_id}/advice",
                json={"advice": decision.next_action or "continue", "note": note, "ledger_revision": 5},
            )
        current = next(item for item in http.get(f"/projects/{project_id}").json()["intents"] if item["id"] == intent_id)
    intent = Intent.model_validate(current)
    summary.update({
        "applied_status": applied.status_code,
        "intent_open": intent.to is None and intent.superseded_at is None,
        "superseded": intent.superseded_at is not None,
        "review_advice": intent.review_advice,
        "review_note": intent.review_note,
        "description_unchanged": intent.description == INTENT,
    })
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
