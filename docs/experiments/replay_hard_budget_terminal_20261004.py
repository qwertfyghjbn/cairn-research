"""阶段二验收：w2-s42 真实 audit 重放 hard-budget 终态检测。

用真实 poll() 代码路径（experiments/runtime/file_run.py）逐行重放
run-20261004-a638fcacec52 的 proxy-audit.jsonl（artifact 字节由归档的
artifacts/proxy/ 供给，poll 内部按 ref 校验 size/sha256），证明：

- 修复后的状态机在第一条永久预算拒绝（2026-10-04T03:55:50.725Z，
  reason=input_tokens）处即返回 budget_exhausted 终态；
- 对照实际 run：直到 04:08:17.146Z 才因 provider_failure 终止，
  期间 16 次 bootstrap 重派、385 次 429 属于纯空转。

纯本地只读，不调用 DeepSeek。用法：
    python docs/experiments/replay_hard_budget_terminal_20261004.py [run_dir]
"""

from __future__ import annotations

import contextlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from experiments.runtime import file_run as file_run_module  # noqa: E402
from experiments.runtime.file_run import FileRun  # noqa: E402

RUN = Path(sys.argv[1]) if len(sys.argv) > 1 else REPO / "runs" / "round1-files-v1" / "matrix-w2-s42"

# w2-s42 的 state.json 冻结快照（37 个调用、exhaustion 为空、pending=0）：
# 正是它导致旧 runner 20 分钟看不到终态。用同等形状模拟"读到的 state 停滞"。
FROZEN_STATE = {
    "audit_failed": False,
    "ledger": {"closed_reason": None, "metering_failure": None, "exhaustion": None, "pending": 0, "calls": []},
}


def make_run() -> FileRun:
    run = FileRun.__new__(FileRun)
    run.bridge = None
    run.lease_failed = False
    run.sandbox = SimpleNamespace(gateway=None)
    run.state = FROZEN_STATE
    run.rows = []
    run.starts = {}
    run._permanent_denial = None
    run.fault_profile = None
    run.collector = None
    run.writer = None
    return run


def main() -> None:
    audit_path = RUN / "artifacts" / "proxy-audit.jsonl"
    rows = [json.loads(line) for line in audit_path.read_bytes().splitlines() if line.strip()]
    print(f"audit rows: {len(rows)} ({audit_path})")

    proxy_dir = RUN / "artifacts" / "proxy"
    # 只重放 journal 实际能处理的行：14 个挂起调用的 artifact 从未归档
    # （w2 的证据缺口），真实 runner 的 self.rows 也从未包含它们。
    archived_calls = {
        p.name.split("-request.json")[0]
        for p in proxy_dir.glob("*-request.json")
    }
    journal_rows = [
        r for r in rows
        if r.get("kind") != "llm_call_started" or r.get("call_id") in archived_calls
    ]
    journal_rows = [
        r for r in journal_rows
        if r.get("kind") != "llm_call_completed" or r.get("call_id") in archived_calls
    ]
    print(f"journal-visible rows: {len(journal_rows)} (archived calls: {len(archived_calls)})")
    rows = journal_rows
    emitted: list[dict] = []
    state = {"payload": b""}

    class ReplayWriter:
        def emit(self, kind, payload, **_kwargs):
            event = {"event_id": f"evt-{len(emitted) + 1:06d}"}
            emitted.append({"kind": kind, **payload})
            return event

        def artifact(self, *_args, **_kwargs):
            return None

    def serve_file(_gateway, path, **_kwargs):
        name = Path(path).name
        if name == "requests.jsonl":
            return state["payload"]
        return (proxy_dir / name).read_bytes()

    run = make_run()
    run.writer = ReplayWriter()
    fired_at = None
    fired_result = None
    # 模拟 runner 轮询：每次把 audit 的一个新前缀喂给真实 poll()。
    with mock.patch.object(file_run_module, "read_live_state", lambda _gw: FROZEN_STATE), \
            mock.patch.object(file_run_module, "read_file", serve_file):
        for index in range(1, len(rows) + 1):
            state["payload"] = ("\n".join(json.dumps(r) for r in rows[:index]) + "\n").encode()
            result = run.poll()
            if result is not None:
                fired_at = index
                fired_result = result
                break
    print(f"collector-emitted llm journal events during replay: {len(emitted)}")

    if fired_at is None:
        raise SystemExit("FAIL: 终态检测未触发（不应发生：w2 存在永久拒绝行）")

    trigger = rows[fired_at - 1]
    first_denial_index = next(
        i for i, r in enumerate(rows)
        if r.get("kind") == "request_denied" and r.get("reason") not in ("budget_reserved", "duplicate_request")
    )
    first_denial = rows[first_denial_index]
    starts_after = sum(1 for r in rows[fired_at:] if r.get("kind") == "llm_call_started")
    denials_total = sum(1 for r in rows if r.get("kind") == "request_denied")
    denials_after = sum(1 for r in rows[fired_at:] if r.get("kind") == "request_denied")

    print(f"终态触发行 index={fired_at} timestamp={trigger['timestamp']} kind={trigger['kind']} reason={trigger.get('reason')}")
    print(f"第一条永久拒绝 timestamp={first_denial['timestamp']} reason={first_denial['reason']}")
    print(f"poll() 返回: {json.dumps(fired_result, ensure_ascii=False)}")
    print(f"触发后 audit 中的 llm_call_started 数（应为 0，即无新 upstream attempt）: {starts_after}")
    print(f"实际 run 中该时点之后的 429 拒绝数（纯空转，修复后可避免）: {denials_after}/{denials_total}")

    checks = [
        ("第一条永久拒绝即触发终态", fired_at - 1 == first_denial_index),
        ("终态 budget_type=input_tokens", fired_result.get("budget_type") == "input_tokens"),
        ("来源为 audit 检测（不依赖冻结的 state.json）", fired_result.get("source") == "audit_request_denied"),
        ("触发后无任何新 upstream 调用", starts_after == 0),
        ("避免的空转 429 > 300", denials_after > 300),
    ]
    failed = [name for name, ok in checks if not ok]
    for name, ok in checks:
        print(f"[{'PASS' if ok else 'FAIL'}] {name}")
    if failed:
        raise SystemExit(f"FAILED: {failed}")
    print(
        f"\n结论：同一 w2-s42 故障重放时，修复后的状态机于 {first_denial['timestamp']} "
        "即以 budget_exhausted 终止（实际 run 拖到 04:08:17Z 才以 provider_failure 终止；"
        "03:56 之后的 16 次 bootstrap 重派与 385 次 429 均可避免）。"
    )


if __name__ == "__main__":
    main()
