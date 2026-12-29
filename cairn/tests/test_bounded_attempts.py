"""有界 Attempt 合同：条数上限、字段截断、回执、以及"超限不影响 Fact"。

2026-11-01 的 192 调用 A/B 显示：短合同仍然截断，因为一次 Conclude 写了 5–6 条
attempt、字段 100–550 字符，围栏 3.5k 字符。这里的上限来自离线校准
（121 条历史 attempt + 42 条真实 Conclude）。
"""
from __future__ import annotations

from cairn.dispatcher.contracts import parse_json_output, validate_explore_payload
from cairn.dispatcher.ledger.document import (
    ATTEMPT_LIMIT_PER_PAYLOAD,
    FIELD_LIMITS,
    apply_update,
    new_document,
)


def _attempt(hid: str, aid: str, *, method: str = "run", result: str = "done",
             evidence: list[str] | None = None) -> dict:
    return {
        "op": "register_attempt",
        "hypothesis_id": hid,
        "attempt_id": aid,
        "method": method,
        "status": "SUCCESS",
        "result": result,
        "evidence": evidence if evidence is not None else ["/tmp/log"],
    }


def _seed() -> dict:
    doc, receipts = apply_update(
        new_document("t"),
        {"update_id": "u0", "ops": [
            {"op": "add_hypothesis", "hypothesis_id": "h1", "statement": "claim"},
        ]},
        now_ns=1,
    )
    assert receipts[0]["accepted"]
    return doc


def test_attempt_count_is_capped_and_the_rest_are_receipted():
    doc = _seed()
    ops = [_attempt("h1", f"a{i}", method=f"run variant {i}") for i in range(ATTEMPT_LIMIT_PER_PAYLOAD + 1)]
    doc, receipts = apply_update(doc, {"update_id": "u1", "ops": ops}, now_ns=2)

    accepted = [r for r in receipts if r["accepted"]]
    rejected = [r for r in receipts if not r["accepted"]]
    assert len(accepted) == ATTEMPT_LIMIT_PER_PAYLOAD
    assert len(rejected) == 1
    assert rejected[0]["reason"] == "too_many_ops"
    assert len(doc["hypotheses"]["h1"]["attempts"]) == ATTEMPT_LIMIT_PER_PAYLOAD


def test_over_long_fields_are_truncated_not_rejected():
    doc = _seed()
    long_method = "m" * (FIELD_LIMITS["method"] + 50)
    long_result = "r" * (FIELD_LIMITS["result"] + 50)
    long_evidence = "e" * (FIELD_LIMITS["evidence"] + 50)
    doc, receipts = apply_update(doc, {"update_id": "u1", "ops": [
        _attempt("h1", "a1", method=long_method, result=long_result, evidence=[long_evidence]),
    ]}, now_ns=2)

    assert receipts[0]["accepted"] is True
    assert sorted(receipts[0]["truncated_fields"]) == ["evidence", "method", "result"]
    stored = doc["hypotheses"]["h1"]["attempts"]["a1"]
    assert len(stored["method"]) == FIELD_LIMITS["method"]
    assert len(stored["result"]) == FIELD_LIMITS["result"]
    assert len(stored["evidence"][0]) == FIELD_LIMITS["evidence"]


def test_evidence_list_is_capped_at_two_items():
    doc = _seed()
    doc, receipts = apply_update(doc, {"update_id": "u1", "ops": [
        _attempt("h1", "a1", evidence=["a", "b", "c"]),
    ]}, now_ns=2)

    assert receipts[0]["accepted"] is True
    assert "evidence_count" in receipts[0]["truncated_fields"]
    assert doc["hypotheses"]["h1"]["attempts"]["a1"]["evidence"] == ["a", "b"]


def test_add_hypothesis_statement_is_capped():
    doc = new_document("t")
    long_statement = "s" * (FIELD_LIMITS["statement"] + 40)
    doc, receipts = apply_update(doc, {"update_id": "u1", "ops": [
        {"op": "add_hypothesis", "hypothesis_id": "h1", "statement": long_statement},
    ]}, now_ns=1)

    assert receipts[0]["accepted"] is True
    assert receipts[0]["truncated_fields"] == ["statement"]
    assert len(doc["hypotheses"]["h1"]["statement"]) == FIELD_LIMITS["statement"]


def test_a_rejected_attempt_op_does_not_block_the_terminal_json():
    """同一条消息里围栏被拒，终局 JSON 仍然要能解析成 Fact。"""
    text = (
        '{"accepted": true, "data": {"description": "confirmed fact"}}\n'
        '```ledger\n'
        '{"update_id": "u1", "ops": ['
        '{"op": "register_attempt", "hypothesis_id": "nope", "attempt_id": "a1", '
        '"method": "m", "status": "SUCCESS", "result": "r", "evidence": ["/tmp/x"]}]}\n'
        '```\n'
    )
    payload = parse_json_output(text)
    kind, description = validate_explore_payload(payload)
    assert kind == "fact"
    assert description == "confirmed fact"


def test_json_first_survives_a_truncated_fence():
    """JSON 在前：即使围栏被截断，JSON 也已经完整。"""
    text = (
        '{"accepted": true, "data": {"description": "confirmed fact"}}\n'
        '```ledger\n{"update_id": "u1", "ops": [{"op": "register_attempt", "hypothesis_id": "h1", '
    )
    payload = parse_json_output(text)
    kind, description = validate_explore_payload(payload)
    assert kind == "fact"
    assert description == "confirmed fact"
