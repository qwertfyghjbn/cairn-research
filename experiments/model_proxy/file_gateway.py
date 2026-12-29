"""文件 run 的私有网关控制面；控制文件不暴露给 Worker。"""

from contextlib import ExitStack
import json
import os
from pathlib import Path
import time

from experiments.budget.ledger import RequestLedger
from experiments.budget.pricing import price_for
from experiments.model_proxy.audit import ProxyAudit
from experiments.model_proxy.fixture import FixtureProvider, FixtureThread
from experiments.model_proxy.server import ModelProxy, UnixModelProxy, ProxyThread
from experiments.protocol.io import write_json_atomic


def main():
    cfg = json.loads(os.environ.pop("EXPERIMENT_GATEWAY_CONFIG_JSON"))
    directory = Path("/tmp/c34")
    model, budget = cfg["model"], cfg["budget"]
    metering = model.get("metering", {})
    price = price_for(metering["resolved_price_table"]) if metering.get("resolved_price_table") else None
    ledger = RequestLedger(call_limit=budget["llm_calls"], input_limit=budget["input_tokens"],
        output_limit=budget["output_tokens"], cost_limit=budget["cost_usd"],
        input_upper_bound=metering.get("input_token_upper_bound"),
        output_limit_enforced=metering.get("output_limit_enforced", False), price=price,
        settlement_reserve_per_worker=cfg.get("settlement_reserve_per_worker", 0),
        settlement_workers=cfg.get("settlement_workers", tuple(cfg["worker_tokens"])))
    audit = ProxyAudit(directory / "audit", secrets=[cfg["upstream_key"], *cfg["worker_tokens"].values()])
    lease_seq, lease_at = None, time.monotonic()

    def lease_expired():
        nonlocal lease_seq, lease_at
        if not cfg.get("supervisor_lease_seconds"):
            return False
        try:
            sequence = json.loads((directory / "lease.json").read_bytes())["sequence"]
            if type(sequence) is not int or (lease_seq is not None and sequence < lease_seq):
                return True
            if sequence != lease_seq:
                lease_seq, lease_at = sequence, time.monotonic()
        except Exception:
            return True
        return time.monotonic() - lease_at > cfg["supervisor_lease_seconds"]
    with ExitStack() as stack:
        upstream = model["proxy"]["upstream_url"]
        fixture = model["provider"] == "local-fixture"
        if fixture:
            provider = stack.enter_context(FixtureThread(FixtureProvider(key=cfg["upstream_key"], mode=cfg["fixture_mode"])))
            upstream = f"http://127.0.0.1:{provider.server_port}/v1/chat/completions"
        offline = "proxy_socket" in cfg
        cloud = cfg.get("restricted_deepseek") is True
        if cloud:
            from experiments.model_proxy.deepseek_bridge import ENDPOINT, MODEL, PORT
            if not offline or model["provider"] != "deepseek" or model["model_id"] != MODEL or upstream != ENDPOINT:
                raise ValueError("受限 DeepSeek 网关合同变化")
            upstream = f"http://127.0.0.1:{PORT}/v1/chat/completions"
        if offline and not fixture and not cloud:
            raise ValueError("离线 admission 禁止真实 Provider")
        proxy_class = UnixModelProxy if offline else ModelProxy
        address = cfg["proxy_socket"] if offline else (cfg["internal_ip"], 8080)
        proxy = proxy_class(address, upstream_url=upstream,
            upstream_key=cfg["upstream_key"], model_id=model["model_id"], worker_tokens=cfg["worker_tokens"],
            ledger=ledger, audit=audit, max_output_tokens=model["parameters"]["max_output_tokens"],
            timeout_seconds=model["proxy"]["request_timeout_seconds"], allow_loopback_http=fixture or cloud,
            offline_policy=offline, require_usage=cloud, cancel_on_exhaustion=cloud,
            input_counter=(lambda raw, maximum: __import__("experiments.model_proxy.deepseek_bridge", fromlist=["input_bound"]).input_bound(raw, maximum)) if cloud else None)
        if offline:
            os.chmod(cfg["proxy_socket"], 0o600)
        stack.enter_context(ProxyThread(proxy))
        write_json_atomic(directory / "ready.json", {"ready": True, **({"fixture_port": provider.server_port} if fixture else {})})
        while not (directory / "start.json").exists():
            if (directory / "stop").exists() or lease_expired():
                proxy.cancel_all("supervisor_lease_lost")
                break
            time.sleep(0.02)
        if (directory / "start.json").exists():
            remaining = json.loads((directory / "start.json").read_bytes())["remaining_seconds"]
            # 不跨 Docker VM/宿主比较 monotonic 原点。
            ledger.deadline_ns = time.monotonic_ns() + int(remaining * 1e9)
        while not (directory / "stop").exists():
            write_json_atomic(directory / "state.json", {"ledger": ledger.snapshot(), "audit_failed": audit.failed})
            if ledger.deadline_ns is not None and time.monotonic_ns() >= ledger.deadline_ns:
                proxy.cancel_all("wall_clock_seconds")
            if lease_expired():
                proxy.cancel_all("supervisor_lease_lost")
                break
            time.sleep(0.02)
        proxy.cancel_all("run_stopped")
    write_json_atomic(directory / "state.json", {"ledger": ledger.snapshot(), "audit_failed": audit.failed})
    write_json_atomic(directory / "finished.json", {"finished": True})


if __name__ == "__main__":
    main()
