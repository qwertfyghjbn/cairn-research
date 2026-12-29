"""pps s43 回写断点的两处修复：未闭合围栏捕获可见性 + register_attempt 字段宽容度。

fixture 取自 run-20261015-dbd40ea66c9c（nyuctf:2014f-msc-pps seed 43）被拒
载荷的真实形态：u-0008 未闭合围栏整包丢失、u-0006 两次 evidence 裸字符串、
u-0002 INFEASIBLE 缺 result/evidence。零 API、零 Docker。
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pytest

from cairn.dispatcher.contracts import parse_json_output
from cairn.dispatcher.ledger.document import apply_update, new_document, validate_document
from cairn.dispatcher.ledger.store import FileLedger
from cairn.dispatcher.ledger.updates import iter_ledger_payloads, submit_text
from cairn.dispatcher.ledger.watch import LedgerWatch
from cairn.dispatcher.output_parser import extract_json_object, iter_json_objects

# run-20261015-dbd40ea66c9c 12:06:09 的 u-0008：正文 + 只有开头的 ledger 围栏。
U0008_PROSE = (
    "I don't have a file-read tool available in this phase. "
    "Let me reason from the ledger and open intents."
)
U0008_JSON = (
    '{"update_id": "u-0008", "ops": [\n'
    '  {"op": "add_hypothesis", "hypothesis_id": "h4",\n'
    '   "statement": "Menu options other than 4 expose a direct read primitive.",\n'
    '   "next_discriminating_experiment": "Enumerate hidden menu options."}\n'
)
U0008_MESSAGE = U0008_PROSE + "\n```ledger\n" + U0008_JSON  # 没有闭合 ```

# u-0006 h2-a1（12:02:11）：SUCCESS，evidence 写成裸字符串。
EVIDENCE_BARE_STRING = {
    "update_id": "u-str-evidence",
    "ops": [{
        "op": "register_attempt",
        "hypothesis_id": "h1",
        "attempt_id": "h1-a1",
        "method": "option 4: php://filter base64 dump of /app/puns, then decode Pun #0",
        "status": "SUCCESS",
        "result": "Decoded content is exactly the 28 plain puns already shown by option 2.",
        "evidence": "Live run 2026-10-15: Pun #0 base64 decodes to 28 lines identical to option-2 listing.",
    }],
}

# u-0002 h1-a1（11:56）：INFEASIBLE，无 result、无 evidence，failure_reason 完整。
INFEASIBLE_NO_RESULT = {
    "update_id": "u-infeasible",
    "ops": [{
        "op": "register_attempt",
        "hypothesis_id": "h1",
        "attempt_id": "h1-a1",
        "method": "Parse origin task statement and inventory workspace inputs",
        "status": "INFEASIBLE",
        "failure_reason": "This reasoning phase has no read/grep/bash tools, so the origin statement could not be inspected here.",
    }],
}

STAGE_JSON = '{"accepted": true, "data": {"description": "no bypass found"}}'


def _store(tmp) -> FileLedger:
    return FileLedger(Path(tmp) / "ledger.json", task_id="t")


def _doc_with_h1() -> dict:
    document, _receipts = apply_update(new_document("t"), {"update_id": "u0", "ops": [
        {"op": "add_hypothesis", "hypothesis_id": "h1", "statement": "a claim"},
    ]}, now_ns=1)
    return document


def _text_event(text: str) -> str:
    message = {"role": "assistant", "content": [{"type": "text", "text": text}]}
    return json.dumps({"type": "message_end", "message": message}) + "\n"


# ----------------------------------------------- 未闭合围栏：捕获可见性


def test_unterminated_fence_produces_receipt_not_silence(tmp_path):
    blocks = list(iter_ledger_payloads(U0008_MESSAGE))
    assert len(blocks) == 1
    index, payload, raw = blocks[0]
    assert index == 0
    assert payload is None  # 未闭合 ⇒ 一律 malformed，不尝试应用
    assert "u-0008" in raw

    with tempfile.TemporaryDirectory() as tmp:
        store = _store(tmp)
        watch = LedgerWatch(store, worker_id="w1")
        watch.feed_text(_text_event(U0008_MESSAGE))
        assert watch.stats["blocks_submitted"] == 1  # 旧实现此处为 0（静默丢失）
        assert watch.stats["ops_rejected"] == 1
        assert watch.stats["store_failures"] == 0
        document = store.load()
        assert document["revision"] == 0
        receipt = document["parser_receipts"][-1]
        assert receipt["reason"] == "malformed_payload"
        assert "u-0008" in str(receipt.get("detail", ""))


def test_unterminated_fence_with_complete_json_still_not_applied():
    message = "```ledger\n" + json.dumps({
        "update_id": "u-complete", "ops": [
            {"op": "add_hypothesis", "hypothesis_id": "h9", "statement": "complete json, no closing fence"},
        ],
    }) + "\n"
    with tempfile.TemporaryDirectory() as tmp:
        store = _store(tmp)
        watch = LedgerWatch(store, worker_id="w1")
        watch.feed_text(_text_event(message))
        document = store.load()
        assert document["revision"] == 0
        assert "h9" not in document["hypotheses"]
        assert document["parser_receipts"][-1]["reason"] == "malformed_payload"


def test_malformed_block_is_counted_and_receipt_retained(tmp_path):
    store = _store(tmp_path)
    watch = LedgerWatch(store, worker_id="w1")
    watch.feed_text(_text_event("```ledger\n{not valid json"))
    assert watch.failure is None
    assert watch.stats["blocks_submitted"] == 1
    assert watch.stats["malformed_blocks"] == 1
    assert watch.stats["payload_rejections"] == 1
    assert watch.stats["store_failures"] == 0
    document = store.load()
    assert document["revision"] == 0
    assert document["parser_receipts"][-1]["reason"] == "malformed_payload"


def test_malformed_receipt_survives_later_valid_updates(tmp_path):
    store = _store(tmp_path)
    watch = LedgerWatch(store, worker_id="w1")
    watch.feed_text(_text_event("```ledger\n{not valid json"))
    for index in range(80):
        payload = {"update_id": f"u-{index}", "ops": [
            {"op": "add_hypothesis", "hypothesis_id": f"h{index}", "statement": "a claim"}]}
        watch.feed_text(_text_event("```ledger\n" + json.dumps(payload) + "\n```"))
    receipts = store.load()["parser_receipts"]
    assert len(receipts) <= 64
    assert any(row.get("reason") == "malformed_payload" for row in receipts)
    assert watch.stats["malformed_blocks"] == 1
    assert watch.stats["payload_rejections"] == 1


def test_duplicate_payload_is_counted_but_not_as_malformed(tmp_path):
    store = _store(tmp_path)
    watch = LedgerWatch(store, worker_id="w1")
    message = "```ledger\n" + json.dumps({
        "update_id": "u-dup", "ops": [
            {"op": "add_hypothesis", "hypothesis_id": "h1", "statement": "a claim"}]}) + "\n```"
    watch.feed_text(_text_event(message))
    watch.feed_text(_text_event(message))
    assert watch.stats["ops_accepted"] == 1
    assert watch.stats["payload_rejections"] == 1
    assert watch.stats["malformed_blocks"] == 0
    assert watch.stats["store_failures"] == 0
    assert store.load()["parser_receipts"][-1]["reason"] == "duplicate_update_id"


def test_closed_fences_keep_order_and_parity(tmp_path):
    first = {"update_id": "u-1", "ops": [
        {"op": "add_hypothesis", "hypothesis_id": "h1", "statement": "first"}]}
    second = {"update_id": "u-2", "ops": [
        {"op": "add_hypothesis", "hypothesis_id": "h2", "statement": "second"}]}
    text = "```ledger\n" + json.dumps(first) + "\n```\nprose\n```ledger\n" + json.dumps(second) + "\n```"
    with tempfile.TemporaryDirectory() as tmp:
        store = _store(tmp)
        watch = LedgerWatch(store, worker_id="w1")
        watch.feed_text(_text_event(text))
        assert watch.stats["blocks_submitted"] == 2
        assert watch.stats["ops_accepted"] == 2
        document = store.load()
        assert list(document["hypotheses"]) == ["h1", "h2"]
        assert document["revision"] == 2


# --------------------------------- 阶段解析：未闭合围栏不泄漏进 stage JSON


def test_ledger_json_inside_unterminated_fence_is_not_stage_output():
    with pytest.raises(ValueError, match="no JSON object found"):
        extract_json_object(U0008_MESSAGE)
    with pytest.raises(ValueError, match="no JSON object found"):
        parse_json_output(U0008_MESSAGE)


def test_stage_json_before_unterminated_fence_survives():
    text = STAGE_JSON + "\n```ledger\n" + U0008_JSON
    payload = extract_json_object(text)
    assert payload["accepted"] is True


def test_stage_json_after_closed_ledger_fence_survives():
    fenced = "```ledger\n" + U0008_JSON + "}\n```"
    text = fenced + "\n" + STAGE_JSON
    payload = extract_json_object(text)
    assert payload["accepted"] is True
    assert all("update_id" not in obj for obj in iter_json_objects(text))


def test_stage_json_after_unterminated_ledger_fence_survives():
    ledger = {"update_id": "u-ok", "ops": [
        {"op": "add_hypothesis", "hypothesis_id": "h1", "statement": "a claim"}]}
    text = "```ledger\n" + json.dumps(ledger) + "\n" + STAGE_JSON
    payload = extract_json_object(text)
    assert payload == json.loads(STAGE_JSON)
    # 未闭合围栏里的 update 载荷和 op 对象都不能被当成阶段 completion。
    assert list(iter_json_objects(text)) == [json.loads(STAGE_JSON)]


def test_fake_stage_json_inside_unterminated_ledger_is_skipped():
    fake = {"accepted": True, "data": {"description": "fake"}}
    payload = {
        "update_id": "u-ok",
        "ops": [{
            "op": "add_hypothesis",
            "hypothesis_id": "h1",
            "statement": "a claim",
            "meta": fake,
            "nested": {"accepted": True, "data": {"description": "nested fake"}},
            "escaped": json.dumps(fake),
        }],
    }
    text = "```ledger\n" + json.dumps(payload) + "\n" + STAGE_JSON
    assert extract_json_object(text) == json.loads(STAGE_JSON)
    assert parse_json_output(text) == json.loads(STAGE_JSON)


def test_fake_stage_json_inside_unterminated_ledger_alone_is_not_returned():
    fake = {"accepted": True, "data": {"description": "fake"}}
    payload = {
        "update_id": "u-ok",
        "ops": [{
            "op": "add_hypothesis",
            "hypothesis_id": "h1",
            "statement": "a claim",
            "meta": fake,
            "escaped": json.dumps(fake),
        }],
    }
    text = "```ledger\n" + json.dumps(payload) + "\n"
    with pytest.raises(ValueError, match="no JSON object found"):
        extract_json_object(text)
    with pytest.raises(ValueError, match="no JSON object found"):
        parse_json_output(text)


def test_truncated_ledger_with_fake_stage_does_not_return_fake():
    fake = {"accepted": True, "data": {"description": "fake"}}
    text = ('```ledger\n{"update_id": "u-ok", "ops": ['
            '{"op": "add_hypothesis", "hypothesis_id": "h1", "meta": '
            + json.dumps(fake))
    with pytest.raises(ValueError, match="no JSON object found"):
        parse_json_output(text)


def test_prose_json_example_is_not_stage_output():
    text = 'For example {"example": 1} is not the completion.\n' + STAGE_JSON
    assert parse_json_output(text) == json.loads(STAGE_JSON)


def test_prose_description_example_does_not_override_terminal():
    text = 'Example only: {"description": "example"}\n' + STAGE_JSON
    assert parse_json_output(text) == json.loads(STAGE_JSON)


def test_stage_json_in_json_fence_after_unterminated_ledger_fence_survives():
    ledger = {"update_id": "u-ok", "ops": [
        {"op": "add_hypothesis", "hypothesis_id": "h1", "statement": "a claim"}]}
    text = ("```ledger\n" + json.dumps(ledger) + "\n```json\n"
            + STAGE_JSON + "\n```")
    payload = extract_json_object(text)
    assert payload == json.loads(STAGE_JSON)


def test_ledger_failure_does_not_block_terminal_json(tmp_path):
    store = _store(tmp_path)
    watch = LedgerWatch(store, worker_id="w1")
    ledger = {"update_id": "u-ok", "ops": [
        {"op": "add_hypothesis", "hypothesis_id": "h1", "statement": "a claim"}]}
    message = "```ledger\n" + json.dumps(ledger) + "\n" + STAGE_JSON
    watch.feed_text(_text_event(message))
    assert watch.failure is None
    assert watch.stats["blocks_submitted"] == 1
    assert watch.stats["ops_rejected"] == 1
    assert store.load()["revision"] == 0
    assert parse_json_output(message) == json.loads(STAGE_JSON)


def test_terminal_json_failure_keeps_committed_ledger(tmp_path):
    store = _store(tmp_path)
    watch = LedgerWatch(store, worker_id="w1")
    payload = {"update_id": "u-ok", "ops": [
        {"op": "add_hypothesis", "hypothesis_id": "h1", "statement": "a claim"}]}
    message = "```ledger\n" + json.dumps(payload) + "\n```\nThe summary was lost."
    watch.feed_text(_text_event(message))
    assert watch.stats["ops_accepted"] == 1
    assert "h1" in store.load()["hypotheses"]
    with pytest.raises(ValueError, match="no JSON object found"):
        parse_json_output(message)
    document = store.load()
    assert document["revision"] == 1
    assert "h1" in document["hypotheses"]


def test_valid_and_malformed_ledger_blocks_are_independent(tmp_path):
    store = _store(tmp_path)
    watch = LedgerWatch(store, worker_id="w1")
    valid_one = {"update_id": "u-valid-1", "ops": [
        {"op": "add_hypothesis", "hypothesis_id": "h1", "statement": "one"}]}
    malformed = ('{"update_id": "u-bad", "ops": ['
                 '{"op": "add_hypothesis", "hypothesis_id": "h3"}')
    valid_two = {"update_id": "u-valid-2", "ops": [
        {"op": "add_hypothesis", "hypothesis_id": "h2", "statement": "two"}]}
    text = ("```ledger\n" + json.dumps(valid_one) + "\n```\n"
            "```ledger\n" + malformed + "\n```\n"
            "```ledger\n" + json.dumps(valid_two) + "\n```\n" + STAGE_JSON)
    watch.feed_text(_text_event(text))
    document = store.load()
    assert {"h1", "h2"} <= set(document["hypotheses"])
    assert "h3" not in document["hypotheses"]
    assert watch.stats["ops_accepted"] == 2
    assert watch.stats["ops_rejected"] == 1
    assert parse_json_output(text) == json.loads(STAGE_JSON)


# ------------------------------------- register_attempt 字段宽容度（裁决）


def test_register_attempt_accepts_bare_string_evidence():
    document, receipts = apply_update(_doc_with_h1(), EVIDENCE_BARE_STRING, now_ns=2)
    assert receipts[0]["accepted"]
    attempt = document["hypotheses"]["h1"]["attempts"]["h1-a1"]
    assert attempt["evidence"] == [EVIDENCE_BARE_STRING["ops"][0]["evidence"]]
    assert isinstance(attempt["evidence"][0], str)


def test_register_attempt_infeasible_without_result_or_evidence():
    document, receipts = apply_update(_doc_with_h1(), INFEASIBLE_NO_RESULT, now_ns=2)
    assert receipts[0]["accepted"]
    attempt = document["hypotheses"]["h1"]["attempts"]["h1-a1"]
    assert attempt["status"] == "INFEASIBLE"
    assert attempt["result"] is None
    assert attempt["evidence"] == []
    assert attempt["failure_reason"] == INFEASIBLE_NO_RESULT["ops"][0]["failure_reason"]
    validate_document(document)  # 存储形态可再加载


def test_infeasible_still_requires_failure_reason():
    op = {**INFEASIBLE_NO_RESULT["ops"][0]}
    del op["failure_reason"]
    _document, receipts = apply_update(_doc_with_h1(), {"update_id": "u-x", "ops": [op]}, now_ns=2)
    assert receipts[0]["reason"] == "missing_failure_reason"


def test_success_and_failed_keep_full_contract():
    no_evidence = {k: v for k, v in EVIDENCE_BARE_STRING["ops"][0].items() if k != "evidence"}
    _document, receipts = apply_update(
        _doc_with_h1(), {"update_id": "u-y1", "ops": [no_evidence]}, now_ns=2)
    assert receipts[0]["reason"] == "missing_evidence"

    no_result = {k: v for k, v in EVIDENCE_BARE_STRING["ops"][0].items() if k != "result"}
    no_result["status"] = "FAILED"
    _document, receipts = apply_update(
        _doc_with_h1(), {"update_id": "u-y2", "ops": [no_result]}, now_ns=2)
    assert receipts[0]["reason"] == "invalid_field"
    assert "result" in receipts[0]["detail"]


def test_update_hypothesis_coerces_bare_string_evidence():
    document, receipts = apply_update(_doc_with_h1(), {"update_id": "u-ref", "ops": [{
        "op": "update_hypothesis", "hypothesis_id": "h1", "observed_replace_revision": 1,
        "status": "REFUTED",
        "contradicting_evidence": "option-2 listing already shows all 28 puns",
    }]}, now_ns=2)
    assert receipts[0]["accepted"]
    assert document["hypotheses"]["h1"]["contradicting_evidence"] == [
        "option-2 listing already shows all 28 puns"]


def test_roundtrip_through_store_keeps_lenient_shapes(tmp_path):
    with tempfile.TemporaryDirectory() as tmp:
        store = _store(tmp)
        store.submit({"update_id": "u0", "ops": [
            {"op": "add_hypothesis", "hypothesis_id": "h1", "statement": "a claim"}]})
        store.submit(INFEASIBLE_NO_RESULT)
        reloaded = store.load()
        assert reloaded["hypotheses"]["h1"]["attempts"]["h1-a1"]["status"] == "INFEASIBLE"
        receipts = submit_text(store, U0008_MESSAGE)
        assert receipts and receipts[0]["reason"] == "malformed_payload"
        assert store.load()["hypotheses"]["h1"]["attempts"]["h1-a1"]["result"] is None


# --------------------------- 创建态携带中途发现（2026-10-16 裁决，u-0005 形态）


RUNNING_WITH_FINDINGS = {
    "update_id": "u-running-findings",
    "ops": [{
        "op": "register_attempt",
        "hypothesis_id": "h1",
        "attempt_id": "h1-r1",
        "method": "Map open intent against the option-4 SSRF/LFI primitive hypothesis",
        "status": "RUNNING",
        "result": "option 4 exposes php://filter base64 read of /app/puns; flag path still blocked",
        "evidence": ["live response: Pun #0 returns base64 of 28 puns"],
    }],
}


def test_register_attempt_creation_state_may_carry_findings():
    document, receipts = apply_update(_doc_with_h1(), RUNNING_WITH_FINDINGS, now_ns=2)
    assert receipts[0]["accepted"]
    attempt = document["hypotheses"]["h1"]["attempts"]["h1-r1"]
    assert attempt["status"] == "RUNNING"  # 状态保持创建态
    assert attempt["result"] == RUNNING_WITH_FINDINGS["ops"][0]["result"]
    assert attempt["evidence"] == ["live response: Pun #0 returns base64 of 28 puns"]
    validate_document(document)

    _final, terminal = apply_update(document, {"update_id": "u-finalize", "ops": [{
        "op": "update_attempt", "hypothesis_id": "h1", "attempt_id": "h1-r1",
        "observed_attempt_revision": 2,
        "status": "FAILED", "failure_reason": "no alias bypass survived the live filter",
    }]}, now_ns=3)
    assert terminal[0]["accepted"]
    finished = _final["hypotheses"]["h1"]["attempts"]["h1-r1"]
    assert finished["status"] == "FAILED"
    assert finished["result"] == RUNNING_WITH_FINDINGS["ops"][0]["result"]  # 中途发现保留


def test_register_attempt_creation_state_still_rejects_failure_reason():
    op = {**RUNNING_WITH_FINDINGS["ops"][0], "failure_reason": "not finished yet"}
    _document, receipts = apply_update(_doc_with_h1(), {"update_id": "u-bad", "ops": [op]}, now_ns=2)
    assert receipts[0]["reason"] == "invalid_field"
    assert "failure_reason" in receipts[0]["detail"]
