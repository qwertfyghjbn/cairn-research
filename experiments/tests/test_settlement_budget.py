from __future__ import annotations

import pytest

from experiments.budget.ledger import AdmissionDenied, RequestLedger
from experiments.model_proxy.server import request_bucket


def test_request_bucket_separates_conclude_from_explore() -> None:
    assert request_bucket({"messages": [{"role": "user", "content": "This is the conclude phase."}]}) == "settlement"
    assert request_bucket({"messages": [{"role": "user", "content": "Conclude retry\nreturn JSON"}]}) == "settlement"
    assert request_bucket({"messages": [{"role": "user", "content": "keep exploring"}]}) == "explore"


def test_each_active_explore_gets_two_settlement_reservations() -> None:
    ledger = RequestLedger(
        call_limit=10,
        settlement_reserve_per_worker=2,
        settlement_workers=("pi-001", "pi-002"),
    )

    # 10 - 2*2 = 6 次 Explore 额度，先让 Explore 用完。
    for _ in range(6):
        ledger.admit("pi-001", bucket="explore")
    with pytest.raises(AdmissionDenied) as denied:
        ledger.admit("pi-001", bucket="explore")
    assert str(denied.value) == "llm_calls"

    # 两个 Explore 各自保留 2 次结算，不互相占用。
    for _ in range(2):
        ledger.admit("pi-001", bucket="settlement")
        ledger.admit("pi-002", bucket="settlement")
    with pytest.raises(AdmissionDenied) as denied:
        ledger.admit("pi-001", bucket="settlement")
    assert str(denied.value) == "settlement_unavailable"

    snapshot = ledger.snapshot()
    assert snapshot["settlement_reserved_calls"] == 4
    assert snapshot["settlement_used_calls"] == 4
    assert snapshot["settlement_remaining_calls"] == 0
    assert snapshot["attempted"] == 10


def test_settlement_reserve_is_not_borrowed_by_other_worker() -> None:
    ledger = RequestLedger(
        call_limit=4,
        settlement_reserve_per_worker=2,
        settlement_workers=("pi-001", "pi-002"),
    )
    for _ in range(2):
        ledger.admit("pi-001", bucket="settlement")
        ledger.admit("pi-002", bucket="settlement")
    with pytest.raises(AdmissionDenied) as denied:
        ledger.admit("pi-001", bucket="settlement")
    assert str(denied.value) in {"budget_reserved", "llm_calls", "settlement_unavailable"}


def test_without_reserve_explore_uses_full_call_limit() -> None:
    ledger = RequestLedger(call_limit=3)
    for _ in range(3):
        ledger.admit("pi-001", bucket="explore")
    with pytest.raises(AdmissionDenied) as denied:
        ledger.admit("pi-001", bucket="explore")
    assert str(denied.value) == "llm_calls"
