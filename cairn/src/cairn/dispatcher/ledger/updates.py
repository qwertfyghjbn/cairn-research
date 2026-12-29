"""结构化更新侧信道：从 assistant 文本提取 ledger 块并提交。

围栏和 ledger_update 工具调用是同一条写入通道：正文里以 ```ledger 标记的
fenced block，或名为 ledger_update 的工具参数，都是一个 JSON 对象
{"update_id": ..., "ops": [...]}。同一条 assistant 消息可以包含多个块，按出现
顺序逐块提交；块内 JSON 非法产生一条 malformed_payload 回执，不影响其他块。

只有 ```ledger 开头、没有闭合 ``` 的尾部同样算一个块：payload 固定为 None，
走 malformed_payload 回执（pps s43 的 u-0008 曾因旧正则要求闭合而被静默
丢弃——watch 的 blocks_submitted 与台账回执里都看不到它）。

去重键在 watch 提交前收成 session:slug。本模块的 submit_text 不添加前缀，
直接 store.submit 的调用方拿到的就是自己传入的 update_id。
"""

from __future__ import annotations

import json
import re

from cairn.dispatcher.ledger.document import IDENTIFIER_RE

BLOCK_TAG = "ledger"
# 开标记：```ledger（允许 info string 前后空白；大小写不敏感匹配 info）。
BLOCK_OPEN_RE = re.compile(r"```[ \t]*" + BLOCK_TAG + r"[ \t]*\r?\n", re.IGNORECASE)
FENCE_CLOSE = "```"


def _repair_json_newlines(raw: str) -> str:
    """把字符串内部的裸换行收成 \\n。JSON 字符串不能包含未转义换行。"""
    out: list[str] = []
    in_string = False
    escaped = False
    for char in raw:
        if in_string:
            if escaped:
                out.append(char)
                escaped = False
                continue
            if char == "\\":
                out.append(char)
                escaped = True
                continue
            if char == '"':
                in_string = False
                out.append(char)
                continue
            if char == "\n":
                out.append("\\n")
                continue
            if char == "\r":
                continue
            out.append(char)
            continue
        if char == '"':
            in_string = True
        out.append(char)
    return "".join(out)


def _load_fence_json(raw: str) -> dict | None:
    try:
        payload = json.loads(raw)
    except ValueError:
        try:
            payload = json.loads(_repair_json_newlines(raw))
        except ValueError:
            return None
    return payload if isinstance(payload, dict) else None


def iter_ledger_payloads(text: str):
    """按出现顺序产出 (block_index, payload_or_None, raw_text)。

    闭合块取开标记到最近一个 ``` 之间的内容（与旧单正则等价）；未闭合的
    开标记按 markdown 语义吞掉其后全部文本，且不尝试应用——完整的 JSON
    也要模型重新用合法围栏提交。
    """
    cursor = 0
    index = 0
    while True:
        opening = BLOCK_OPEN_RE.search(text, cursor)
        if opening is None:
            return
        close = text.find(FENCE_CLOSE, opening.end())
        if close < 0:
            raw = text[opening.end():].strip()
            yield index, None, raw
            return
        raw = text[opening.end():close].strip()
        payload = _load_fence_json(raw)
        yield index, payload, raw
        index += 1
        cursor = close + len(FENCE_CLOSE)


def iter_ledger_update_calls(message: dict):
    """assistant 消息里的 ledger_update 工具调用，载荷与围栏 JSON 相同。"""
    content = message.get("content")
    if not isinstance(content, list):
        return
    for item in content:
        if not isinstance(item, dict) or item.get("type") != "toolCall":
            continue
        if item.get("name") != "ledger_update":
            continue
        arguments = item.get("arguments")
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments)
            except ValueError:
                yield {"update_id": "", "ops": [], "malformed_block": arguments[:500]}
                continue
        if isinstance(arguments, dict):
            yield arguments
        else:
            yield {"update_id": "", "ops": [], "malformed_block": str(arguments)[:500]}


def scope_update_payload(payload: object, session_id: str | None) -> object:
    """把模型写的 slug 收成 session:slug。没有 session、或 id 不是 slug 时原样返回。

    带冒号的 id 改成 malformed，避免模型把回执里的 session:slug 再交回来，
    从而写进另一个 session 的去重键。
    """
    if not session_id or not isinstance(payload, dict) or "malformed_block" in payload:
        return payload
    if not IDENTIFIER_RE.match(session_id):
        return payload
    raw = payload.get("update_id")
    if not isinstance(raw, str) or not IDENTIFIER_RE.match(raw):
        if isinstance(raw, str) and ":" in raw:
            return {"update_id": "", "ops": [], "malformed_block": raw[:500]}
        return payload
    scoped = dict(payload)
    scoped["update_id"] = f"{session_id}:{raw}"
    return scoped


def submit_text(store, text: str) -> list[dict]:
    """解析整条 assistant 消息并提交全部 ledger 块；返回回执列表。"""
    receipts: list[dict] = []
    for _index, payload, raw in iter_ledger_payloads(text):
        item = _malformed(raw) if payload is None else payload
        _document, block_receipts = store.submit(item)
        receipts.extend(block_receipts)
    return receipts


def _malformed(raw: str) -> dict:
    return {"update_id": "", "ops": [], "malformed_block": raw[:500]}
