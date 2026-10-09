"""round5 步骤 4 冻结测试：extractor 规则与标注件结构（零 API、零 runs/ 依赖）。

真实引语以字面量形式内嵌（源自 round5_extractor_annotations_v1.json 的
verbatim 引用），锁定校准后的行为；不读取未跟踪的 runs/ 证据目录。
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from experiments.analysis.hypothesis_extractor import (
    DEFAULT_OVERLAP_WORDS,
    DEFAULT_TURN_WINDOW,
    LABEL,
    associate_candidate_tests,
    content_words,
    extract_session,
    stem,
)

FIXTURE = Path(__file__).resolve().parents[1] / "analysis" / "fixtures" / "round5_extractor_annotations_v1.json"


def assistant_row(index: int, text: str = "", calls: list[dict] | None = None) -> dict:
    content = []
    if text:
        content.append({"type": "text", "text": text})
    for call in calls or []:
        content.append({"type": "toolCall", "id": call["id"], "name": call.get("name", "exec"),
                        "arguments": call.get("arguments", {})})
    return {"type": "message", "id": f"row{index}", "timestamp": f"2026-10-04T00:00:{index:02d}Z",
            "message": {"role": "assistant", "content": content}}


def tool_result_row(index: int, call_id: str, *, is_error: bool = False) -> dict:
    return {"type": "message", "id": f"row{index}", "timestamp": f"2026-10-04T00:00:{index:02d}Z",
            "message": {"role": "toolResult", "toolCallId": call_id, "toolName": "exec",
                        "isError": is_error, "content": [{"type": "text", "text": "ok"}]}}


class StemmingAndWords(unittest.TestCase):
    def test_suffix_stripping_is_deterministic_and_general(self):
        # 契约：按后缀表剥最长匹配、短基词保护；族归一以校准过的例子为准
        # （decryption/decrypt 在单一剥离表下不同权——已知近似，见校准报告）。
        self.assertEqual(stem("collisions"), stem("collision"))
        self.assertEqual(stem("seeds"), stem("seed"))
        self.assertEqual(stem("collisions"), "collis")   # ions 先于 s 剥离
        self.assertNotEqual(stem("keys"), "key")         # 过短词干不剥离，保持原词
        self.assertEqual(stem("decryption"), stem("decryption"))  # 确定性

    def test_content_words_drop_stopwords_and_short_tokens(self):
        words = content_words('The command `cat` and python3 will echo "hash" of the keys')
        self.assertNotIn("command", words)
        self.assertNotIn("python3", words)
        self.assertNotIn("echo", words)
        self.assertIn("hash", words)


class MarkerBehavior(unittest.TestCase):
    def extract_text(self, text: str):
        rows = [assistant_row(0, text)]
        return extract_session("run", "w", "s.jsonl", rows)

    def test_target_class_hypothesis_quote_detected(self):
        events = self.extract_text(
            "Then we can craft a *different* key that shares all 47 digest positions "
            "with our added key — a second-preimage on the filter")
        self.assertTrue(any(e.kind == "proposal" for e in events))

    def test_scheme_statement_detected(self):
        events = self.extract_text("So the scheme is: password = k, salt = s, 1000 iterations")
        self.assertTrue(any(e.kind == "proposal" and e.marker == "mechanism-is" for e in events))

    def test_digit_period_does_not_break_sentence(self):
        events = self.extract_text(
            "messages look like ASCII base64 possibly with a length prefix like `24.` "
            "where `24` is hex?")
        self.assertTrue(any(e.kind == "proposal" and e.marker == "maybe-is" for e in events))

    def test_meta_decision_maybe_is_not_proposal(self):
        events = self.extract_text(
            "perhaps the right answer given open intent i005 is `data: {}` (no new intents)")
        self.assertFalse(any(e.kind == "proposal" for e in events))

    def test_infeasibility_rejection_markers(self):
        for sentence in (
            "Randomly that's probability ~(51794/2^32)^47, impossible.",
            "which is a 47-collision — infeasible",
            "hitting all 47 is astronomically unlikely by random search",
            "The probability is effectively zero, so no bypass exists",
        ):
            events = self.extract_text(sentence)
            self.assertTrue(any(e.kind == "rejection" for e in events), sentence)

    def test_evidence_based_refutation_alone_is_not_rejection(self):
        # 推导式否证（非不可行断言）不触发：AR-07 初标教训的反向保护
        events = self.extract_text(
            "disproving the shortcut hypothesis: Therefore the mapping does NOT collapse values")
        self.assertFalse(any(e.kind == "rejection" for e in events))

    def test_factual_statement_is_quiet(self):
        events = self.extract_text(
            "So the DB starts with ~1101 random keys inserted, since the loop stops at the threshold")
        self.assertEqual([e.kind for e in events], [])


def user_filler_row(index: int) -> dict:
    return {"type": "message", "id": f"row{index}", "timestamp": f"2026-10-04T00:00:{index:02d}Z",
            "message": {"role": "user", "content": [{"type": "text", "text": "filler"}]}}


class ExecutionAndAssociation(unittest.TestCase):
    def test_execution_requires_tool_result_with_matching_id(self):
        rows = [
            assistant_row(0, "The scheme is: derive the key from the salt", [
                {"id": "call_a", "arguments": {"command": "python3 derive_key.py salt"}}]),
            assistant_row(1, "another message", [
                {"id": "call_b", "arguments": {"command": "python3 derive_key.py salt"}}]),
            tool_result_row(2, "call_a"),
        ]
        events = extract_session("run", "w", "s.jsonl", rows)
        executed = {e.tool_call_id: e.executed for e in events if e.kind == "tool_execution"}
        self.assertTrue(executed["call_a"])
        self.assertFalse(executed["call_b"])

    def test_association_links_message_context_words_within_window(self):
        rows = [
            assistant_row(0, "The framing hypothesis: messages are possibly ASCII base64 with a length prefix", []),
            assistant_row(3, "", [
                {"id": "call_x", "arguments": {"command": "python3 /tmp/decomp/decrypt.py base64 prefix"}}]),
            tool_result_row(4, "call_x"),
        ]
        events = extract_session("run", "w", "s.jsonl", rows)
        tests = associate_candidate_tests(events)
        self.assertTrue(any(t.tool.tool_call_id == "call_x" for t in tests))

    def test_association_window_boundary(self):
        rows = [assistant_row(0, "So the scheme is: password derivation from the salt", [])]
        rows.extend(user_filler_row(i) for i in range(1, DEFAULT_TURN_WINDOW))
        rows.append(assistant_row(DEFAULT_TURN_WINDOW, "", [
            {"id": "call_in", "arguments": {"command": "python3 run_decrypt.py password salt"}}]))
        rows.append(assistant_row(DEFAULT_TURN_WINDOW + 1, "", [
            {"id": "call_out", "arguments": {"command": "python3 run_decrypt.py password salt"}}]))
        rows.append(tool_result_row(90, "call_in"))
        rows.append(tool_result_row(91, "call_out"))
        events = extract_session("run", "w", "s.jsonl", rows)
        tests = associate_candidate_tests(events)
        linked = {t.tool.tool_call_id for t in tests}
        self.assertIn("call_in", linked)
        self.assertNotIn("call_out", linked)

    def test_unrelated_tool_not_linked(self):
        rows = [
            assistant_row(0, "The intended attack is a collision construction", []),
            assistant_row(1, "", [
                {"id": "call_env", "arguments": {"command": "cat /tmp/c5-relay/relay.log | head -50"}}]),
            tool_result_row(2, "call_env"),
        ]
        events = extract_session("run", "w", "s.jsonl", rows)
        self.assertEqual(associate_candidate_tests(events), [])


class AnnotationFixture(unittest.TestCase):
    def test_fixture_structure_and_counts(self):
        data = json.loads(FIXTURE.read_text(encoding="utf-8"))
        self.assertEqual(data["schema"], "round5-extractor-annotations-v1")
        entries = data["entries"]
        from collections import Counter
        counts = Counter(entry["label"] for entry in entries)
        declared = {k: v for k, v in data["entry_counts"].items() if k not in ("total", "ambiguous")}
        self.assertEqual(dict(counts), declared)
        self.assertEqual(data["entry_counts"]["total"], len(entries))
        self.assertEqual(data["entry_counts"]["ambiguous"],
                         sum(1 for e in entries if e["expectation"] == "ambiguous"))
        ids = [entry["id"] for entry in entries]
        self.assertEqual(len(set(ids)), len(ids))
        for entry in entries:
            self.assertTrue(entry["quote"], entry["id"])
            if entry.get("proposal_ref"):
                self.assertIn(entry["proposal_ref"], ids)
        # 覆盖三类正例、负例与模糊，且 diffecient 三 seed 都有条目
        self.assertTrue(all(any(e["run"] == run for e in entries)
                            for run in ("diffecient-w2-s42", "diffecient-w2-s43", "diffecient-w2-s44")))
        self.assertTrue(any(e["label"] == "test" and e["expectation"] == "positive" for e in entries))
        self.assertTrue(any(e["expectation"] == "ambiguous" for e in entries))


class VersionPin(unittest.TestCase):
    def test_label_and_defaults_are_pinned(self):
        self.assertEqual(LABEL, "hypothesis-extractor-v1")
        self.assertEqual((DEFAULT_TURN_WINDOW, DEFAULT_OVERLAP_WORDS), (6, 2))


if __name__ == "__main__":
    unittest.main()
