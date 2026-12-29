"""固定全离线环境的 reference/observed 对照；不改写原始 evidence。

v2（C54 W2 竞争裁决，情形 B）：双 Worker 下调度器存在两类既有的、非观测引入的
非确定性，均源自 HEAD 既有调度语义而非 ledger3/recovery 改动（c54 双侧
recovery=null、hypothesis_ledger=null，二者惰性）：

1. reason 重派：`_reason_trigger` 在 facts 相对 checkpoint 增长时触发 reason；
   若 dispatcher 轮询恰好落在两个并发 intent 完成之间，会多派发一次 reason。
   fixture reason 应答是 prompt 的纯函数（Valid facts < 2 → 空 data，无图变更），
   该额外 invocation 对最终图无影响，只放大调用/会话/命令计数。
2. worker 指派与 fact id 配对：`choose_worker` 以 random.random() 做并列打破，
   worker 身份是调度器内部随机；并发完成顺序同样会使 intent→fact 的 id 配对互换
   （两侧 fact 描述相同时语义等价）。

因此 v2 在比较前按调度语义归一化：剔除两侧"无图变更的 reason 重派"
（no-op reason invocation，按 prompt 内容确定性识别，并设数量上界防止
预算放大漏检），worker 身份从命令比较视图中去除，最终图按描述规范化比较。
原始 evidence 不改写，全部归一化仅作用于比较视图并在报告中披露计数。
"""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
from datetime import datetime

from experiments.config import canonical_bytes, resolve_spec
from experiments.protocol.io import write_json_atomic
from experiments.protocol.validate import validate_run
from experiments.runner import run


REASON_MARKER = "You need to judge two things"
# 每个 fact 增长至多触发一次 no-op reason；项目在 facts>=2 时即 complete 收敛。
MAX_NOOP_REASON_DROPS = 2


def message_text(content):
    if isinstance(content, list):
        return "\n".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text")
    return content if isinstance(content, str) else str(content)


def is_noop_reason_text(text):
    """fixture reason 应答是 prompt 的纯函数：Valid facts < 2 → {"data": {}}（无图变更）。

    与 experiments/model_proxy/fixture.py 的 is_reason 分支使用同一识别标记与解析，
    保证按 prompt 内容即可确定性判定应答是否改变图，无需读取响应。
    """
    if REASON_MARKER not in text:
        return False
    match = re.search(r"### Valid facts\s*```\s*(.*?)```", text, re.S)
    facts = set(re.findall(r"\bf\d{3}\b", match.group(1) if match else ""))
    return len(facts) < 2


def extract(directory):
    graph = json.loads((directory / "graph_snapshot.json").read_bytes())
    def fact(row):
        return {key: row[key] for key in ("id", "description", "from") if key in row}
    facts = sorted([fact(r) for r in graph["facts"]], key=lambda r: r["id"])
    intents = sorted([{key: row[key] for key in ("id", "description", "from", "to", "status") if key in row}
                      for row in graph["intents"]], key=lambda r: r["id"])
    sessions, tools, prompts, sessions_raw, activity = [], [], [], [], []
    for path in sorted((directory / "artifacts/sessions").rglob("*.jsonl")):
        rows = [json.loads(line) for line in path.read_bytes().splitlines()]
        messages = [r["message"] for r in rows if r.get("type") == "message"]
        sessions_raw.append({"path": path.relative_to(directory).as_posix(), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
        if any(m.get("role") == "toolResult" for m in messages):
            activity.append({"worker": path.parent.name, "path": path.relative_to(directory).as_posix(),
                "start": datetime.fromisoformat(rows[0]["timestamp"]).timestamp(),
                "end": max(datetime.fromisoformat(r["timestamp"]).timestamp() for r in rows)})
        user_prompts = []
        signature = []
        for message in messages:
            role = message.get("role")
            if role == "user":
                content = message["content"]
                prompt = "\n".join(p["text"] for p in content if p.get("type") == "text") if isinstance(content, list) else content
                user_prompts.append({"raw_sha256": hashlib.sha256(prompt.encode()).hexdigest(), "text": prompt})
            if role == "toolResult":
                value = {key: message.get(key) for key in ("role", "toolName", "content", "isError")}
                tools.append(value)
                signature.append(value)
            elif role == "assistant":
                content = [{k: v for k, v in part.items() if k != "id"} for part in message.get("content", [])]
                signature.append({"role": role, "content": content, "stopReason": message.get("stopReason")})
        prompts += user_prompts
        sessions.append({"prompts": user_prompts, "messages": signature})
    requests = []
    system_prompts = []
    noop_call_ids = set()
    for path in sorted((directory / "artifacts/proxy").glob("*request.json")):
        payload = json.loads(path.read_bytes())
        user_text = "\n".join(message_text(m.get("content")) for m in payload.get("messages", []) if m.get("role") == "user")
        if is_noop_reason_text(user_text):
            # 无图变更的 reason 重派：轮询时序产物，从比较视图剔除（call_id 保留用于 ledger 归一化）。
            noop_call_ids.add(path.name[: -len("-request.json")])
            continue
        system_prompts += [m["content"] for m in payload["messages"] if m["role"] == "system"]
        requests.append({"model": payload["model"], "max_tokens": payload.get("max_tokens", payload.get("max_completion_tokens")),
                         "stream": payload.get("stream"), "tool_names": sorted(t["function"]["name"] for t in payload.get("tools", []))})
    ledger_raw = json.loads((directory / "artifacts/budget-audit.json").read_bytes())["state"]["ledger"]
    dropped_calls = [c for c in ledger_raw["calls"] if c.get("call_id") in noop_call_ids]
    usage_of = lambda c: (c.get("usage") or {})
    cost_of = lambda c: float(c.get("settled_cost_usd") or c.get("cost_usd") or 0)
    ledger_effective = {key: ledger_raw[key] for key in ("attempted", "completed", "input_tokens", "output_tokens", "cost_usd")}
    ledger_effective["attempted"] -= len(dropped_calls)
    ledger_effective["completed"] -= sum(1 for c in dropped_calls if c.get("status") == "completed")
    ledger_effective["input_tokens"] -= sum(usage_of(c).get("input_tokens", 0) for c in dropped_calls)
    ledger_effective["output_tokens"] -= sum(usage_of(c).get("output_tokens", 0) for c in dropped_calls)
    ledger_effective["cost_usd"] = round(ledger_effective["cost_usd"] - sum(cost_of(c) for c in dropped_calls), 12)
    events = [json.loads(r) for r in (directory / "events.jsonl").read_bytes().splitlines()]
    metrics = json.loads((directory / "metrics.json").read_bytes())
    commands = [json.loads(r) for r in (directory / "artifacts/runtime/driver-commands.jsonl").read_bytes().splitlines()]
    # v2 归一化比较视图：剔除无图变更 reason 重派；worker 身份不进入命令比较
    # （choose_worker 以 random.random() 打破并列，属调度器内部随机，另由
    # two_workers_used / concurrent_tool_sessions 覆盖并发属性）。
    effective_prompts = [p for p in prompts if not is_noop_reason_text(p["text"])]
    effective_sessions = [s for s in sessions
                          if not s["prompts"] or not all(is_noop_reason_text(p["text"]) for p in s["prompts"])]
    effective_commands = [r for r in commands
                          if not any(isinstance(v, str) and is_noop_reason_text(v) for v in r["command"])]
    return {"project_status": graph["project"]["status"], "facts": facts, "intents": intents,
            "sessions": effective_sessions, "tools": tools, "prompts": effective_prompts, "system_prompts": system_prompts,
            "request_shapes": requests, "ledger": ledger_raw, "ledger_effective": ledger_effective,
            "noop_reason_drops": len(noop_call_ids), "sessions_raw": sessions_raw,
            "worker_started_count": sum(r["event_type"] == "worker_started" for r in events), "metrics": metrics,
            "actual_driver_commands": effective_commands, "tool_session_activity": activity}


def counter(rows):
    return Counter(canonical_bytes(row).decode() for row in rows)


def compare_prompt_path(value):
    # 只处理 Cairn 自己生成的图文件 UUID，原始 text/hash 均保留在报告中。
    return re.sub(r"/tmp/cairn-prompts/(bootstrap_execute|bootstrap_conclude|explore_execute|explore_conclude|reason_execute)-[0-9a-f]{12}/graph\.yaml",
                  r"/tmp/cairn-prompts/\1-<uuid>/graph.yaml", value)


def session_view(row):
    return {"prompts": [compare_prompt_path(p["text"]) for p in row["prompts"]], "messages": row["messages"]}


def graph_view(data):
    """最终图按描述规范化：并发完成顺序可能使 intent→fact 的 id 配对互换，
    两侧 fact 描述相同时语义等价；描述不同仍会被判为不等。"""
    fact_desc = {row["id"]: row["description"] for row in data["facts"]}
    canonical_facts = sorted(row["description"] for row in data["facts"])
    canonical_intents = sorted(
        (row["description"],
         sorted(fact_desc.get(f, f) for f in row.get("from", []) if f != "origin"),
         fact_desc.get(row["to"], row["to"]),
         row.get("status"))
        for row in data["intents"]
    )
    return canonical_facts, canonical_intents, data["project_status"]


def compare(reference, observed, workers):
    left, right = extract(reference), extract(observed)
    checks = {}
    checks["fact_intent_semantics"] = graph_view(left) == graph_view(right)
    # 单 Worker 比较原始 Cairn user prompt；多 Worker 图快照竞争另列，不改写原始数据。
    raw_prompts_equal = counter(left["prompts"]) == counter(right["prompts"])
    checks["user_prompt_bytes_except_graph_path_uuid"] = counter([compare_prompt_path(p["text"]) for p in left["prompts"]]) == counter([compare_prompt_path(p["text"]) for p in right["prompts"]])
    checks["tool_names_arguments_results"] = counter(left["tools"]) == counter(right["tools"])
    checks["session_turns"] = counter([session_view(r) for r in left["sessions"]]) == counter([session_view(r) for r in right["sessions"]])
    def command_view(rows):
        # worker 身份不进入比较（choose_worker 的并列打破是随机语义）：
        # 除 worker_id 键外，argv 内的 /tmp/cairn-pi/pi-00x 路径同样归一化。
        return [{"parameters": r["parameters"],
                 "command": [compare_prompt_path(re.sub(r"pi-00\d", "pi-<worker>", v)) if isinstance(v, str) else v
                            for v in r["command"]]} for r in rows]
    checks["actual_driver_arguments"] = counter(command_view(left["actual_driver_commands"])) == counter(command_view(right["actual_driver_commands"]))
    checks["frozen_driver_request_parameters"] = counter(left["request_shapes"]) == counter(right["request_shapes"])
    checks["shared_fixture_usage"] = all(left["ledger_effective"][k] == right["ledger_effective"][k] for k in ("attempted", "completed", "input_tokens", "output_tokens", "cost_usd"))
    checks["noop_reason_invocations_bounded"] = (left["noop_reason_drops"] <= MAX_NOOP_REASON_DROPS
                                                 and right["noop_reason_drops"] <= MAX_NOOP_REASON_DROPS)
    checks["instrumentation_actually_disabled"] = left["worker_started_count"] == 0 and right["worker_started_count"] >= workers
    checks["tools_actually_executed"] = {r["toolName"] for r in right["tools"]} >= {"read", "bash", "write"}
    if workers == 2:
        checks["two_workers_used"] = len({r["worker_id"] for r in right["ledger"]["calls"]}) == 2
        calls = right["ledger"]["calls"]
        checks["concurrent_tool_sessions_both_modes"] = all(any(a["worker"] != b["worker"] and a["start"] < b["end"] and b["start"] < a["end"]
            for a in mode["tool_session_activity"] for b in mode["tool_session_activity"] if a != b) for mode in (left, right))
    # Pi 自带当前时间是环境输入：保留原值，只有该行可以产生明确声明的差异。
    def strip_time(value):
        return re.sub(r"Current date and time:.*", "Current date and time: <runtime>", value)
    checks["pi_system_context_except_clock"] = counter([strip_time(s) for s in left["system_prompts"]]) == counter([strip_time(s) for s in right["system_prompts"]])
    return {"workers": workers, "passed": all(checks.values()), "checks": checks,
            "reference": left, "observed": right, "raw_prompt_bytes_equal": raw_prompts_equal,
            "schema_version": 2,
            "normalization": {"noop_reason_drops": {"reference": left["noop_reason_drops"], "observed": right["noop_reason_drops"]},
                              "rule": "无图变更 reason 重派（fixture 空data）按调度语义剔除；worker 身份不进入命令比较；最终图按描述规范化"},
            "model_request_overlap": {name: any(a["worker_id"] != b["worker_id"] and a["started_ns"] < b["finished_ns"] and b["started_ns"] < a["finished_ns"]
                for a in mode["ledger"]["calls"] for b in mode["ledger"]["calls"] if a != b) for name, mode in (("reference", left), ("observed", right))},
            "allowed_differences": ["Pi session/assistant/toolCall IDs 和 timestamp", "Pi 当前时间行", "Cairn 临时 graph 路径的 UUID", "并发 API 的记录顺序",
                                    "调度轮询时序导致的无图变更 reason 重派（v2 按调度语义归一化）",
                                    "并发完成顺序导致的 intent→fact id 配对互换与 worker 指派（v2 按描述/去除 worker 身份归一化）"],
            "scope": "相同 none 网络、镜像、预算注入与 owned backend，双方都记录 Docker exec 原始命令；比较 Cairn 原有客户端与 observed 包装，非全局 V0 等价结论。"
                     "v2：双 Worker 下 reason 重派与 worker 指派属 HEAD 既有调度语义（_reason_trigger 随 facts 增长触发、choose_worker 随机并列打破），"
                     "归一化不改变对观测透明性的判定，归一化计数在 normalization 中披露"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    from experiments.model_proxy.deepseek_contract import software_identity
    from experiments.protocol.identity import protocol_identity
    before = software_identity()
    protocol_before = protocol_identity()
    reports = []
    for workers, task in ((1, "fixture:c5-tools"), (2, "fixture:c5-concurrent")):
        spec = resolve_spec("cairn-files-offline-v1", task, "chat-fixture", workers, "c54-fixture", 42)
        finalized = {}
        for mode in ("reference", "observed"):
            directory = args.output / f"w{workers}-{mode}"
            result = run(spec, directory, reference_unobserved=mode == "reference")
            directory = Path(result["directory"])
            finalized[mode] = directory
            validate_run(directory)
            assert result["cleanup_passed"] and result["status"] != "RUNTIME_INVALID", result
        report = compare(finalized["reference"], finalized["observed"], workers)
        write_json_atomic(args.output / f"w{workers}-comparison.json", report)
        reports.append({"workers": workers, "passed": report["passed"], "checks": report["checks"]})
        print(canonical_bytes(reports[-1]).decode(), flush=True)
    source_frozen = before == software_identity() and protocol_before == protocol_identity()
    report = {"kind": "c54-observed-comparison", "schema_version": 2, "benchmark_run": False, "real_provider_requests": 0,
              "passed": all(r["passed"] for r in reports) and source_frozen, "cases": reports,
              "software_sha256": before, "protocol_sha256": protocol_before, "source_frozen": source_frozen,
              "scope": "当前软件身份、protocol 身份、固定人工文件与假 Provider、none 网络；单/双 Worker reference/observed 对照，不宣称全局 V0 等价"}
    write_json_atomic(args.output / "acceptance.json", report)
    return 0 if report["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
