"""按 failure class 的调度重试策略与 intent 级熔断。

w2-s42（run-20261004-a638fcacec52）证明 scheduler 对 ``failed`` 结局没有任何
上限、退避或熔断：同一 bootstrap intent 被领取 20 次、放弃 19 次，19 分 34 秒
零产出。本模块把任务结局（含 typed failure class）映射为：

- 不重试（熔断立即打开）：永久预算/合同耗尽、不可恢复配置错误；
- 极少重试：无模型输出、上游超时、断连、provider 错误（默认 2 次后熔断）；
- 格式重试：确有模型文本但违反 JSON 契约（默认 2 次后熔断）；
- 通用上限：未分类失败（默认 3 次后熔断）。

熔断键为 (project, task_type, intent)，worker 切换不会绕过同一 intent 的
失败计数；同一键任务成功一次即重置其全部失败计数。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

# ---------------------------------------------------------------- 策略矩阵

# 熔断立即打开（0 次重试）。
NO_RETRY_CLASSES = frozenset(
    {
        "budget_exhausted",  # 预留制下永久预算耗尽（stage-2 语义）
        "price_contract_expired",  # 冻结价格/合同过期，属不可恢复配置错误
        "provider_auth_failed",  # 凭据失败，重试只会重复 401/403
        "settlement_unavailable",  # 没有可恢复 session/容器，不是模型合同错误
        "settlement_failure",  # 已用尽一次结算重试，保留证据交给下一阶段
        "output_truncated",  # 已由同 session 结算重试处理，不再重跑 Explore
    }
)

# 极少重试：上游/模型访问层失败。
RARE_RETRY_CLASSES = frozenset(
    {
        "no_model_output",
        "upstream_timeout",
        "client_disconnected",
        "provider_error",
    }
)

# 格式失败：确有模型文本但违反 schema。输出截断已由同 session 的结算重试处理，
# 不再进入完整 Explore 重跑。
FORMAT_RETRY_CLASSES = frozenset({"contract_invalid"})

DEFAULT_RETRY_LIMITS = {
    "no_retry": 0,
    "rare": 2,
    "format": 2,
    "generic": 3,
}

# 熔断打开前的线性退避（秒）：连续失败第 n 次后至少等待 n*base 再派发。
DEFAULT_BACKOFF_BASE_SECONDS = {
    "no_retry": 0.0,
    "rare": 5.0,
    "format": 1.0,
    "generic": 2.0,
}

FAMILIES = (
    ("no_retry", NO_RETRY_CLASSES),
    ("rare", RARE_RETRY_CLASSES),
    ("format", FORMAT_RETRY_CLASSES),
)


def family_of(failure_class: str | None) -> str:
    if failure_class is None:
        return "generic"
    for family, classes in FAMILIES:
        if failure_class in classes:
            return family
    return "generic"


def outcome_failure_class(outcome: str) -> str | None:
    """从任务结局字符串解析 typed failure class（``failed:<class>``）。"""
    if outcome.startswith("failed:"):
        return outcome[len("failed:") :]
    return None


@dataclass
class FailureCircuit:
    failure_class: str
    consecutive_failures: int = 0
    backoff_until: float = 0.0
    opened_at: float | None = None
    last_failure_worker: str | None = None
    last_event: dict = field(default_factory=dict)


class FailurePolicy:
    """熔断注册表：key = (project_id, task_type, intent_id)。"""

    def __init__(
        self,
        *,
        retry_limits: dict[str, int] | None = None,
        backoff_base: dict[str, float] | None = None,
        clock=time.time,
    ) -> None:
        merged_limits = dict(DEFAULT_RETRY_LIMITS)
        merged_limits.update(retry_limits or {})
        merged_backoff = dict(DEFAULT_BACKOFF_BASE_SECONDS)
        merged_backoff.update(backoff_base or {})
        self.retry_limits = merged_limits
        self.backoff_base = merged_backoff
        self.clock = clock
        self.circuits: dict[tuple[str, str, str | None], dict[str, FailureCircuit]] = {}

    # ---------------------------------------------------------------- 查询

    def retry_limit(self, failure_class: str | None) -> int:
        return self.retry_limits[family_of(failure_class)]

    def blocked_circuit(self, key, now: float | None = None) -> FailureCircuit | None:
        """返回该 key 当前处于熔断打开状态的 circuit（无则 None）。"""
        now = self.clock() if now is None else now
        for circuit in self.circuits.get(key, {}).values():
            if circuit.opened_at is not None:
                return circuit
        return None

    def in_backoff(self, key, now: float | None = None) -> FailureCircuit | None:
        """返回该 key 仍在退避窗口内的 circuit（无则 None）。"""
        now = self.clock() if now is None else now
        for circuit in self.circuits.get(key, {}).values():
            if circuit.opened_at is None and circuit.backoff_until > now:
                return circuit
        return None

    def describe(self, key) -> list[dict]:
        return [
            {
                "failure_class": circuit.failure_class,
                "retry_count": circuit.consecutive_failures,
                "retry_limit": self.retry_limit(circuit.failure_class),
                "backoff_remaining": max(0.0, circuit.backoff_until - self.clock()),
                "circuit_opened": circuit.opened_at is not None,
                "last_failure_worker": circuit.last_failure_worker,
            }
            for circuit in self.circuits.get(key, {}).values()
        ]

    # ---------------------------------------------------------------- 变更

    def record_failure(self, key, failure_class: str | None, worker: str, now: float | None = None) -> dict:
        """记录一次失败，返回结构化事件字段（retry_count/retry_limit/...）。"""
        now = self.clock() if now is None else now
        klass = failure_class or "generic"
        family = family_of(failure_class)
        limit = self.retry_limits[family]
        per_key = self.circuits.setdefault(key, {})
        circuit = per_key.get(klass)
        if circuit is None:
            circuit = FailureCircuit(failure_class=klass)
            per_key[klass] = circuit
        circuit.consecutive_failures += 1
        worker_switch = circuit.last_failure_worker is not None and circuit.last_failure_worker != worker
        circuit.last_failure_worker = worker
        circuit_opened = False
        terminal_reason = None
        if limit == 0:
            circuit.opened_at = now
            circuit_opened = True
            terminal_reason = f"circuit_open:{klass}"
        elif circuit.consecutive_failures > limit:
            circuit.opened_at = now
            circuit_opened = True
            terminal_reason = f"circuit_open:{klass}"
        else:
            circuit.backoff_until = now + circuit.consecutive_failures * self.backoff_base[family]
        event = {
            "failure_class": klass,
            "retry_count": circuit.consecutive_failures,
            "retry_limit": limit,
            "backoff": max(0.0, circuit.backoff_until - now),
            "circuit_opened": circuit_opened,
            "terminal_reason": terminal_reason,
            "worker_switch": worker_switch,
        }
        circuit.last_event = dict(event)
        return event

    def record_success(self, key) -> None:
        """同一 intent 的任务成功一次即重置其全部失败计数。"""
        self.circuits.pop(key, None)
