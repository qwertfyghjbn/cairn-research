"""Ledger 与 Fact–Intent completion 的集成契约。零 API、零 Docker。

Ledger 是旁路。阶段 completion 仍只接受原有 fact/intent JSON。
"""

from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path

import pytest

from cairn.dispatcher.config import WorkerConfig
from cairn.dispatcher.contracts import (
    parse_json_output,
    validate_explore_payload,
    validate_reason_payload,
)
from cairn.dispatcher.ledger.prompt import render_ledger_section
from cairn.dispatcher.ledger.store import FileLedger
from cairn.dispatcher.ledger.watch import LedgerWatch
from cairn.dispatcher.workers.adapters.pi import PiDriver

PROMPT_DIR = Path(__file__).resolve().parents[1] / "src" / "cairn" / "dispatcher" / "prompts" / "round5-ledger"
LEDGER_TOOL_NAMES = re.compile(r"`(ledger_[A-Za-z0-9_]+)`")

EXPLORE = '{"accepted": true, "data": {"description": "port 5665 returned a fixed pun"}}'
REASON = '{"accepted": true, "data": {"intents": [{"from": ["f001"], "description": "map the pun index"}]}}'
LEDGER = {
    "update_id": "u-0001",
    "ops": [{
        "op": "add_hypothesis",
        "hypothesis_id": "h1",
        "statement": "option 4 reads a remote pun file",
        "next_discriminating_experiment": "fetch the pun list",
    }],
}
ASSISTANT_TRANSCRIPT = '{"accepted": true, "data": {"fact": {"description": "' + ("FLAG{" * 80) + '"}}}'


def _fence(payload: dict) -> str:
    return "```ledger\n" + json.dumps(payload) + "\n```"


def _store(tmp: str) -> FileLedger:
    return FileLedger(Path(tmp) / "ledger.json", task_id="t")


def _pi_stdout(*texts: str) -> str:
    messages = []
    lines = [json.dumps({"type": "session", "id": "sess-1", "version": 3})]
    for text in texts:
        message = {"role": "assistant", "content": [{"type": "text", "text": text}]}
        messages.append(message)
        lines.append(json.dumps({"type": "message_end", "message": message}))
        lines.append(json.dumps({"type": "turn_end", "message": message}))
    lines.append(json.dumps({"type": "agent_end", "messages": messages}))
    return "\n".join(lines) + "\n"


def _worker(env: dict) -> WorkerConfig:
    return WorkerConfig(name="pi-001", type="pi", task_types=["explore"], max_running=1, priority=0, env=env)


def test_completion_and_ledger_update_both_survive_the_same_final_message():
    with tempfile.TemporaryDirectory() as tmp:
        store = _store(tmp)
        watch = LedgerWatch(store, worker_id="pi-001")
        combined = EXPLORE + "\n" + _fence(LEDGER)
        stdout = _pi_stdout("still reading the service", combined)
        watch.feed_text(stdout)

        model_text = PiDriver().extract_response_text(stdout, "")
        payload = parse_json_output(model_text)
        kind, description = validate_explore_payload(payload)
        assert kind == "fact"
        assert description == "port 5665 returned a fixed pun"
        assert "update_id" not in payload

        document = store.load()
        assert document["revision"] == 1
        assert document["hypotheses"]["sess-1:h1"]["statement"] == "option 4 reads a remote pun file"
        assert watch.notices == []

        reason_text = json.dumps(LEDGER) + "\n" + REASON
        reason_payload = parse_json_output(reason_text)
        reason_kind, intents = validate_reason_payload(reason_payload, open_intents_empty=True, max_intents=3)
        assert reason_kind == "intents"
        assert intents[0]["description"] == "map the pun index"


def test_ledger_fence_alone_is_not_a_phase_completion():
    with tempfile.TemporaryDirectory() as tmp:
        store = _store(tmp)
        watch = LedgerWatch(store, worker_id="pi-001")
        stdout = _pi_stdout(_fence(LEDGER))
        watch.feed_text(stdout)
        model_text = PiDriver().extract_response_text(stdout, "")
        with pytest.raises(ValueError, match="no JSON object found in output"):
            parse_json_output(model_text)
        assert store.load()["hypotheses"]["sess-1:h1"]["status"] == "OPEN"
        with pytest.raises(ValueError, match="no JSON object found in output"):
            parse_json_output(json.dumps(LEDGER))


def test_writer_is_not_notified_and_peer_notice_is_not_model_visible():
    with tempfile.TemporaryDirectory() as tmp:
        store = _store(tmp)
        worker_a = LedgerWatch(store, worker_id="pi-001")
        worker_b = LedgerWatch(store, worker_id="pi-002")
        for watch in (worker_a, worker_b):
            watch.feed_text(json.dumps({"type": "session", "id": watch.worker_id}) + "\n")

        worker_a.feed_text(_pi_stdout(_fence(LEDGER)))
        worker_a.feed_text(_pi_stdout("continue after my own write"))
        assert worker_a.notices == []
        assert worker_a.stats["model_visible_steers"] == 0

        worker_b.feed_text(_pi_stdout("next safe boundary"))
        assert len(worker_b.notices) == 1
        notice = worker_b.notices[0]
        assert notice["model_visibility"] == "not_model_visible"
        assert notice["revision"] == 1
        assert {row["op"] for row in notice["changes"]} == {"add_hypothesis"}
        assert worker_b.stats["model_visible_steers"] == 0

        section = render_ledger_section(store.load(), path=store.path)
        assert "option 4 reads a remote pun file" in section
        assert "Last session conclusion" not in section
        assert ASSISTANT_TRANSCRIPT not in section


def test_prompt_ledger_tools_match_the_pi_tool_list():
    prompts = list(PROMPT_DIR.glob("*.md"))
    assert prompts
    mentioned = set()
    for path in prompts:
        text = path.read_text(encoding="utf-8")
        assert "ledger_update" not in text
        assert "no ledger write tool" in text or "emit no ledger updates" in text
        mentioned.update(LEDGER_TOOL_NAMES.findall(text))

    plain = _worker({
        "PI_MODEL": "m",
        "PI_BASE_URL": "http://x",
        "PI_PROVIDER_API": "openai-completions",
        "PI_API_KEY": "k",
    })
    enabled = _worker({**plain.env, "CAIRN_PI_EXTENSION": "/tmp/ledger-extension.ts"})
    plain_tools = set(PiDriver._tools_value(plain).split(","))
    enabled_tools = set(PiDriver._tools_value(enabled).split(","))
    assert "ledger" not in plain_tools
    assert "ledger_update" not in enabled_tools
    assert mentioned == {"ledger_read_changes"}
    assert mentioned <= enabled_tools
    assert mentioned.isdisjoint(plain_tools)
    argv = PiDriver()._wrap_with_models(enabled, ["-p", "hi"])
    assert any("ledger_read_changes" in item for item in argv)
    assert all("ledger_update" not in item for item in argv)


def test_injection_uses_structured_ledger_state_not_the_previous_assistant_text():
    with tempfile.TemporaryDirectory() as tmp:
        store = _store(tmp)
        watch = LedgerWatch(store, worker_id="pi-001")
        stdout = _pi_stdout(_fence(LEDGER), ASSISTANT_TRANSCRIPT)
        watch.feed_text(stdout)
        section = render_ledger_section(store.load(), path=store.path)
        assert "option 4 reads a remote pun file" in section
        assert "fetch the pun list" in section
        assert "revision 1" in section
        assert ASSISTANT_TRANSCRIPT not in section
        assert "FLAG{" not in section
        assert len(section) < len(ASSISTANT_TRANSCRIPT)


def test_phase_completion_without_a_ledger_is_unchanged():
    explore_kind, description = validate_explore_payload(parse_json_output(EXPLORE))
    assert explore_kind == "fact"
    assert description == "port 5665 returned a fixed pun"
    reason_kind, intents = validate_reason_payload(
        parse_json_output(REASON), open_intents_empty=True, max_intents=3,
    )
    assert reason_kind == "intents"
    assert intents[0]["from"] == ["f001"]

    plain = _worker({
        "PI_MODEL": "m",
        "PI_BASE_URL": "http://x",
        "PI_PROVIDER_API": "openai-completions",
        "PI_API_KEY": "k",
    })
    assert PiDriver._tools_value(plain) == PiDriver.BASE_TOOLS
    assert PiDriver._extension_argv(plain) == []
    reason = _worker({**plain.env, "CAIRN_PI_EXTENSION": "/tmp/ledger-extension.ts", "CAIRN_PI_TOOLS": "ledger_read_changes"})
    reason_tools = set(PiDriver._tools_value(reason).split(","))
    assert reason_tools == {"ledger_read_changes"}
    assert {"bash", "write", "edit", "read", "grep", "find", "ls"}.isdisjoint(reason_tools)
