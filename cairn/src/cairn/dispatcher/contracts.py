from __future__ import annotations

import re
from typing import Any

from cairn.dispatcher.output_parser import iter_json_objects
from cairn.dispatcher.workers.failures import FAILURE_CLASS_CONTRACT_INVALID

# 台账里的 Next 引用：<hypothesisId>/next@<N>。
_SOURCE_NEXT_RE = re.compile(r"^\S+/next@[0-9]+$")


class ContractViolation(ValueError):
    """模型确实输出了文本，但违反了当前阶段的 JSON 契约。

    继承 ValueError 以兼容既有 except 路径；消息必须以 "contract_invalid:" 开头，
    与"无模型输出"（ModelOutputError）在日志中可区分。
    """

    failure_class = FAILURE_CLASS_CONTRACT_INVALID


def _violation(reason: str) -> ContractViolation:
    return ContractViolation(f"contract_invalid: {reason}")


def _describe_shape(payload: dict[str, Any]) -> str:
    return "{" + ", ".join(sorted(payload)) + "}" if isinstance(payload, dict) else repr(payload)


def _is_skipped_sidecar(payload: dict[str, Any]) -> bool:
    """旁路对象不是阶段 completion。

    ``fact_commit`` 是 recovery 的中途事实。``update_id`` + ``ops`` 是 Ledger
    更新。两者都可以和正式 completion 出现在同一段模型文本里；单独出现时
    与找不到 JSON 一样，不能当成 fact/intent。
    """
    if set(payload) == {"fact_commit"}:
        return True
    keys = set(payload)
    if {"evidence_assessment", "disposition", "intent_id"} <= keys and "accepted" not in keys and "data" not in keys:
        return True
    return "update_id" in keys and "ops" in keys and "accepted" not in keys and "data" not in keys


def parse_json_output(stdout: str) -> dict[str, Any]:
    """阶段完成对象。旁路对象和普通 JSON 示例跳过后看最后一个阶段形状。

    模型可能先给示例 JSON，再给真正的 completion；取最后一个带
    ``accepted``/``data`` 的对象；没有 wrapper 时取最后一个裸阶段对象。
    """
    candidates = [
        payload for payload in iter_json_objects(stdout)
        if not _is_skipped_sidecar(payload) and _looks_like_stage(payload)
    ]
    if not candidates:
        raise ValueError("no JSON object found in output")
    for payload in reversed(candidates):
        if "accepted" in payload or "data" in payload:
            return payload
    return candidates[-1]


def _looks_like_stage(payload: dict[str, Any]) -> bool:
    keys = set(payload)
    if "accepted" in keys or "data" in keys:
        return True
    if keys == {"description"}:
        return True
    return any(key in keys for key in ("fact", "complete", "intents", "intent"))


def _unwrap_wrapped_payload(payload: dict[str, Any]) -> tuple[bool | None, dict[str, Any] | None]:
    accepted = payload.get("accepted")
    if accepted is False:
        return False, None
    if accepted is True:
        data = payload.get("data")
        if not isinstance(data, dict):
            raise _violation("accepted wrapper requires a data object")
        return True, data
    if accepted is not None:
        raise _violation(f"accepted must be a boolean, got {accepted!r}")
    return None, None


def _is_dict(value: Any) -> bool:
    return isinstance(value, dict)


def _looks_like_reason_data(payload: dict[str, Any]) -> bool:
    if not isinstance(payload, dict):
        return False
    keys = set(payload)
    if keys == {"complete"}:
        complete = payload["complete"]
        return isinstance(complete, dict) and "from" in complete and "description" in complete
    if keys == {"intents"}:
        return isinstance(payload["intents"], list)
    if keys == {"intent"}:
        intent = payload["intent"]
        return isinstance(intent, dict) and "from" in intent and "description" in intent
    return False


def _looks_like_bootstrap_execute_data(payload: dict[str, Any]) -> bool:
    if not isinstance(payload, dict) or set(payload) != {"fact", "complete"}:
        return False
    return _is_dict(payload.get("fact")) and _is_dict(payload.get("complete"))


def _looks_like_bootstrap_conclude_data(payload: dict[str, Any]) -> bool:
    if not isinstance(payload, dict):
        return False
    keys = set(payload)
    if keys not in ({"fact"}, {"fact", "complete"}):
        return False
    return _is_dict(payload.get("fact"))


def _looks_like_explore_data(payload: dict[str, Any]) -> bool:
    return isinstance(payload, dict) and set(payload) == {"description"}


def validate_reason_payload(
    payload: dict[str, Any], open_intents_empty: bool, max_intents: int,
) -> tuple[str, dict[str, Any] | list[dict[str, Any]] | None]:
    accepted, data = _unwrap_wrapped_payload(payload)
    if accepted is False:
        return "rejected", None
    if accepted is None:
        if not _looks_like_reason_data(payload):
            raise _violation(
                f"reason payload shape {_describe_shape(payload)} does not match contract "
                "(expected accepted boolean wrapper or bare complete/intents payload)"
            )
        data = payload
    if not isinstance(data, dict):
        raise _violation("reason data must be an object")
    complete = data.get("complete")
    intents = data.get("intents")
    # backward compat: accept singular "intent" key from LLMs
    if intents is None:
        singular = data.get("intent")
        if isinstance(singular, dict):
            intents = [singular]
    if complete is not None:
        if intents is not None:
            raise _violation("complete and intents cannot coexist")
        if not isinstance(complete, dict) or "from" not in complete or "description" not in complete:
            raise _violation("invalid complete payload")
        return "complete", complete
    if intents is not None:
        if not isinstance(intents, list):
            raise _violation("intents must be an array")
        for i, intent in enumerate(intents):
            if not isinstance(intent, dict) or "from" not in intent or "description" not in intent:
                raise _violation(f"invalid intent at index {i}")
            source_next = intent.get("source_next")
            if source_next is not None:
                if not isinstance(source_next, str) or not source_next.strip():
                    raise _violation(f"source_next at index {i} must be a non-empty string")
                if _SOURCE_NEXT_RE.match(source_next.strip()) is None:
                    raise _violation(
                        f"source_next at index {i} must look like <hypothesisId>/next@<N>"
                    )
                intent["source_next"] = source_next.strip()
        if not intents and open_intents_empty:
            raise _violation("intents must not be empty when open_intents is empty")
        intents = intents[:max_intents]
        if not intents:
            return "noop", None
        return "intents", intents
    if open_intents_empty:
        raise _violation("intents is required when open_intents is empty")
    return "noop", None


def validate_bootstrap_execute_payload(payload: dict[str, Any]) -> tuple[str, dict[str, str] | None]:
    accepted, data = _unwrap_wrapped_payload(payload)
    if accepted is False:
        return "rejected", None
    if accepted is None:
        if not _looks_like_bootstrap_execute_data(payload):
            raise _violation(
                f"bootstrap payload shape {_describe_shape(payload)} does not match contract "
                "(expected accepted boolean wrapper or bare fact+complete payload)"
            )
        data = payload
    if not isinstance(data, dict):
        raise _violation("bootstrap data must be an object")

    fact = data.get("fact")
    if not isinstance(fact, dict):
        raise _violation("fact is required")
    fact_description = fact.get("description")
    if not isinstance(fact_description, str) or not fact_description.strip():
        raise _violation("fact.description is required")

    result = {"fact_description": fact_description.strip()}
    complete = data.get("complete")
    if complete is None:
        raise _violation("complete is required")
    if not isinstance(complete, dict):
        raise _violation("complete must be an object")
    complete_description = complete.get("description")
    if not isinstance(complete_description, str) or not complete_description.strip():
        raise _violation("complete.description is required")
    result["complete_description"] = complete_description.strip()
    return "complete", result


def validate_bootstrap_conclude_payload(payload: dict[str, Any]) -> tuple[str, str | None]:
    accepted, data = _unwrap_wrapped_payload(payload)
    if accepted is False:
        return "rejected", None
    if accepted is None:
        if not _looks_like_bootstrap_conclude_data(payload):
            raise _violation(
                f"conclude payload shape {_describe_shape(payload)} does not match contract "
                "(expected accepted boolean wrapper or bare fact payload)"
            )
        data = payload
    if not isinstance(data, dict):
        raise _violation("conclude data must be an object")
    extra_keys = set(data) - {"fact", "complete"}
    if extra_keys:
        raise _violation(f"unexpected keys in conclude payload: {sorted(extra_keys)}")
    fact = data.get("fact")
    if not isinstance(fact, dict):
        raise _violation("fact is required")
    fact_description = fact.get("description")
    if not isinstance(fact_description, str) or not fact_description.strip():
        raise _violation("fact.description is required")
    return "fact", fact_description.strip()


def validate_explore_payload(payload: dict[str, Any]) -> tuple[str, str | None]:
    accepted, data = _unwrap_wrapped_payload(payload)
    if accepted is False:
        return "rejected", None
    if accepted is None:
        if not _looks_like_explore_data(payload):
            raise _violation(
                f"explore payload shape {_describe_shape(payload)} does not match contract "
                "(expected accepted boolean wrapper or bare description payload)"
            )
        data = payload
    if not isinstance(data, dict):
        raise _violation("explore data must be an object")
    description = data.get("description")
    if not isinstance(description, str) or not description.strip():
        raise _violation("description is required")
    return "fact", description.strip()
