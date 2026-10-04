"""阶段一验收：Typed Failure Propagation 的 w2-s42 真实证据离线 replay。

对照修复前行为（docs/experiments/replay_bootstrap_conclude_20261004.py 记录）：
- 修复前：真实 w2-s42 transcript → adapter 回退整段 stdout → parser 取到
  {"type":"session",...} 会话头 → 误报 "accepted must be true or false"。
- 修复后：同一 transcript → adapter 抛 ModelOutputError(budget_exhausted)，
  parser 不被调用；只有真实模型文本才可能进入 contract 校验。

纯本地只读，不调用 DeepSeek。用法：
    python docs/experiments/replay_failure_propagation_20261004.py [run_dir]
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "cairn" / "src"))

from cairn.dispatcher.contracts import (  # noqa: E402
    ContractViolation,
    parse_json_output,
    validate_bootstrap_conclude_payload,
)
from cairn.dispatcher.tasks.common import extract_model_output  # noqa: E402
from cairn.dispatcher.workers.adapters.pi import PiDriver  # noqa: E402
from cairn.dispatcher.workers.failures import ModelOutputError  # noqa: E402

RUN = Path(sys.argv[1]) if len(sys.argv) > 1 else REPO / "runs" / "round1-files-v1" / "matrix-w2-s42"
DRIVER = PiDriver(local=False)

RESULTS: list[tuple[str, str, str]] = []  # (case, got, expected)


def check(case: str, got: str, expected: str) -> None:
    RESULTS.append((case, got, expected))
    mark = "PASS" if got == expected else "FAIL"
    print(f"[{mark}] {case}\n      got      = {got}\n      expected = {expected}")


def run_pipeline(label: str, stdout: str) -> str:
    """模拟任务层：adapter 边界 → parser → validator，返回终态描述。"""
    try:
        model_output = extract_model_output(DRIVER, stdout, "")
    except ModelOutputError as exc:
        return f"typed_failure:{exc.failure_class} (parser_not_invoked)"
    try:
        payload = parse_json_output(model_output)
    except ValueError:
        return "parse_error (model text exists but contains no JSON)"
    try:
        kind, data = validate_bootstrap_conclude_payload(payload)
        return f"accepted:{kind}"
    except ContractViolation as exc:
        return f"contract_invalid:{str(exc)[:80]}"
    except ValueError as exc:  # pragma: no cover
        return f"other_value_error:{exc}"


def transcript_with_text(text: str) -> str:
    return "\n".join(
        [
            '{"type":"session","version":3,"id":"01aTEST00-0000-0000-0000-000000000000","timestamp":"2026-10-04T00:00:00.000Z","cwd":"/home/kali/workspace"}',
            '{"type":"agent_start"}',
            '{"type":"turn_start"}',
            json.dumps({"type": "message_start", "message": {"role": "user", "content": [{"type": "text", "text": "# Task"}]}}),
            '{"type":"message_end"}',
            json.dumps({"type": "message_start", "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}}),
            '{"type":"message_end"}',
            json.dumps({"type": "turn_end", "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}}),
            '{"type":"agent_end","messages":[]}',
        ]
    )


def main() -> None:
    print("== 场景 1：合法 JSON（裸 fact 与 accepted 包装）→ accepted ==")
    check(
        "bare fact JSON",
        run_pipeline("", transcript_with_text('{"fact":{"description":"pyc extracted"}}')),
        "accepted:fact",
    )
    check(
        "accepted-wrapped JSON",
        run_pipeline("", transcript_with_text('{"accepted":true,"data":{"fact":{"description":"x"}}}')),
        "accepted:fact",
    )

    print("\n== 场景 2：真实 schema-invalid JSON → contract_invalid ==")
    check(
        "session-header-shaped JSON as model text",
        run_pipeline("", transcript_with_text('{"type":"session","version":3,"id":"x"}')),
        "contract_invalid:contract_invalid: conclude payload shape {id, type, version} does not match cont",
    )
    check(
        "accepted as string",
        run_pipeline("", transcript_with_text('{"accepted":"true","data":{"fact":{"description":"x"}}}')),
        "contract_invalid:contract_invalid: accepted must be a boolean, got 'true'",
    )

    print("\n== 场景 3：content=[] + stopReason=error → typed failure，parser 不调用 ==")
    error_transcript = "\n".join(
        [
            '{"type":"session","version":3,"id":"01aERR000-0000-0000-0000-000000000000","timestamp":"2026-10-04T00:00:00.000Z","cwd":"/home/kali/workspace"}',
            '{"type":"agent_start"}',
            '{"type":"turn_start"}',
            '{"type":"message_start","message":{"role":"user","content":[{"type":"text","text":"# Task"}]}}',
            '{"type":"message_end"}',
            json.dumps({"type": "message_start", "message": {"role": "assistant", "content": [], "stopReason": "error", "errorMessage": "429 input_tokens"}}),
            '{"type":"message_end"}',
            json.dumps({"type": "turn_end", "message": {"role": "assistant", "content": [], "stopReason": "error", "errorMessage": "429 input_tokens"}}),
            '{"type":"agent_end","messages":[]}',
        ]
    )
    check(
        "content=[] + stopReason=error (429 input_tokens)",
        run_pipeline("", error_transcript),
        "typed_failure:budget_exhausted (parser_not_invoked)",
    )

    print("\n== 场景 4：真实 w2-s42 保存的失败 transcript → 不得再解析 session header ==")
    real_samples = [
        "4742bb58071e4ed291ff5f12beda1205-stdout.txt",  # claim5 conclude 03:56:45Z
        "21421a4f8af84413962f434b19ee10c9-stdout.txt",  # claim6 conclude 03:57:44Z
        "bd71a167363c410a919afa4a27e48bd2-stdout.txt",  # claim19 conclude 04:07:31Z
        "2e465f13f1724554932cd702d4c3773e-stdout.txt",  # claim5 bootstrap 03:56:24Z
    ]
    for sample in real_samples:
        path = RUN / "artifacts" / "workers" / sample
        if not path.exists():
            check(sample[:40], f"MISSING {path}", "typed_failure:budget_exhausted (parser_not_invoked)")
            continue
        stdout = path.read_text(encoding="utf-8", errors="replace")
        got = run_pipeline(sample[:18], stdout)
        check(
            f"real w2-s42 {sample[:18]}",
            got,
            "typed_failure:budget_exhausted (parser_not_invoked)",
        )

    failed = [row for row in RESULTS if row[1] != row[2]]
    print(f"\n== 结果：{len(RESULTS) - len(failed)}/{len(RESULTS)} PASS ==")
    if failed:
        for case, got, expected in failed:
            print(f"  FAIL {case}: got={got!r}")
        raise SystemExit(1)
    print("全部通过：无模型输出不再进入 JSON parser，session header 不再被当作 conclude JSON。")


if __name__ == "__main__":
    main()
