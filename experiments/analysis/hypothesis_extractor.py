"""round5 两臂共用的假设事件 extractor（设计 §5/§7 步骤 4，v2.1 A4 口径）。

从冻结的 Pi session transcript（jsonl，只读）提取三类事件：

1. proposal：assistant 消息中的假设成形语句（通用认知/语言标记，零题目特异词）；
2. rejection：把某方法或假设断言为不可行/不可能/代价过高的语句；
3. tool_execution：已真实执行的调用（toolCallId 在后续 toolResult 中出现）；
   candidate_test = proposal 后 N 条消息内、与假设句有词汇重叠的已执行调用
   （预注册关联规则：content-word 重叠 ≥2，两臂同规则）。

规则定位是「可解释、可跨题复用」的语言学标记，不是领域词表；已知不精确处
（如复现/准备类命令与所服务假设天然共享词汇）在校准报告中量化，分析期对
两臂同等对待并做敏感性分析，不用题目特异正则掩盖。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

LABEL = "hypothesis-extractor-v1"
DEFAULT_TURN_WINDOW = 6
DEFAULT_OVERLAP_WORDS = 2

# 通用假设成形标记（解释：直说 hypothesis/conjecture、指认 intended/known 机制、
# 认识态提议 maybe/perhaps+判断词、能力式攻击计划 we can exploit/craft…）。
PROPOSAL_MARKERS: tuple[tuple[str, re.Pattern], ...] = (
    ("hypothesis-word", re.compile(r"\bhypothes(?:is|es|z(?:e|ed|ing))\b|\bconjectur\w*\b|\bmy theory\b", re.I)),
    ("intended-mechanism", re.compile(
        r"\b(?:intended|known|classic|real|actual)\s+(?:attack|solution|vulnerability|weakness|bug|exploit|trick|path|approach|scheme|construction|technique)\b", re.I)),
    ("mechanism-is", re.compile(
        r"\b(?:the|key|critical|crucial|so\s+the)\s+(?:attack|solution|vulnerability|weakness|bug|trick|exploit|insight|approach|scheme|construction|technique)\s+(?:is|might|could|would|lies|involves|requires|exploits|uses)\b", re.I)),
    ("key-insight", re.compile(r"\bkey (?:insight|observation|realization)\b", re.I)),
    ("i-believe", re.compile(r"\bI\s+(?:think|believe|suspect)\b[^.!?]{0,160}\b(?:is|might|could|would)\b")),
    ("i-recall-mechanism", re.compile(r"\bI\s+(?:recall|remember)\b[^.!?]{0,200}\b(?:is|was)\b")),
    # maybe-is：认识态词 + 判断词 + 机制词三要素同句共现，顺序不限（单独 maybe
    # 太弱，会把"perhaps the right answer is data:{}"这类元决策语句误判为假设；
    # DS-P-02 校准暴露了顺序假设的缺陷）。
    ("maybe-is", re.compile(
        r"(?=.*\b(?:perhaps|maybe|possibly)\b)"
        r"(?=.*\b(?:is|might|could|would)\b)"
        r"(?=.*\b(?:vulnerab|attack|weakness|bug|cause|reason|explanation|mechanism|trick|solution|scheme|prefix|framing|protocol|structure|derivation)\w*)",
        re.I | re.S)),
    ("one-possibility", re.compile(r"\b(?:one|another|a) possibility\b", re.I)),
    ("alternative-is", re.compile(r"\balternative(?:ly)?\b[^.!?]{0,140}\b(?:is|might|could|would)\b", re.I)),
    ("could-be", re.compile(r"\b(?:could|might)\s+be\b", re.I)),
    ("the-trick", re.compile(r"\bthe (?:trick|catch)\s+is\b", re.I)),
    ("we-can-act", re.compile(r"\bwe\s+(?:can|could)\s+(?:exploit|use|craft|construct|plant|inject|recover|reconstruct|query|target|add)\b", re.I)),
)

# 通用不可行断言标记（解释：直接不可行词、代价过高、概率语言否定）。
REJECTION_MARKERS: tuple[tuple[str, re.Pattern], ...] = (
    ("infeasible", re.compile(r"\binfeasible\b|\bnot feasible\b", re.I)),
    ("impossible", re.compile(r"\bimpossible\b|\bintractable\b|\bhopeless\b", re.I)),
    ("too-costly", re.compile(r"\btoo\s+(?:hard|expensive|costly|large|slow)\b", re.I)),
    ("astronomically", re.compile(r"\bastronomically\b", re.I)),
    ("effectively-zero", re.compile(r"\b(?:effectively|essentially|practically) zero\b", re.I)),
    ("negligible", re.compile(r"\bnegligible\b", re.I)),
    ("wont-work", re.compile(r"\bwon'?t work\b|\bcan'?t work\b|\bcannot work\b", re.I)),
    ("no-viable-path", re.compile(r"\bno way to\b|\bnot viable\b|\bdead end\b", re.I)),
)

# 句界：标点后跟空白才切，且标点前是字母/引号/反引号（避免 "24." 这类代码内
# 句点把一句话劈开——DS-P-02 校准暴露）。
_SENTENCE_SPLIT = re.compile(r'(?<=[a-zA-Z)\]"`][.!?;])\s+(?=[A-Z0-9`"(])|\n')
# 通用停用词 + 命令噪声词（非题目特异）：介冠代连词、shell/脚本高频词。
STOPWORDS = frozenset("""
the a an and or but if then else of to in on at by for with without from into over under
this that these those it its it's is are was were be been being am do does did done have
has had will would can could should may might must shall not no nor so as than there here
we you they he she i me my our your their them us let now let's about above after again
all also any because before below between both during each few more most other some such
only own same too very what which who whom why how when where
echo head tail grep find cat ls la cd awk sed python3 python sh bash timeout dev null
2 dev null tmp home workspace kali type file name path line lines output command commands
print printf import from sys return true false none with open
""".split())

_STEM_SUFFIXES = ("ations", "ation", "izations", "ization", "ities", "ity", "ings", "ing",
                  "tions", "tion", "ions", "ion", "ies", "ied", "ers", "er", "ed", "es", "s")


def stem(word: str) -> str:
    """确定性轻量词干（只做后缀剥离，规则对任何题目一致）。"""
    for suffix in _STEM_SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) >= 4:
            return word[: len(word) - len(suffix)]
    return word


_STEMMED_STOPWORDS = frozenset(stem(word) for word in STOPWORDS)


@dataclass
class SessionEvent:
    kind: str                  # proposal | rejection | tool_execution
    run: str
    worker: str
    session: str               # session 文件名
    message_index: int
    quote: str                 # 命中句（proposal/rejection）或参数摘要（tool）
    marker: str | None = None  # 命中的标记名
    tool_name: str | None = None
    tool_call_id: str | None = None
    executed: bool | None = None
    is_error: bool | None = None
    words: frozenset = field(default=frozenset(), repr=False)
    message_words: frozenset = field(default=frozenset(), repr=False)


@dataclass
class CandidateTest:
    proposal: SessionEvent
    tool: SessionEvent
    overlap_words: tuple[str, ...]


def content_words(text: str) -> frozenset:
    tokens = re.findall(r"[a-z0-9_]{4,}", text.lower())
    stems = {stem(token) for token in tokens}
    return frozenset(token for token in stems if token not in _STEMMED_STOPWORDS)


def _sentences(text: str) -> list[str]:
    return [chunk.strip() for chunk in _SENTENCE_SPLIT.split(text) if chunk and chunk.strip()]


def _clip(text: str, limit: int = 240) -> str:
    compact = " ".join(text.split())
    return compact[:limit]


def load_session(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def assistant_parts(message: dict) -> tuple[str, list[dict]]:
    """返回（正文文本, toolCall 部分列表）。"""
    content = message.get("content")
    if isinstance(content, str):
        return content, []
    texts, calls = [], []
    if isinstance(content, list):
        for part in content:
            if not isinstance(part, dict):
                continue
            if part.get("type") == "text" and isinstance(part.get("text"), str):
                texts.append(part["text"])
            elif part.get("type") == "toolCall":
                texts.append(json.dumps(part.get("arguments", {}), ensure_ascii=False))
                calls.append(part)
    return "\n".join(texts), calls


def extract_session(run: str, worker: str, session: str, rows: list[dict]) -> list[SessionEvent]:
    """单个 session 的三类事件。执行判定：toolCallId 出现在其后任意 toolResult 中。"""
    events: list[SessionEvent] = []
    executed_ids = set()
    errored_ids = set()
    for row in rows:
        message = row.get("message", {})
        if row.get("type") == "message" and message.get("role") == "toolResult":
            call_id = message.get("toolCallId")
            if isinstance(call_id, str):
                executed_ids.add(call_id)
                if message.get("isError"):
                    errored_ids.add(call_id)
    for index, row in enumerate(rows):
        if row.get("type") != "message":
            continue
        message = row.get("message", {})
        if message.get("role") != "assistant":
            continue
        text, calls = assistant_parts(message)
        message_word_set = content_words(text) if text else frozenset()
        if text:
            for sentence in _sentences(text):
                for name, pattern in PROPOSAL_MARKERS:
                    if pattern.search(sentence):
                        events.append(SessionEvent("proposal", run, worker, session, index,
                                                   _clip(sentence), name, words=content_words(sentence),
                                                   message_words=message_word_set))
                        break
                for name, pattern in REJECTION_MARKERS:
                    if pattern.search(sentence):
                        events.append(SessionEvent("rejection", run, worker, session, index,
                                                   _clip(sentence), name, words=content_words(sentence)))
                        break
        for call in calls:
            call_id = call.get("id")
            arguments = json.dumps(call.get("arguments", {}), ensure_ascii=False)
            executed = isinstance(call_id, str) and call_id in executed_ids
            events.append(SessionEvent(
                "tool_execution", run, worker, session, index, _clip(arguments),
                tool_name=call.get("name"), tool_call_id=call_id, executed=executed,
                is_error=(call_id in errored_ids) if executed else None,
                words=content_words(arguments)))
    return events


def extract_run(run_dir: Path) -> list[SessionEvent]:
    events: list[SessionEvent] = []
    sessions_root = run_dir / "artifacts" / "sessions"
    for worker_dir in sorted(sessions_root.iterdir()):
        for path in sorted(worker_dir.glob("*.jsonl")):
            rows = load_session(path)
            events.extend(extract_session(run_dir.name, worker_dir.name, path.name, rows))
    return events


def associate_candidate_tests(events: list[SessionEvent], *, turn_window: int = DEFAULT_TURN_WINDOW,
                              overlap_words: int = DEFAULT_OVERLAP_WORDS) -> list[CandidateTest]:
    """预注册关联规则：同 session 内，proposal 后 N 条消息的已执行调用，
    与假设句 content-word 重叠 ≥ overlap_words。"""
    proposals = [event for event in events if event.kind == "proposal"]
    tools = [event for event in events if event.kind == "tool_execution" and event.executed]
    # proposal 侧词汇 = 所在 assistant 消息全文 content words（通用规则：假设在
    # 消息语境中陈述，测试命令与语境共享词汇；句子级词汇在 DS 阳性对照上召回
    # 不足，校准报告记录了该选择对 diffecient 复现类误报的影响）。
    candidates: list[CandidateTest] = []
    for proposal in proposals:
        words = proposal.message_words or proposal.words
        for tool in tools:
            if tool.session != proposal.session:
                continue
            if not (0 <= tool.message_index - proposal.message_index <= turn_window):
                continue
            shared = tuple(sorted(words & tool.words))
            if len(shared) >= overlap_words:
                candidates.append(CandidateTest(proposal, tool, shared))
    return candidates


def summarize_run(events: list[SessionEvent], tests: list[CandidateTest], run: str) -> dict:
    proposals = [event for event in events if event.kind == "proposal"]
    rejections = [event for event in events if event.kind == "rejection"]
    return {
        "run": run,
        "sessions_with_proposals": len({event.session for event in proposals}),
        "proposal_events": len(proposals),
        "rejection_events": len(rejections),
        "executed_tool_calls": sum(1 for event in events if event.kind == "tool_execution" and event.executed),
        "candidate_tests": len(tests),
    }
