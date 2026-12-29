"""固定 DeepSeek 出口的组件准入：人工文件、四个真实请求，原始证据不覆盖。"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from experiments.config import ROOT, CONFIG_ROOT, RunSpec, canonical_bytes, profile, resolve_chat_model
from experiments.model_proxy.deepseek_bridge import ENDPOINT
from experiments.model_proxy.deepseek_contract import CAMPAIGNS, software_identity, contract_identity, require_observed, CHECKS
from experiments.model_proxy.server import provider_usage
from experiments.protocol.io import write_artifact_bytes, write_json_atomic
from experiments.runtime.file_run import FileRun, read_file, put_file
from experiments.tasks.file_fixture import resolve_task


class ComponentWriter:
    def __init__(self, directory):
        self.directory, self.sequence = directory, 0
        (directory / "artifacts").mkdir()

    def artifact(self, name, raw, **_kwargs):
        path = self.directory / "artifacts" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        write_artifact_bytes(path, raw)

    def emit(self, *_args, **_kwargs):
        self.sequence += 1
        return {"event_id": f"component-{self.sequence}"}


def controlled_tests(campaign):
    modules = ["experiments.tests.test_deepseek", "experiments.tests.test_deepseek_budget", "experiments.tests.test_c53"]
    if campaign in {"round4a0", "round4a1", "round4a2", "round4a3", "round4pilot"}:
        modules.append("experiments.tests.test_round4_campaign")
    elif campaign in {"round4ba0", "round4ba1", "round4ba2", "round4ba3"}:
        modules.append("experiments.tests.test_round4b_campaign")
    elif campaign in {"fc2f1", "fc2f2"}:
        modules.append("experiments.tests.test_fc2_pilot")
    elif campaign in {"round5b0", "round5b1", "round5pilot"}:
        modules.append("experiments.tests.test_round5_campaign")
    elif campaign:
        modules.append(f"experiments.tests.test_{campaign}")
    return modules


def credential(env_file):
    if env_file:
        from scripts.smoke_api_worker import load_env
        cfg = load_env(env_file)
        return cfg["LLM_API_KEY"]
    return os.environ.get("EXPERIMENT_DEEPSEEK_API_KEY", "")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--campaign", choices=sorted(CAMPAIGNS), help="使用正式 campaign profile；仍只发送四个组件请求")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    from experiments.protocol.identity import protocol_identity
    protocol_before = protocol_identity()
    report = {"status": "BLOCKED", "endpoint": ENDPOINT, "software_sha256": software_identity(),
        "contract_sha256": contract_identity(args.campaign),
        "scope": "DeepSeek non-thinking; text/local functions; bounded buffered SSE; call/wall/input/output/cost hard budgets; provider context ceiling; cached off-peak tariff; invoice unverified",
        "checks": dict.fromkeys(sorted(CHECKS), False), "real_inference": False,
        "cost_usd": None, "tests": {}, "requests": []}
    fr = None
    try:
        tests = subprocess.run([sys.executable, "-m", "unittest", *controlled_tests(args.campaign), "-v"],
            cwd=ROOT, capture_output=True)
        write_artifact_bytes(args.output / "controlled-tests.log", tests.stdout + tests.stderr)
        report["tests"] = {"returncode": tests.returncode,
                           "log_sha256": hashlib.sha256(tests.stdout + tests.stderr).hexdigest()}
        report["checks"]["controlled_failure_tests"] = tests.returncode == 0
        if tests.returncode:
            raise RuntimeError("受控测试未通过")
        if args.campaign:
            report["observed_evidence"] = require_observed(args.campaign)
        key = credential(args.env_file)
        if not key:
            raise RuntimeError("缺少 DeepSeek 认证配置")
        os.environ["EXPERIMENT_DEEPSEEK_API_KEY"] = key
        if args.campaign:
            campaign_cfg = profile("campaigns", CAMPAIGNS[args.campaign]["config"], CONFIG_ROOT)
            model_alias, budget_alias = campaign_cfg["model"], campaign_cfg["budget"]
        else:
            model_alias, budget_alias = "deepseek-flash-c56", "c56-deepseek"
        spec = RunSpec(profile("systems", "cairn-files-deepseek-v1", CONFIG_ROOT),
            resolve_chat_model(model_alias, CONFIG_ROOT),
            resolve_task("fixture:deepseek-file"), 1,
            profile("budgets", budget_alias, CONFIG_ROOT), 42)
        report["admitted_profiles"] = {"system": spec.system, "model": spec.model, "budget": spec.budget}
        report["real_request_limit"] = 4
        scratch = args.output / "private-runtime"
        scratch.mkdir(mode=0o700)
        writer = ComponentWriter(args.output)
        fr = FileRun(spec, scratch, writer, "c55-admission-" + str(time.time_ns()), allow_real_provider=True)
        fr.component_admission = True
        fr.prepare("component")
        environment = fr.sandbox.inspect()
        report["checks"]["containers_network_none"] = all(environment[r]["network_mode"] == "none" for r in ("worker", "gateway"))
        put_file(fr.sandbox.gateway, "/tmp/c34/start.json", canonical_bytes({"remaining_seconds": 180}))
        fr.wait("state.json", 5)
        worker = fr.sandbox.worker
        worker.exec_run(["mkdir", "-p", "/tmp/c5-admission"])

        def request(name, payload):
            raw = canonical_bytes(payload)
            writer.artifact(name + "-request.json", raw)
            code = """import urllib.request,sys,pathlib
r=urllib.request.Request('http://127.0.0.1:8080/v1/chat/completions',data=sys.argv[1].encode(),headers={'Content-Type':'application/json','Authorization':'Bearer '+sys.argv[2]})
with urllib.request.urlopen(r,timeout=65) as response:
 raw=response.read(8388609); assert len(raw)<=8388608
 pathlib.Path('/tmp/c5-admission/'+sys.argv[3]).write_bytes(raw)
 print(response.status); print(response.headers.get('Content-Type',''))
"""
            result = worker.exec_run(["python3", "-c", code, raw.decode(), fr.tokens["pi-001"], name + ".bin"])
            if result.exit_code:
                raise RuntimeError("真实组件请求失败；检查私有网关日志")
            headers = result.output.decode().splitlines()
            response = read_file(worker, "/tmp/c5-admission/" + name + ".bin", limit=8 * 1024**2)
            writer.artifact(name + "-response.bin", response)
            usage = provider_usage(response, headers[1], complete=True)
            report["requests"].append({"name": name, "status": int(headers[0]), "usage": usage,
                "max_tokens": payload["max_tokens"]})
            if int(headers[0]) != 200 or not usage or usage["output_tokens"] > payload["max_tokens"]:
                raise RuntimeError("真实接口 usage/输出合同无效")
            report["real_inference"] = True
            return response

        base = {"model": "deepseek-flash"}
        raw = request("json-limit", {**base, "max_tokens": 2, "messages": [{"role": "user", "content": "List all integers from 1 to 1000, separated by commas."}]})
        report["checks"]["real_json"] = bool(json.loads(raw)["choices"])
        report["checks"]["output_limit"] = json.loads(raw)["choices"][0]["finish_reason"] == "length"
        raw = request("sse", {**base, "max_tokens": 32, "stream": True,
            "messages": [{"role": "user", "content": "Reply exactly ADMISSION_OK."}]})
        deltas = []
        for line in raw.decode().splitlines():
            if line.startswith("data: ") and line[6:] != "[DONE]":
                value = json.loads(line[6:])
                deltas.extend(c.get("delta", {}).get("content", "") for c in value.get("choices", []))
        report["checks"]["real_sse"] = b"[DONE]" in raw and "".join(deltas).strip() == "ADMISSION_OK"
        tools = [{"type": "function", "function": {"name": "read", "description": "Read a local file",
            "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}}]
        messages = [{"role": "user", "content": "Use read to read /home/kali/workspace/pyinstxtractor.py (this synthetic file contains only hex text). After the tool result, reply ONLY with the decoded hex text, without explanation."}]
        raw = request("tool", {**base, "max_tokens": 256, "messages": messages, "tools": tools,
            "tool_choice": {"type": "function", "function": {"name": "read"}}})
        message = json.loads(raw)["choices"][0]["message"]
        calls = message.get("tool_calls", [])
        if len(calls) != 1 or calls[0]["function"]["name"] != "read" or json.loads(calls[0]["function"]["arguments"]) != {"path": "/home/kali/workspace/pyinstxtractor.py"}:
            raise RuntimeError("真实工具参数未匹配人工文件")
        content = read_file(worker, "/home/kali/workspace/pyinstxtractor.py").decode()
        messages += [{k: message[k] for k in ("role", "content", "tool_calls") if k in message},
                     {"role": "tool", "tool_call_id": calls[0]["id"], "content": content}]
        raw = request("tool-result", {**base, "max_tokens": 256, "messages": messages, "tools": tools})
        result = json.loads(raw)["choices"][0]
        report["checks"]["real_tool_roundtrip"] = bool(result["message"].get("content")) and result["finish_reason"] == "stop"
        report["tool_result_semantic_match"] = "C34{fixture-answer}" in (result["message"].get("content") or "")
        report["checks"]["real_usage"] = len(report["requests"]) == 4 and all(r["usage"] for r in report["requests"])
        report["checks"]["cache_period_contract"] = all(r["usage"]["details"].get("prompt_cache_hit_tokens", -1) + r["usage"]["details"].get("prompt_cache_miss_tokens", -1) == r["usage"]["input_tokens"] for r in report["requests"])
        report["checks"]["fixed_endpoint"] = fr.bridge.attempted == 4 and all(r["endpoint"] == ENDPOINT for r in fr.bridge.records)
    except Exception as exc:
        report["error_type"] = type(exc).__name__
        report["error"] = str(exc) if isinstance(exc, RuntimeError) else "组件验收失败，见私有原始证据"
    finally:
        if fr:
            cleanup = fr.close()
            report["cleanup"] = cleanup
            egress = json.loads((args.output / "artifacts/deepseek-egress.json").read_bytes())
            report["ledger"] = egress["ledger"]
            report["cost_usd"] = egress["ledger"]["cost_usd"]
            report["checks"]["shared_input_cost_budget"] = (egress["attempted"] == egress["ledger"]["attempted"] == 4
                and not egress["ledger"]["pending"]
                and egress["ledger"]["accounted_input_tokens"] <= spec.budget["input_tokens"]
                and egress["ledger"]["accounted_output_tokens"] <= spec.budget["output_tokens"]
                and float(egress["ledger"]["accounted_cost_usd"]) <= spec.budget["cost_usd"])
            report["checks"]["cleanup"] = cleanup["passed"] and not cleanup["errors"]
        identity_current = report["software_sha256"] == software_identity()
        if isinstance(args.campaign, str) and args.campaign.startswith(("round4b", "fc2")):
            report["protocol_sha256"] = protocol_before
            identity_current = identity_current and protocol_before == protocol_identity()
        if all(report["checks"].values()) and identity_current:
            report["status"] = "PASSED"
        write_artifact_bytes(args.output / "report.json", canonical_bytes(report))
        if report["status"] == "PASSED":
            pointer = ROOT / (CAMPAIGNS[args.campaign]["pointer"] if args.campaign
                              else "configs/experiments/admissions/deepseek-c56.json")
            pointer.parent.mkdir(exist_ok=True)
            write_json_atomic(pointer, {"path": (args.output / "report.json").resolve().relative_to(ROOT).as_posix(),
                "sha256": hashlib.sha256((args.output / "report.json").read_bytes()).hexdigest()})
        print(json.dumps({"status": report["status"], "checks": report["checks"], "error": report.get("error")}, ensure_ascii=False))
    return 0 if report["status"] == "PASSED" else 2


if __name__ == "__main__":
    sys.exit(main())
