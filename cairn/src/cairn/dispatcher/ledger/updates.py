"""结构化更新侧信道：从 assistant 文本提取 ledger 块并提交。

规定格式是唯一的合法更新通道：正文里以 ```ledger 标记的 fenced block，
块内是一个 JSON 对象 {"update_id": ..., "ops": [...]}。同一条 assistant
消息可以包含多个块，按出现顺序逐块提交；块内 JSON 非法产生一条
malformed_payload 回执，不影响其他块。
"""

from __future__ import annotations

import json
import re

BLOCK_TAG = "ledger"
# fenced block：```ledger ... ```（允许 info string 前后空白；大小写不敏感匹配 info）
BLOCK_RE = re.compile(
    r"```[ \t]*" + BLOCK_TAG + r"[ \t]*\r?\n(.*?)```",
    re.IGNORECASE | re.DOTALL,
)


def iter_ledger_payloads(text: str):
    """按出现顺序产出 (block_index, payload_or_None, raw_text)。"""
    for index, match in enumerate(BLOCK_RE.finditer(text)):
        raw = match.group(1).strip()
        try:
            payload = json.loads(raw)
        except ValueError:
            payload = None
        yield index, payload, raw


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
