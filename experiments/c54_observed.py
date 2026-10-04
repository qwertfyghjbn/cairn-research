"""固定全离线环境的 reference/observed 对照；不改写原始 evidence。"""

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
    for path in sorted((directory / "artifacts/proxy").glob("*request.json")):
        payload = json.loads(path.read_bytes())
        system_prompts += [m["content"] for m in payload["messages"] if m["role"] == "system"]
        requests.append({"model": payload["model"], "max_tokens": payload.get("max_tokens", payload.get("max_completion_tokens")),
                         "stream": payload.get("stream"), "tool_names": sorted(t["function"]["name"] for t in payload.get("tools", []))})
    ledger = json.loads((directory / "artifacts/budget-audit.json").read_bytes())["state"]["ledger"]
    events = [json.loads(r) for r in (directory / "events.jsonl").read_bytes().splitlines()]
    metrics = json.loads((directory / "metrics.json").read_bytes())
    commands = [json.loads(r) for r in (directory / "artifacts/runtime/driver-commands.jsonl").read_bytes().splitlines()]
    return {"project_status": graph["project"]["status"], "facts": facts, "intents": intents,
            "sessions": sessions, "tools": tools, "prompts": prompts, "system_prompts": system_prompts,
            "request_shapes": requests, "ledger": ledger, "sessions_raw": sessions_raw,
            "worker_started_count": sum(r["event_type"] == "worker_started" for r in events), "metrics": metrics,
            "actual_driver_commands": commands, "tool_session_activity": activity}


def counter(rows):
    return Counter(canonical_bytes(row).decode() for row in rows)


def compare_prompt_path(value):
    # 只处理 Cairn 自己生成的图文件 UUID，原始 text/hash 均保留在报告中。
    return re.sub(r"/tmp/cairn-prompts/(bootstrap_execute|bootstrap_conclude|explore_execute|explore_conclude|reason_execute)-[0-9a-f]{12}/graph\.yaml",
                  r"/tmp/cairn-prompts/\1-<uuid>/graph.yaml", value)


def session_view(row):
    return {"prompts": [compare_prompt_path(p["text"]) for p in row["prompts"]], "messages": row["messages"]}


def compare(reference, observed, workers):
    left, right = extract(reference), extract(observed)
    checks = {}
    checks["fact_intent_semantics"] = (left["facts"], left["intents"], left["project_status"]) == (right["facts"], right["intents"], right["project_status"])
    # 单 Worker 比较原始 Cairn user prompt；多 Worker 图快照竞争另列，不改写原始数据。
    raw_prompts_equal = counter(left["prompts"]) == counter(right["prompts"])
    checks["user_prompt_bytes_except_graph_path_uuid"] = counter([compare_prompt_path(p["text"]) for p in left["prompts"]]) == counter([compare_prompt_path(p["text"]) for p in right["prompts"]])
    checks["tool_names_arguments_results"] = counter(left["tools"]) == counter(right["tools"])
    checks["session_turns"] = counter([session_view(r) for r in left["sessions"]]) == counter([session_view(r) for r in right["sessions"]])
    def command_view(rows):
        return [{"worker_id": r["worker_id"], "parameters": r["parameters"],
                 "command": [compare_prompt_path(v) for v in r["command"]]} for r in rows]
    checks["actual_driver_arguments"] = counter(command_view(left["actual_driver_commands"])) == counter(command_view(right["actual_driver_commands"]))
    checks["frozen_driver_request_parameters"] = counter(left["request_shapes"]) == counter(right["request_shapes"])
    checks["shared_fixture_usage"] = all(left["ledger"][k] == right["ledger"][k] for k in ("attempted", "completed", "input_tokens", "output_tokens", "cost_usd"))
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
            "model_request_overlap": {name: any(a["worker_id"] != b["worker_id"] and a["started_ns"] < b["finished_ns"] and b["started_ns"] < a["finished_ns"]
                for a in mode["ledger"]["calls"] for b in mode["ledger"]["calls"] if a != b) for name, mode in (("reference", left), ("observed", right))},
            "allowed_differences": ["Pi session/assistant/toolCall IDs 和 timestamp", "Pi 当前时间行", "Cairn 临时 graph 路径的 UUID", "并发 API 的记录顺序"],
            "scope": "相同 none 网络、镜像、预算注入与 owned backend，双方都记录 Docker exec 原始命令；比较 Cairn 原有客户端与 observed 包装，非全局 V0 等价结论"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    from experiments.model_proxy.deepseek_contract import software_identity
    before = software_identity()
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
    report = {"kind": "c54-observed-comparison", "benchmark_run": False, "real_provider_requests": 0,
              "passed": all(r["passed"] for r in reports) and before == software_identity(), "cases": reports,
              "software_sha256": before, "source_frozen": before == software_identity(),
              "scope": "当前软件身份、固定人工文件与假 Provider、none 网络；单/双 Worker reference/observed 对照，不宣称全局 V0 等价"}
    write_json_atomic(args.output / "acceptance.json", report)
    return 0 if report["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
