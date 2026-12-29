"""模型输出失败的类型化传播。

区分两类根本不同的故障：

- 没有模型输出（provider/网关/预算层面的上游失败，模型从未产生文本）；
- 模型确实输出了文本但违反 conclude/execute JSON 契约。

w2-s42（run-20261004-a638fcacec52）证明把前者伪装成后者会把
"网关 429/出口停摆" 误报成 "accepted must be true or false"，
并误导排障方向。adapter 在无模型输出时必须抛 ModelOutputError，
而不是把整个 worker transcript 当作模型文本交给 parser。
"""

from __future__ import annotations

# 失败类别按调度语义分组（scheduler 依此选择重试策略，见 scheduler/failure_policy.py）。
FAILURE_CLASS_BUDGET_EXHAUSTED = "budget_exhausted"
FAILURE_CLASS_PROVIDER_ERROR = "provider_error"
FAILURE_CLASS_UPSTREAM_TIMEOUT = "upstream_timeout"
FAILURE_CLASS_CLIENT_DISCONNECTED = "client_disconnected"
FAILURE_CLASS_NO_MODEL_OUTPUT = "no_model_output"
FAILURE_CLASS_CONTRACT_INVALID = "contract_invalid"
FAILURE_CLASS_OUTPUT_TRUNCATED = "output_truncated"
FAILURE_CLASS_SETTLEMENT_UNAVAILABLE = "settlement_unavailable"
FAILURE_CLASS_SETTLEMENT_FAILURE = "settlement_failure"
FAILURE_CLASS_PROVIDER_AUTH = "provider_auth_failed"

FAILURE_CLASSES = (
    FAILURE_CLASS_BUDGET_EXHAUSTED,
    FAILURE_CLASS_PROVIDER_ERROR,
    FAILURE_CLASS_UPSTREAM_TIMEOUT,
    FAILURE_CLASS_CLIENT_DISCONNECTED,
    FAILURE_CLASS_NO_MODEL_OUTPUT,
    FAILURE_CLASS_CONTRACT_INVALID,
    FAILURE_CLASS_OUTPUT_TRUNCATED,
    FAILURE_CLASS_SETTLEMENT_UNAVAILABLE,
    FAILURE_CLASS_SETTLEMENT_FAILURE,
    FAILURE_CLASS_PROVIDER_AUTH,
)

# 模型代理预算准入的拒绝理由（experiments/budget/ledger.py AdmissionDenied 的
# str(exc) 值经 HTTP 429 body 回显，Pi 会把它渲染进 errorMessage）。
BUDGET_DENY_REASONS = frozenset(
    {
        "input_tokens",
        "output_tokens",
        "cost_usd",
        "llm_calls",
        "wall_clock_seconds",
        "budget_reserved",
        "price_contract_expired",
    }
)

_TIMEOUT_MARKERS = ("timeout", "timed out", "etimedout", "deadline")
_DISCONNECT_MARKERS = ("disconnect", "econnreset", "epipe", "connection closed", "closed connection")
_AUTH_MARKERS = ("401", "403", "unauthorized", "invalid api key", "invalid_api_key",
                 "authentication", "permission denied", "forbidden")


class ModelOutputError(RuntimeError):
    """worker 证据表明模型没有产生可用输出；不得进入 JSON parser。"""

    def __init__(self, failure_class: str, detail: str = "") -> None:
        if failure_class not in FAILURE_CLASSES:
            raise ValueError(f"unknown failure class: {failure_class}")
        self.failure_class = failure_class
        self.detail = detail
        super().__init__(f"{failure_class}: {detail}" if detail else failure_class)


def classify_upstream_error(message: str) -> str:
    """把 CLI 渲染的上游错误消息（如 "429 input_tokens"）映射到失败类别。

    只依据字符串可见证据分类；无法识别时保守归为 provider_error，
    不得把未知错误臆断为预算或契约问题。
    """
    lowered = (message or "").strip().lower()
    if not lowered:
        return FAILURE_CLASS_PROVIDER_ERROR
    for reason in BUDGET_DENY_REASONS:
        # 精确子串（"input_tokens"）而非词片段，避免把普通错误文本误判为预算拒绝。
        if reason in lowered:
            return FAILURE_CLASS_BUDGET_EXHAUSTED
    if any(marker in lowered for marker in _AUTH_MARKERS):
        return FAILURE_CLASS_PROVIDER_AUTH
    if any(marker in lowered for marker in _TIMEOUT_MARKERS):
        return FAILURE_CLASS_UPSTREAM_TIMEOUT
    if any(marker in lowered for marker in _DISCONNECT_MARKERS):
        return FAILURE_CLASS_CLIENT_DISCONNECTED
    return FAILURE_CLASS_PROVIDER_ERROR
