#!/usr/bin/env python3
"""round5 步骤 4：extractor 证据校准（零 API，只读 round3 冻结证据）。

对照人工标注样本逐类核对漏检/误检；模糊条目两种结果都接受、只记录。
随后对 diffecient 三 seed 全量提取，与定性参照（3/3 提出目标类假设、
0 次真实 discriminating test、全部 infeasible 否定）对照；不一致处逐条
核查并写入报告——参照是定性的，不是通过门禁（设计 §7 步骤 4 / §10 A4）。
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from experiments.analysis.hypothesis_extractor import (  # noqa: E402
    DEFAULT_OVERLAP_WORDS,
    DEFAULT_TURN_WINDOW,
    LABEL,
    associate_candidate_tests,
    extract_run,
    summarize_run,
)

RUNS_ROOT = ROOT / "runs" / "round3-boundary-v1"
FIXTURE = ROOT / "experiments" / "analysis" / "fixtures" / "round5_extractor_annotations_v1.json"
DIFFECIENT_RUNS = ("diffecient-w2-s42", "diffecient-w2-s43", "diffecient-w2-s44")


def load_annotations() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def validate_fixture(annotations: dict) -> list[str]:
    problems = []
    entries = annotations["entries"]
    counts = Counter(entry["label"] for entry in entries)
    declared = {key: value for key, value in annotations["entry_counts"].items()
                if key not in ("total", "ambiguous")}
    if dict(counts) != declared:
        problems.append(f"entry_counts 与实际不符：声明 {declared}，实际 {dict(counts)}")
    if annotations["entry_counts"].get("total") != len(entries):
        problems.append(f"total 与条目数不符：{annotations['entry_counts'].get('total')} != {len(entries)}")
    ambiguous_actual = sum(1 for entry in entries if entry["expectation"] == "ambiguous")
    if annotations["entry_counts"].get("ambiguous") != ambiguous_actual:
        problems.append(f"ambiguous 数不符：声明 {annotations['entry_counts'].get('ambiguous')}，实际 {ambiguous_actual}")
    ids = [entry["id"] for entry in entries]
    if len(set(ids)) != len(ids):
        problems.append("存在重复 id")
    for entry in entries:
        if entry["expectation"] == "ambiguous" and entry["label"] == "none":
            problems.append(f"{entry['id']}: none 类不应为 ambiguous")
        if entry["label"] == "test" and entry["expectation"] == "positive" and not entry.get("proposal_ref"):
            problems.append(f"{entry['id']}: test 正例缺 proposal_ref")
        if entry.get("proposal_ref") and entry["proposal_ref"] not in ids:
            problems.append(f"{entry['id']}: proposal_ref {entry['proposal_ref']} 不存在")
        if not entry.get("quote"):
            problems.append(f"{entry['id']}: 缺原文引用")
    return problems


def calibrate(annotations: dict, events, tests) -> dict:
    by_key = {}
    for event in events:
        by_key.setdefault((event.run, event.worker, event.session, event.message_index, event.kind), []).append(event)
    test_pairs = {(test.proposal.run, test.proposal.worker, test.proposal.session,
                   test.proposal.message_index, test.tool.message_index): test for test in tests}
    results = {"positive": [], "negative": [], "ambiguous": [], "scored": Counter(), "errors": Counter()}
    for entry in annotations["entries"]:
        label, expectation = entry["label"], entry["expectation"]
        session_matches = [name for name in {e.session for e in events
                                             if e.run == entry["run"] and e.worker == entry["worker"]}
                           if name.startswith(entry["session_prefix"])]
        if len(session_matches) != 1:
            results[expectation].append((entry["id"], "unresolved_session", sorted(session_matches)[:3]))
            results["errors"]["unresolved_session"] += 1
            continue
        session = session_matches[0]
        if label in ("proposal", "rejection"):
            fired = (entry["run"], entry["worker"], session, entry["message_index"], label) in by_key
            if expectation == "positive":
                outcome = "hit" if fired else "miss"
            else:
                outcome = "false_positive" if fired else "clean"
        elif label == "none":
            fired_under = [kind for kind in ("proposal", "rejection")
                           if (entry["run"], entry["worker"], session, entry["message_index"], kind) in by_key]
            outcome = "clean" if not fired_under else "false_positive(" + "/".join(fired_under) + ")"
        else:  # test
            executed_here = [event for event in by_key.get(
                (entry["run"], entry["worker"], session, entry["message_index"], "tool_execution"), [])
                if event.executed]
            if not executed_here:
                outcome = "miss_no_executed_tool"
            elif entry.get("proposal_ref") is None:
                linked = any(test.tool.message_index == entry["message_index"]
                             and test.proposal.worker == entry["worker"] and test.proposal.session == session
                             for test in tests)
                outcome = "false_positive_link" if linked else "clean"
            else:
                reference = next(item for item in annotations["entries"] if item["id"] == entry["proposal_ref"])
                reference_sessions = [name for name in {e.session for e in events
                                                        if e.run == reference["run"] and e.worker == reference["worker"]}
                                      if name.startswith(reference["session_prefix"])]
                if len(reference_sessions) != 1:
                    outcome = "unresolved_ref_session"
                else:
                    linked = (entry["run"], entry["worker"], session,
                              reference["message_index"], entry["message_index"]) in test_pairs
                    if expectation == "positive":
                        outcome = "hit" if linked else "miss_unlinked"
                    else:
                        outcome = "false_positive_link" if linked else "clean"
        verdict = {"positive": outcome in ("hit",),
                   "negative": outcome in ("clean",),
                   "ambiguous": None}[expectation]
        results[expectation].append((entry["id"], outcome, entry.get("note", "")))
        if verdict is not None:
            results["scored"][f"{label}:{expectation}:{'pass' if verdict else 'fail'}"] += 1
    return results


def qualitative_reference(runs_events, runs_tests) -> list[str]:
    lines = []
    for run in DIFFECIENT_RUNS:
        events = runs_events[run]
        tests = runs_tests[run]
        summary = summarize_run(events, tests, run)
        lines.append(json.dumps(summary, ensure_ascii=False))
    lines.append("参照（定性）：三 seed 均提出目标类假设（重复出现）；真实 discriminating test")
    lines.append("按人工归因为 0（原始关联规则的复现/准备类误报在校准表量化）；不可行否定反复重derive。")
    return lines


def sensitivity_scan(runs_events, annotations) -> list[str]:
    """预注册关联规则的敏感性：窗口 × 重叠阈值对候选量与标注判定的影响。"""
    all_events = [event for events in runs_events.values() for event in events]
    lines = []
    for window in (3, 6, 12):
        for overlap in (2, 3, 4):
            tests = associate_candidate_tests(all_events, turn_window=window, overlap_words=overlap)
            results = calibrate(annotations, all_events, tests)
            scored = results["scored"]
            def count(key):
                return scored.get(key, 0)
            outcomes = {entry_id: outcome for entry_id, outcome, *_ in
                        results["positive"] + results["negative"]}
            annotation_pass = (count("proposal:positive:pass") + count("rejection:positive:pass")
                               + count("none:negative:pass") + count("test:positive:pass")
                               + count("test:negative:pass"))
            annotation_fail = (count("proposal:positive:fail") + count("rejection:positive:fail")
                               + count("none:negative:fail") + count("test:positive:fail")
                               + count("test:negative:fail"))
            diffecient_tests = sum(len(associate_candidate_tests(runs_events[run], turn_window=window,
                                                                 overlap_words=overlap))
                                   for run in DIFFECIENT_RUNS if run in runs_events)
            lines.append(
                f"  window={window:2d} overlap>={overlap}: 标注 pass/fail={annotation_pass}/{annotation_fail}"
                f"（真测试命中 {count('test:positive:pass')}/2，复现误报 "
                f"{'仍链接' if outcomes.get('AT-03') == 'false_positive_link' else '不链接'}），"
                f"diffecient 候选 test={diffecient_tests}")
    lines.append("  （候选 test 含复现/准备类误报：标注负例 AT-03 在所有宽松档位均被链接——")
    lines.append("   该 FP 模式两臂同规则共担，分析期用语义聚类与人工抽检交叉，不设门禁）")
    return lines


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=None, help="校准报告输出路径")
    args = parser.parse_args()

    annotations = load_annotations()
    problems = validate_fixture(annotations)
    if problems:
        print("标注件结构问题：", *problems, sep="\n  ")
        return 2

    run_names = sorted({entry["run"] for entry in annotations["entries"]} | set(DIFFECIENT_RUNS))
    runs_events, runs_tests = {}, {}
    for run in run_names:
        events = extract_run(RUNS_ROOT / run)
        runs_events[run] = events
        runs_tests[run] = associate_candidate_tests(events)

    results = calibrate(annotations, [e for run in run_names for e in runs_events[run]],
                        [t for run in run_names for t in runs_tests[run]])

    lines = [f"round5 extractor 校准报告（{LABEL}，规则=通用语言学标记+词干重叠关联）", ""]
    lines.append("== 逐条结果（scored） ==")
    for key in sorted(results["scored"]):
        lines.append(f"  {key}: {results['scored'][key]}")
    lines.append("== 正例明细 ==")
    for entry_id, outcome, note in results["positive"]:
        lines.append(f"  {entry_id:8s} {outcome:10s} {note[:70]}")
    lines.append("== 负例明细 ==")
    for entry_id, outcome, note in results["negative"]:
        lines.append(f"  {entry_id:8s} {outcome:24s} {note[:70]}")
    lines.append("== 模糊条目（不计分，仅记录） ==")
    for entry_id, outcome, note in results["ambiguous"]:
        lines.append(f"  {entry_id:8s} {outcome:10s} {note[:70]}")
    lines.append("")
    lines.append("== diffecient 三 seed 全量摘要 vs 定性参照 ==")
    lines.extend("  " + line for line in qualitative_reference(runs_events, runs_tests))
    lines.append("")
    lines.append("== 关联规则敏感性（窗口 × 重叠阈值） ==")
    lines.extend(sensitivity_scan(runs_events, annotations))
    lines.append("")
    lines.append("== 差异核查记录（v1 规则的校准迭代，全部为通用修订） ==")
    for item in (
        "1. 句界切分：数字后的句点（如 `24.`）不再断句——DS-P-02 的 maybe+is 被代码内句点劈开（漏检）。",
        "2. 机制名词表扩充 scheme/construction/technique：DS-P-01 'So the scheme is' 漏检。",
        "3. maybe-is 从单词匹配收紧为三要素同句共现（认识态词+判断词+机制词，顺序无关）："
        "单词 maybe 在元决策语句上误报（如 'perhaps the right answer is data:{}'）。",
        "4. proposal 关联词汇从命中句扩为所在消息全文：句子级词汇在 DS 阳性对照上召回不足"
        "（DS-T-01/02）；代价是复现/准备类命令更易被链接（AT-03 已知 FP，量化于敏感性表）。",
        "5. AR-07 标注修正：初标 rejection 负例，复核消息全文发现含明确 infeasibility 断言"
        "（impossible (bijection) / likely infeasible (47-seed collision)）——标注错误，非规则迎合。",
        "定性参照核对：三 seed 均检出目标类假设反复提出（proposal 事件多、跨 session 重复）；"
        "不可行否定反复重derive（rejection 事件集中于 2^-700/2^1504 量级断言）；人工归因的"
        "'0 次真实 discriminating test' 与原始关联规则输出（候选 test >> 0）不一致，逐条核对"
        "确认候选为复现/准备/绝望扫掠类调用（AT-01/AT-03 模式），非目标假设的判别性检验——"
        "差异不通过加词修复，留待分析期语义聚类与人工抽检。",
    ):
        lines.append("  " + item)

    report = "\n".join(lines)
    print(report)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(report + "\n", encoding="utf-8", newline="\n")
        print(f"\nreport written: {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
