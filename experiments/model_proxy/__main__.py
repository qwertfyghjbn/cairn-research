"""独立代理入口；凭据仅从显式环境变量读取，不出现在 argv 或审计中。"""

import argparse
import json
import os
from pathlib import Path
import signal
import threading

from experiments.budget.ledger import RequestLedger
from experiments.config import resolve_chat_model
from experiments.model_proxy.audit import ProxyAudit
from experiments.model_proxy.server import ModelProxy, ProxyThread
from experiments.protocol.io import write_json_atomic


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True)
    parser.add_argument("--audit-directory", type=Path, required=True)
    parser.add_argument("--worker-tokens-env", default="EXPERIMENT_WORKER_TOKENS_JSON")
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--call-limit", type=int)
    args = parser.parse_args()
    cfg = resolve_chat_model(args.model)
    upstream_key = os.environ.pop(cfg["proxy"]["credential_env"])
    tokens = json.loads(os.environ.pop(args.worker_tokens_env))
    audit = ProxyAudit(args.audit_directory, secrets=[upstream_key, *tokens.values()])
    ledger = RequestLedger(call_limit=args.call_limit)
    proxy = ModelProxy((args.bind, args.port), upstream_url=cfg["proxy"]["upstream_url"], upstream_key=upstream_key,
                       model_id=cfg["model_id"], worker_tokens=tokens, ledger=ledger, audit=audit,
                       max_output_tokens=cfg["parameters"]["max_output_tokens"],
                       timeout_seconds=cfg["proxy"]["request_timeout_seconds"])
    stop = threading.Event()
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, lambda *_args: stop.set())
    with ProxyThread(proxy):
        write_json_atomic(args.audit_directory / "ready.json", {"port": proxy.server_address[1], "pid": os.getpid()})
        while not stop.wait(0.2):
            pass
    write_json_atomic(args.audit_directory / "ledger.json", ledger.snapshot())


if __name__ == "__main__":
    main()
