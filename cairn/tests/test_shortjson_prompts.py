"""短合同 A/B 的模板边界与注入边界。

A 臂 = round5-ledger；B 臂 = round5-shortjson。两组必须逐字节共享
bootstrap/explore/reason/bootstrap_conclude，只允许 Conclude 不同；并且 B 臂的
Conclude 注入不能再叠 Turn 策略（classify / recheck / free），否则维护操作会被
重新压进同一条消息，A/B 就不再只差 Conclude 合同。
"""
from __future__ import annotations

from cairn.dispatcher.config import validate_prompt_resources
from cairn.dispatcher.prompting import PROMPT_GROUP_FALLBACK, load_prompt

SHARED = ("bootstrap.md", "bootstrap_conclude.md", "explore.md", "reason.md")
# add_dependency 已从写入协议删除，Conclude 不得把它写回来。
MAINTENANCE_OPS = ("set_next_experiment", "update_hypothesis", "classify_target", "add_dependency")


def test_shortjson_group_is_valid_and_shares_every_non_conclude_prompt() -> None:
    validate_prompt_resources("round5-ledger")
    validate_prompt_resources("round5-shortjson")

    for name in SHARED:
        assert load_prompt("round5-shortjson", name) == load_prompt("round5-ledger", name), name


def test_shortjson_conclude_is_a_single_contract() -> None:
    short = load_prompt("round5-shortjson", "explore_conclude.md")
    full = load_prompt("round5-ledger", "explore_conclude.md")

    assert short != full
    # 2026-11-01 真实运行证明：只允许 register_attempt 会让台账永远建不起来，
    # 所有 attempt 以 unknown_hypothesis 被拒。因此必须同时允许 add_hypothesis。
    assert "register_attempt" in short
    assert '"op": "add_hypothesis"' in short
    for forbidden in MAINTENANCE_OPS:
        assert forbidden not in short, forbidden
    assert '"accepted"' in short
    assert '{"accepted": true, "data": {"description": "..."}}' in short


def test_shortjson_conclude_puts_json_before_the_fence() -> None:
    short = load_prompt("round5-shortjson", "explore_conclude.md")
    # JSON 段落必须在围栏段落之前；围栏示例出现在 JSON 示例之后。
    assert short.index("## JSON") < short.index("## The one thing this phase writes to the ledger")
    assert short.index('{"accepted": true, "data": {"description": "..."}}') < short.index('"update_id": "<new-slug>"')


def test_shortjson_conclude_documents_the_hard_limits() -> None:
    from cairn.dispatcher.ledger.document import ATTEMPT_LIMIT_PER_PAYLOAD, FIELD_LIMITS

    short = load_prompt("round5-shortjson", "explore_conclude.md")
    assert str(ATTEMPT_LIMIT_PER_PAYLOAD) in short
    for field in ("method", "result", "evidence", "statement"):
        assert str(FIELD_LIMITS[field]) in short, field


def test_shortjson_is_the_only_group_that_falls_back() -> None:
    assert PROMPT_GROUP_FALLBACK == {"round5-shortjson": "round5-ledger"}


def test_ledger_accepts_both_prompt_groups() -> None:
    from cairn.dispatcher.ledger.runtime import PROMPT_GROUPS

    assert set(PROMPT_GROUPS) == {"round5-ledger", "round5-shortjson"}
