"""Conclude 单合同 A/B：同一题、seed、模型、Worker 数、预算，只差 Conclude 合同。

两臂：
  full  = round5-ledger   （现状：同一消息里台账围栏 + 终局 JSON）
  short = round5-shortjson（单合同：终局 JSON + 极简 register_attempt）

共享 bootstrap/explore/reason/bootstrap_conclude 逐字节相同；只有
explore_conclude.md 不同，且 short 臂的 Conclude 注入不再叠加 Turn 策略
（runtime.render_recovery_prompt 的 plain=True 分支）。

用法（必须在 WSL/Linux 里跑，runner 用 /run/cairn-ipc/model.sock）：
    python scripts/conclude_contract_pair.py full   [env_file]
    python scripts/conclude_contract_pair.py short  [env_file]
    python scripts/conclude_contract_pair.py verdict

默认题 palo s43：已有 384 调用的 off 基线可作趋势参照，但严格 192 对照以本
脚本跑出的两臂为准。不打印密钥；目录已存在即拒绝，不覆盖、不续跑。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "cairn" / "src")]

from experiments.config import resolve_spec  # noqa: E402
from experiments.deepseek_admission import credential  # noqa: E402
from experiments.round5 import (  # noqa: E402
    LEDGER3_EXTENSION_ENV,
    LEDGER3_EXTENSION_PATH,
    LEDGER3_SCHEMA,
    LEDGER_PATH,
)
from experiments.runner import run  # noqa: E402

SYSTEM = "cairn-files-deepseek-v1"
MODEL = "deepseek-flash-palo-gate"
TASK = "nyuctf:2016f-rev-palo_alto"
SEED = 43
WORKERS = 2
BUDGET = "nyu-admission-45m"  # 192 calls / 2700s / $7.5，与 2026-10-12 基线同一档预算
OUT = ROOT / "runs" / "conclude-contract-pair"

ARMS = {
    "full": {"prompt_group": "round5-ledger", "gate": "off"},
    "short": {"prompt_group": "round5-shortjson", "gate": "off"},
}
GATE = "off"  # 两臂都用 off：A/B 只测 Conclude 合同，不混入 V4-Lite 闭环


def patch_runtime(prompt_group: str) -> None:
    import experiments.model_proxy.deepseek_contract as contract
    import experiments.round5 as round5

    contract.require_admission = lambda campaign=False: None

    def ledger_settings(spec):
        if spec.task["task_id"] != TASK or spec.seed != SEED:
            return None
        return {
            "task": TASK,
            "path": LEDGER_PATH,
            "policy_version": LEDGER3_SCHEMA,
            "v4lite_gate": GATE,
        }

    def apply_ledger(spec, config):
        settings = ledger_settings(spec)
        if settings is None:
            return config
        runtime = dict(config["runtime"])
        runtime["hypothesis_ledger"] = settings
        runtime["prompt_group"] = prompt_group
        common_env = dict(config.get("common_env") or {})
        common_env[LEDGER3_EXTENSION_ENV] = LEDGER3_EXTENSION_PATH
        return {**config, "runtime": runtime, "common_env": common_env}

    round5.ledger_settings = ledger_settings
    round5.apply_ledger = apply_ledger


def spec_for_arm(arm: str):
    patch_runtime(ARMS[arm]["prompt_group"])
    return resolve_spec(SYSTEM, TASK, MODEL, WORKERS, BUDGET, SEED)


def _read_jsonl(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            rows.append(json.loads(line))
        except Exception:
            continue
    return rows


def _sse_text_and_finish(raw: bytes) -> tuple[str, list[str]]:
    """response.bin 是原始 SSE；拼出 delta.content 并收集 finish_reason。"""
    parts: list[str] = []
    finish: list[str] = []
    for line in raw.decode("utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if payload == "[DONE]":
            break
        try:
            obj = json.loads(payload)
        except Exception:
            continue
        choices = obj.get("choices") or []
        if not choices:
            continue
        choice = choices[0]
        if choice.get("finish_reason"):
            finish.append(choice["finish_reason"])
        content = (choice.get("delta") or {}).get("content")
        if isinstance(content, str):
            parts.append(content)
    return "".join(parts), finish


def _conclude_stats(run_dir: Path) -> dict:
    """从 proxy 请求/响应判断截断与 JSON，从 ledger/graph 判断 attempt 与 Fact。"""
    from cairn.dispatcher.contracts import validate_explore_payload
    from cairn.dispatcher.output_parser import iter_json_objects

    audit = run_dir / "artifacts" / "proxy-audit.jsonl"
    proxy = run_dir / "artifacts" / "proxy"
    concludes = retries = truncated = parsed = 0
    usage_out = 0
    for row in _read_jsonl(audit):
        if row.get("kind") != "llm_call_completed":
            continue
        call = row.get("call_id")
        req = proxy / f"{call}-request.json"
        resp = proxy / f"{call}-response.bin"
        if not req.is_file() or not resp.is_file():
            continue
        try:
            payload = json.loads(req.read_text(encoding="utf-8"))
        except Exception:
            continue
        users = [m for m in (payload.get("messages") or []) if m.get("role") == "user"]
        if not users:
            continue
        last = users[-1].get("content")
        if isinstance(last, list):
            last = "\n".join(p.get("text", "") for p in last if isinstance(p, dict))
        if not isinstance(last, str):
            continue
        if "This is the conclude phase." in last:
            concludes += 1
        elif "Conclude retry" in last:
            retries += 1
        else:
            continue
        usage_out += int((row.get("usage") or {}).get("output_tokens") or 0)
        text, finish = _sse_text_and_finish(resp.read_bytes())
        if "length" in finish:
            truncated += 1
        for candidate in iter_json_objects(text):
            try:
                validate_explore_payload(candidate)
            except Exception:
                continue
            parsed += 1
            break

    ledger_path = run_dir / "artifacts" / "hypothesis-ledger.json"
    attempts = 0
    if ledger_path.is_file():
        try:
            doc = json.loads(ledger_path.read_text(encoding="utf-8"))
        except Exception:
            doc = {}
        for hyp in (doc.get("hypotheses") or {}).values():
            if isinstance(hyp, dict):
                attempts += len(hyp.get("attempts") or {})

    graph_path = run_dir / "graph_snapshot.json"
    facts = 0
    if graph_path.is_file():
        try:
            graph = json.loads(graph_path.read_text(encoding="utf-8"))
        except Exception:
            graph = {}
        facts = sum(1 for f in (graph.get("facts") or []) if f.get("id") not in ("origin", "goal"))

    return {
        "conclude_calls": concludes,
        "conclude_retry_calls": retries,
        "truncated": truncated,
        "stage_json_parsed": parsed,
        "output_tokens": usage_out,
        "attempts": attempts,
        "facts": facts,
    }


def verdict() -> int:
    rows = {}
    comparisons = {**ARMS}
    # 归档的 full 臂可以直接当基线：同题/seed/模型/Worker/预算/组/门，且是当前
    # 代码之前跑的。要严格只差 Conclude，还是两臂都用本脚本现跑。
    archived = ROOT / "runs" / "palo-s43-gate-pair" / "off"
    if archived.is_dir():
        rows["archived_full"] = _conclude_stats(archived)
    for arm in comparisons:
        run_dir = OUT / arm
        if not run_dir.is_dir():
            print(f"{arm}: missing {run_dir}")
            continue
        rows[arm] = _conclude_stats(run_dir)
    print(json.dumps(rows, ensure_ascii=False, indent=2))
    baseline = rows.get("full") or rows.get("archived_full")
    short = rows.get("short")
    if baseline is not None and short is not None:
        checks = {
            "truncated_short_is_zero": short["truncated"] == 0,
            "facts_not_lower": short["facts"] >= baseline["facts"],
            "attempts_not_lower": short["attempts"] >= baseline["attempts"],
            "stage_json_all_parsed": short["stage_json_parsed"] == short["conclude_calls"],
        }
        print(json.dumps({"baseline": "full" if "full" in rows else "archived_full", "verdict": checks},
                         ensure_ascii=False, indent=2))
        return 0 if all(checks.values()) else 2
    return 1


def main() -> int:
    if len(sys.argv) < 2 or sys.argv[1] not in {*ARMS, "verdict"}:
        raise SystemExit("usage: conclude_contract_pair.py full|short|verdict [env_file]")
    if sys.argv[1] == "verdict":
        return verdict()
    arm = sys.argv[1]
    env_file = Path(sys.argv[2]) if len(sys.argv) > 2 else ROOT.parents[1] / ".env"
    key = credential(env_file)
    if not key:
        raise SystemExit(f"missing provider credential in {env_file}")
    os.environ["EXPERIMENT_DEEPSEEK_API_KEY"] = key

    spec = spec_for_arm(arm)
    target = OUT / arm
    if target.exists():
        raise SystemExit(f"run directory already exists: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    print(json.dumps({
        "arm": arm,
        "prompt_group": ARMS[arm]["prompt_group"],
        "gate": GATE,
        "task": TASK,
        "seed": SEED,
        "workers": WORKERS,
        "budget": BUDGET,
        "model": spec.model["model_id"],
        "llm_calls": spec.budget["llm_calls"],
        "wall_clock_seconds": spec.budget["wall_clock_seconds"],
        "cost_usd": spec.budget["cost_usd"],
        "ledger": LEDGER3_SCHEMA,
        "directory": str(target),
    }, ensure_ascii=False), flush=True)

    summary = run(spec, target, allow_real_provider=True)
    print(json.dumps({
        "arm": arm,
        "status": summary.get("status"),
        "protocol_valid": summary.get("protocol_valid"),
        "termination_reason": summary.get("termination_reason"),
        "directory": summary.get("directory"),
    }, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
