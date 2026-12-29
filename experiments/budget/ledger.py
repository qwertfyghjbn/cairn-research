"""原子请求准入和真实 usage 记账，不将未知消耗记为零。"""

from __future__ import annotations

import copy
import threading
import time
import uuid
from decimal import Decimal
from datetime import datetime, timezone


def utc_now():
    return datetime.now(timezone.utc).isoformat()


class AdmissionDenied(RuntimeError):
    def __init__(self, reason, *, limit=None, observed=None):
        super().__init__(reason)
        self.limit = limit
        self.observed = observed


# admit() 的 temporary 拒绝（有在途未结算调用时的预留竞争 / 重复请求身份）；
# 其余拒绝（input_tokens、output_tokens、cost_usd、llm_calls、wall_clock_seconds、
# closed_reason、price_contract_expired 等）在预留制下都是确定性的永久拒绝，
# 继续重试不可能重新准入。
TEMPORARY_DENY_REASONS = frozenset({"budget_reserved", "duplicate_request"})


def is_permanent_denial(reason: str) -> bool:
    """该拒绝理由是否代表永久性预算/合同耗尽（重试必然失败）。"""
    return reason not in TEMPORARY_DENY_REASONS


class RequestLedger:
    def __init__(self, *, call_limit=None, deadline_ns=None, input_limit=None, output_limit=None,
                 cost_limit=None, input_upper_bound=None, output_limit_enforced=False, price=None,
                 settlement_reserve_per_worker=0, settlement_workers=()):
        if call_limit is not None and (type(call_limit) is not int or call_limit < 1):
            raise ValueError("call_limit 必须是正整数或 null")
        if type(settlement_reserve_per_worker) is not int or settlement_reserve_per_worker < 0:
            raise ValueError("settlement_reserve_per_worker 必须是非负整数")
        self.call_limit = call_limit
        self.deadline_ns = deadline_ns
        self.lock = threading.Lock()
        self.calls = {}
        self.closed_reason = None
        self.settlement_reserve_per_worker = settlement_reserve_per_worker
        self.settlement_workers = tuple(settlement_workers)
        self.settlement_used = {worker: 0 for worker in self.settlement_workers}
        self.input_limit, self.output_limit = input_limit, output_limit
        self.cost_limit = Decimal(str(cost_limit)) if cost_limit is not None else None
        self.input_upper_bound, self.output_limit_enforced, self.price = input_upper_bound, output_limit_enforced, price
        for value in (input_limit, output_limit, input_upper_bound):
            if value is not None and (type(value) is not int or value < 1):
                raise ValueError("token 限额和上界必须是正整数")
        if self.cost_limit is not None and (not self.cost_limit.is_finite() or self.cost_limit < 0):
            raise ValueError("费用限额无效")
        if (input_limit is not None or cost_limit is not None) and input_upper_bound is None:
            raise ValueError("硬预算需要可靠的输入上界")
        if (output_limit is not None or cost_limit is not None) and not output_limit_enforced:
            raise ValueError("硬预算需要 Provider 强制最大输出")
        if cost_limit is not None and price is None:
            raise ValueError("费用限额需要冻结价格表")
        self.exhaustion = None
        self.metering_failure = None
        self.identities = {}

    def _accounted(self):
        inputs = outputs = 0
        cost = Decimal(0)
        for row in self.calls.values():
            reserve = row["reservation"]
            inputs += row["usage"]["input_tokens"] if row["usage"] else reserve["input_tokens"]
            outputs += row["usage"]["output_tokens"] if row["usage"] else reserve["output_tokens"]
            cost += Decimal(row["settled_cost_usd"]) if row.get("settled_cost_usd") is not None else Decimal(reserve["cost_usd"])
        return inputs, outputs, cost

    def _deny(self, kind, limit, observed, *, temporary=False):
        recorded_limit = float(limit) if isinstance(limit, Decimal) else limit
        recorded_observed = float(observed) if isinstance(observed, Decimal) else observed
        if not temporary:
            self.exhaustion = {"budget_type": kind, "limit": recorded_limit, "observed": recorded_observed}
        raise AdmissionDenied(
            "budget_reserved" if temporary else kind,
            limit=recorded_limit,
            observed=recorded_observed,
        )

    def admit(self, worker_id, *, phase="unattributed", output_upper_bound=0, input_upper_bound=None,
              request_id=None, bucket="explore"):
        if bucket not in ("explore", "settlement"):
            raise ValueError("bucket 必须是 explore 或 settlement")
        if bucket == "settlement" and not self.settlement_workers:
            # 旧 run 没有配置预留时退回普通额度，避免把 conclude 请求直接拒绝。
            bucket = "explore"
        with self.lock:
            if request_id is not None and request_id in self.identities:
                raise AdmissionDenied("duplicate_request")
            if self.closed_reason:
                raise AdmissionDenied(self.closed_reason)
            stamp = utc_now()
            if hasattr(self.price, "valid_at") and not self.price.valid_at(stamp):
                self.closed_reason = "price_contract_expired"
                raise AdmissionDenied(self.closed_reason)
            if self.deadline_ns is not None and time.monotonic_ns() >= self.deadline_ns:
                self._deny("wall_clock_seconds", 0, 0)
            if bucket == "settlement":
                used = self.settlement_used.get(worker_id, 0)
                if worker_id not in self.settlement_used or used >= self.settlement_reserve_per_worker:
                    self._deny("settlement_unavailable", self.settlement_reserve_per_worker, used)
                if self.call_limit is not None and len(self.calls) >= self.call_limit:
                    self._deny("llm_calls", self.call_limit, len(self.calls))
            else:
                reserved = sum(max(0, self.settlement_reserve_per_worker - self.settlement_used.get(worker, 0))
                               for worker in self.settlement_workers)
                if self.call_limit is not None and len(self.calls) >= self.call_limit - reserved:
                    self._deny("llm_calls", self.call_limit, len(self.calls) + reserved)
            if type(output_upper_bound) is not int or output_upper_bound < 0:
                raise ValueError("输出预留无效")
            if input_upper_bound is not None and (type(input_upper_bound) is not int or input_upper_bound < 0
                    or self.input_upper_bound is None or input_upper_bound > self.input_upper_bound):
                raise ValueError("逐请求输入计量超出冻结合同")
            proposed_input = input_upper_bound if input_upper_bound is not None else self.input_upper_bound or 0
            proposed_output = output_upper_bound if self.output_limit_enforced else 0
            proposed_cost = self.price.amount(proposed_input, proposed_output) if self.price else Decimal(0)
            a, b, c = self._accounted()
            pending = any(row["status"] == "pending" for row in self.calls.values())
            for kind, limit, observed in (("input_tokens", self.input_limit, a + proposed_input),
                                          ("output_tokens", self.output_limit, b + proposed_output),
                                          ("cost_usd", self.cost_limit, c + proposed_cost)):
                if limit is not None and observed > limit:
                    self._deny(kind, limit, observed, temporary=pending)
            call_id = "call-" + uuid.uuid4().hex
            self.calls[call_id] = {"call_id": call_id, "worker_id": worker_id, "phase": phase,
                                   "started_ns": time.monotonic_ns(), "started_utc": stamp,
                                   "request_id": request_id, "status": "pending",
                                   "usage": None, "cost_usd": None,
                                   "reservation": {"input_tokens": proposed_input, "output_tokens": proposed_output,
                                                   "cost_usd": str(proposed_cost)}}
            if request_id is not None:
                self.identities[request_id] = call_id
            if bucket == "settlement":
                self.settlement_used[worker_id] = self.settlement_used.get(worker_id, 0) + 1
            return call_id

    def finish(self, call_id, *, status, usage=None, cost_usd=None):
        with self.lock:
            row = self.calls[call_id]
            if row["status"] != "pending":
                raise ValueError("请求不能重复结算")
            ended = utc_now()
            row["finished_utc"] = ended
            row["cost_basis"] = "unknown; reservation_retained"
            if usage is not None:
                a, b = usage["input_tokens"], usage["output_tokens"]
                if (self.input_upper_bound is not None and a > row["reservation"]["input_tokens"]) or (
                        self.output_limit_enforced and b > row["reservation"]["output_tokens"]):
                    self.metering_failure = "provider_usage_exceeds_reserved_bound"
                    self.closed_reason = "provider_failure"
                if self.price:
                    if hasattr(self.price, "settlement"):
                        amount, basis = self.price.settlement(usage, row["started_utc"], ended)
                        row["cost_basis"] = basis
                    else:
                        amount = self.price.amount(a, b)
                        row["cost_basis"] = "frozen_flat_tariff"
                    if amount is not None:
                        cost_usd = float(amount)
                        row["settled_cost_usd"] = str(amount)
                    else:
                        cost_usd = None
            if hasattr(self.price, "settlement") and usage is None:
                cost_usd = None
            if cost_usd is not None and "settled_cost_usd" not in row:
                row["settled_cost_usd"] = str(cost_usd)
            if usage is None and status == "completed" and any(x is not None for x in (self.input_limit, self.output_limit, self.cost_limit)):
                self.metering_failure = "provider_usage_missing"
                self.closed_reason = "provider_failure"
            row.update(status=status, usage=copy.deepcopy(usage), cost_usd=cost_usd,
                       finished_ns=time.monotonic_ns())

    def close(self, reason="run_stopped"):
        with self.lock:
            self.closed_reason = self.closed_reason or reason

    def snapshot(self):
        with self.lock:
            rows = copy.deepcopy(list(self.calls.values()))
            usage_known = all(row["usage"] is not None for row in rows)
            cost_known = all(row["cost_usd"] is not None for row in rows)
            a, b, c = self._accounted()
            return {"attempted": len(rows), "completed": sum(row["status"] == "completed" for row in rows),
                    "pending": sum(row["status"] == "pending" for row in rows),
                    "input_tokens": sum(row["usage"]["input_tokens"] for row in rows) if usage_known else None,
                    "output_tokens": sum(row["usage"]["output_tokens"] for row in rows) if usage_known else None,
                    "cost_usd": sum(row["cost_usd"] for row in rows) if cost_known else None,
                    "call_limit": self.call_limit, "closed_reason": self.closed_reason, "calls": rows,
                    "settlement_reserve_per_worker": self.settlement_reserve_per_worker,
                    "settlement_reserved_calls": self.settlement_reserve_per_worker * len(self.settlement_workers),
                    "settlement_used_calls": sum(self.settlement_used.values()),
                    "settlement_remaining_calls": sum(
                        max(0, self.settlement_reserve_per_worker - self.settlement_used.get(worker, 0))
                        for worker in self.settlement_workers),
                    "accounted_input_tokens": a, "accounted_output_tokens": b, "accounted_cost_usd": str(c),
                    "known_input_tokens": sum(r["usage"]["input_tokens"] for r in rows if r["usage"]),
                    "known_output_tokens": sum(r["usage"]["output_tokens"] for r in rows if r["usage"]),
                    "known_cost_usd": str(sum((Decimal(r["settled_cost_usd"]) for r in rows if r.get("settled_cost_usd") is not None), Decimal(0))),
                    "retained_cost_reservation_usd": str(sum((Decimal(r["reservation"]["cost_usd"]) for r in rows if r.get("settled_cost_usd") is None), Decimal(0))),
                    "unknown_usage_calls": sum(r["usage"] is None for r in rows),
                    "invoice_cost_usd": None,
                    "exhaustion": copy.deepcopy(self.exhaustion), "metering_failure": self.metering_failure}
