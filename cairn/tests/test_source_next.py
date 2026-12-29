"""Intent.source_next 与维护影响判定。

P0-4 的结论：文本匹配只有 ~25% 的可唯一判定率，所以一旦 Intent 带显式
source_next，维护影响就按引用判定，不再用描述做词面猜测。
"""
from __future__ import annotations

from cairn.dispatcher.tasks.intent_review import intents_affected_by_maintenance
from cairn.server.models import Intent


def _intent(intent_id: str, description: str, source_next: str | None = None) -> Intent:
    return Intent(
        id=intent_id,
        from_=["f001"],
        description=description,
        creator="reasoner",
        created_at="2026-01-01T00:00:02Z",
        source_next=source_next,
    )


def _doc(next_text: str, status: str = "OPEN") -> dict:
    return {
        "revision": 2,
        "hypotheses": {
            "s:h1": {
                "hypothesis_id": "s:h1",
                "status": status,
                "next_discriminating_experiment": next_text,
                "replace_revision": 1,
                "scope_key": "option-4",
            },
            "s:h2": {
                "hypothesis_id": "s:h2",
                "status": "OPEN",
                "next_discriminating_experiment": "unrelated experiment about tls",
                "replace_revision": 0,
                "scope_key": None,
            },
        },
    }


def _change(hypothesis_id: str) -> dict:
    return {
        "op": "set_next_experiment",
        "hypothesis_id": hypothesis_id,
        "accepted": True,
        "revision": 2,
    }


def test_explicit_source_next_makes_a_text_dissimilar_intent_affected() -> None:
    """描述里一个词都不重合，但引用了 h1 的 Next，它就该被判为受影响。"""
    before = _doc("probe the i386 validator")
    after = _doc("probe the i386 validator with a patched argv")
    intent = _intent("i010", "completely different wording here", source_next="s:h1/next@1")

    affected = intents_affected_by_maintenance([intent], [_change("s:h1")], before, after)

    assert affected == ["i010"]


def test_explicit_source_next_to_another_hypothesis_is_not_affected() -> None:
    before = _doc("probe the i386 validator")
    after = _doc("probe the i386 validator with a patched argv")
    intent = _intent("i011", "probe the i386 validator", source_next="s:h2/next@1")

    affected = intents_affected_by_maintenance([intent], [_change("s:h1")], before, after)

    assert affected == []


def test_intents_without_source_next_keep_the_legacy_text_fallback() -> None:
    before = {
        "revision": 2,
        "hypotheses": {
            "s:h1": {
                "hypothesis_id": "s:h1",
                "status": "OPEN",
                "next_discriminating_experiment": "parse the raw init array in bytes",
                "replace_revision": 1,
                "scope_key": None,
            },
        },
    }
    after = {
        "revision": 2,
        "hypotheses": {
            "s:h1": {
                "hypothesis_id": "s:h1",
                "status": "OPEN",
                "next_discriminating_experiment": "parse the raw init array with a different offset",
                "replace_revision": 2,
                "scope_key": None,
            },
        },
    }
    # 描述点名假设 id，并复述旧 Next 的主题词；这是 source_next 引入前的两条回退。
    intent = _intent("i012", "s:h1: parse the raw init array in bytes then follow it")

    affected = intents_affected_by_maintenance([intent], [_change("s:h1")], before, after)

    assert affected == ["i012"]
