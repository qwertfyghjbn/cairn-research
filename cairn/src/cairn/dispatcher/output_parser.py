from __future__ import annotations

import json
import re
from collections.abc import Iterator
from typing import Any

# 台账 op 与阶段 completion 都是 JSON 对象。解析阶段结果时只跳过这两类旁路，
# 不因为 ledger 围栏是否闭合而丢弃围栏之后的文本：未闭合围栏只说明 ledger
# 这一侧失败，不能连带吞掉终局 JSON。
LEDGER_OPS = frozenset(
    {
        "add_hypothesis",
        "update_hypothesis",
        "register_attempt",
        "update_attempt",
        "set_next_experiment",
        "classify_target",
    }
)

LEDGER_OPEN_RE = re.compile(r"```[ \t]*ledger[ \t]*\r?\n", re.IGNORECASE)
FENCE = "```"
DECODER = json.JSONDecoder()


def extract_json_object(text: str) -> dict[str, Any]:
    for payload in iter_json_objects(text):
        return payload
    raise ValueError("no JSON object found in output")


def iter_json_objects(text: str) -> Iterator[dict[str, Any]]:
    """按出现顺序产出阶段 JSON 对象，跳过 Ledger/Fact/Review 旁路对象。

    Ledger 围栏按结构隔离，而不是按“第一个未闭合围栏截到末尾”：

    - 围栏后的第一个 JSON 对象如果是完整的 ``{"update_id", "ops"}``，只跳过
      这个对象（以及紧随其后的闭合围栏），之后仍继续找终局 JSON；
    - 如果这个对象不完整，但有闭合围栏，跳过整个围栏；
    - 如果既不完整也没有闭合围栏，无法区分“未闭合载荷内部”和“载荷之后的
      终局 JSON”，此时跳过到文本末尾，宁可不返回答案，也不把载荷内部碰巧
      像 ``accepted/data/description`` 的对象识别成阶段结果。
    """
    spans = _ledger_spans(text)
    cursor = 0
    for start, end in spans:
        if start > cursor:
            yield from _stage_objects(text[cursor:start])
        cursor = max(cursor, end)
    if cursor < len(text):
        yield from _stage_objects(text[cursor:])


def _stage_objects(segment: str) -> Iterator[dict[str, Any]]:
    for payload in _objects_in_segment(segment, DECODER):
        if not _is_bypass_object(payload):
            yield payload


def _ledger_spans(text: str) -> list[tuple[int, int]]:
    """返回要整体排除的 Ledger 字符区间。"""
    spans: list[tuple[int, int]] = []
    cursor = 0
    while True:
        opening = LEDGER_OPEN_RE.search(text, cursor)
        if opening is None:
            return spans
        body_start = opening.end()
        brace = text.find("{", body_start)
        end = None
        if brace >= 0:
            try:
                payload, consumed = DECODER.raw_decode(text[brace:])
            except json.JSONDecodeError:
                payload = None
            else:
                if isinstance(payload, dict) and _looks_like_ledger_payload(payload):
                    end = brace + consumed
                    # 完整载荷后紧跟的裸围栏也属于 ledger 块；fenced json 的
                    # 开标记不是闭合，不能在这里吞掉。
                    tail = text[end:]
                    stripped = tail.lstrip()
                    if stripped.startswith(FENCE) and _is_bare_fence(stripped):
                        end += len(tail) - len(stripped) + len(FENCE)
        if end is None:
            close = _find_bare_fence(text, body_start)
            end = close if close >= 0 else len(text)
        spans.append((opening.start(), end))
        cursor = end


def _looks_like_ledger_payload(payload: dict[str, Any]) -> bool:
    return "update_id" in payload and "ops" in payload and "accepted" not in payload and "data" not in payload


def _is_bare_fence(text: str, index: int = 0) -> bool:
    if not text.startswith(FENCE, index):
        return False
    after = index + len(FENCE)
    return after == len(text) or text[after] in " \t\r\n"


def _find_bare_fence(text: str, start: int) -> int:
    """返回裸闭合围栏之后的偏移；找不到返回 -1。"""
    cursor = start
    while True:
        index = text.find(FENCE, cursor)
        if index < 0:
            return -1
        if _is_bare_fence(text, index):
            return index + len(FENCE)
        cursor = index + len(FENCE)


def _is_bypass_object(payload: dict[str, Any]) -> bool:
    keys = set(payload)
    if keys == {"fact_commit"}:
        return True
    if (
        {"evidence_assessment", "disposition", "intent_id"} <= keys
        and "accepted" not in keys
        and "data" not in keys
    ):
        return True
    if "update_id" in keys and "ops" in keys and "accepted" not in keys and "data" not in keys:
        return True
    op = payload.get("op")
    return isinstance(op, str) and op in LEDGER_OPS


def _objects_in_segment(segment: str, decoder: json.JSONDecoder) -> Iterator[dict[str, Any]]:
    try:
        parsed = json.loads(segment)
    except json.JSONDecodeError:
        parsed = None
    else:
        if isinstance(parsed, dict):
            yield parsed
            return

    index = 0
    length = len(segment)
    while index < length:
        if segment[index] != "{":
            index += 1
            continue
        try:
            value, end = decoder.raw_decode(segment[index:])
        except json.JSONDecodeError:
            index += 1
            continue
        if isinstance(value, dict):
            yield value
        index += end if end > 0 else 1
