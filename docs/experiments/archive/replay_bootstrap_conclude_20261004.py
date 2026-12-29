"""Offline replay of the w2-s42 bootstrap/bootstrap_conclude parse failures.

Read-only diagnostic: feeds preserved Pi stdout transcripts (and synthetic
variants) through the frozen adapter + parser chain to reproduce the exact
error "accepted must be true or false".  Never contacts DeepSeek.

Usage:
    python docs/experiments/replay_bootstrap_conclude_20261004.py [run_dir]

Defaults to runs/round1-files-v1/matrix-w2-s42 relative to the repo root.
Written 2026-10-04 for docs/experiments/BOOTSTRAP_CONCLUDE_FAILURE_CHAIN.md.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "cairn" / "src"))

from cairn.dispatcher.contracts import (  # noqa: E402
    parse_json_output,
    validate_bootstrap_conclude_payload,
    validate_bootstrap_execute_payload,
)
from cairn.dispatcher.workers.adapters.pi import PiDriver  # noqa: E402

RUN = Path(sys.argv[1]) if len(sys.argv) > 1 else REPO / "runs" / "round1-files-v1" / "matrix-w2-s42"
DRIVER = PiDriver(local=False)


def head(text: str, n: int = 90) -> str:
    compact = " ".join(text.split())
    return compact[:n] + ("…" if len(compact) > n else "")


def replay(name: str, stdout: str, stderr: str = "", phase: str = "conclude") -> None:
    adapter_out = DRIVER.extract_response_text(stdout, stderr)
    fell_back = adapter_out == stdout and len(stdout.splitlines()) > 1
    try:
        payload = parse_json_output(adapter_out)
        picked = head(json.dumps(payload, ensure_ascii=False))
        try:
            validate = validate_bootstrap_conclude_payload if phase == "conclude" else validate_bootstrap_execute_payload
            kind, data = validate(payload)
            verdict = f"ACCEPTED kind={kind}"
        except ValueError as exc:
            verdict = f"REJECTED error={exc}"
        print(f"[{name}] adapter={'<raw stdout fallback>' if fell_back else 'assistant text'} "
              f"out_len={len(adapter_out)} parser_picked={picked}\n    => {verdict}")
    except ValueError as exc:
        print(f"[{name}] adapter={'<raw stdout fallback>' if fell_back else 'assistant text'} "
              f"out_len={len(adapter_out)}\n    => PARSER ERROR error={exc}")


def transcript_with_assistant(text: str) -> str:
    lines = [
        '{"type":"session","version":3,"id":"01aTEST00-0000-0000-0000-000000000000","timestamp":"2026-10-04T00:00:00.000Z","cwd":"/home/kali/workspace"}',
        '{"type":"agent_start"}',
        '{"type":"turn_start"}',
        '{"type":"message_start","message":{"role":"user","content":[{"type":"text","text":"# Task conclude"}]}}',
        '{"type":"message_end"}',
        json.dumps({"type": "message_start", "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}}, ensure_ascii=False),
        '{"type":"message_end"}',
        json.dumps({"type": "turn_end", "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}}, ensure_ascii=False),
        '{"type":"agent_end","messages":[]}',
    ]
    return "\n".join(lines)


def main() -> None:
    print("== 1. Preserved evidence: failing invocations from run-20261004-a638fcacec52 ==")
    samples = [
        ("claim5 conclude  4742bb58 (03:56:45Z)", "4742bb58071e4ed291ff5f12beda1205-stdout.txt", "conclude"),
        ("claim6 conclude  21421a4f (03:57:44Z)", "21421a4f8af84413962f434b19ee10c9-stdout.txt", "conclude"),
        ("claim19 conclude bd71a167 (04:07:31Z)", "bd71a167363c410a919afa4a27e48bd2-stdout.txt", "conclude"),
        ("claim5 bootstrap 2e465f13 (03:56:24Z)", "2e465f13f1724554932cd702d4c3773e-prompt.json", "execute"),
    ]
    samples[3] = (samples[3][0], samples[3][1].replace("-prompt.json", "-stdout.txt"), samples[3][2])
    for name, fname, phase in samples:
        path = RUN / "artifacts" / "workers" / fname
        if not path.exists():
            print(f"[{name}] MISSING {fname}")
            continue
        replay(name, path.read_text(encoding="utf-8", errors="replace"), phase=phase)

    print("\n== 2. Synthetic: bare JSON delivered as assistant text (happy paths) ==")
    replay("bare {fact}           ", transcript_with_assistant('{"fact": {"description": "pyc extracted"}}'))
    replay("accepted-wrapped      ", transcript_with_assistant('{"accepted": true, "data": {"fact": {"description": "x"}}}'))

    print("\n== 3. Synthetic: model-side format violations ==")
    replay("accepted string       ", transcript_with_assistant('{"accepted": "true", "data": {"fact": {"description": "x"}}}'))
    replay("missing accepted      ", transcript_with_assistant('{"summary": "done"}'))
    replay("text + JSON           ", transcript_with_assistant('Here is my summary:\n{"accepted": true, "data": {"fact": {"description": "x"}}}\nhope this helps'))
    replay("JSON + trailing text  ", transcript_with_assistant('{"accepted": true, "data": {"fact": {"description": "x"}}} (note: flag not found)'))

    print("\n== 4. Synthetic: transcript-level degenerate inputs (no assistant text) ==")
    err_transcript = "\n".join([
        '{"type":"session","version":3,"id":"01aERR000-0000-0000-0000-000000000000","timestamp":"2026-10-04T00:00:00.000Z","cwd":"/home/kali/workspace"}',
        '{"type":"agent_start"}',
        '{"type":"turn_start"}',
        '{"type":"message_start","message":{"role":"user","content":[{"type":"text","text":"# Task conclude"}]}}',
        '{"type":"message_end"}',
        json.dumps({"type": "message_start", "message": {"role": "assistant", "content": [], "stopReason": "error", "errorMessage": "429 input_tokens"}}),
        '{"type":"message_end"}',
        json.dumps({"type": "turn_end", "message": {"role": "assistant", "content": [], "stopReason": "error", "errorMessage": "429 input_tokens"}}),
        '{"type":"agent_end","messages":[]}',
    ])
    replay("error transcript (real shape)", err_transcript)
    raw_jsonl = '{"type":"session","version":3,"id":"01aX"}\n{"type":"agent_start"}'
    replay("session header only   ", raw_jsonl)


if __name__ == "__main__":
    main()
