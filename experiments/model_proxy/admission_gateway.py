"""C1+C2 容器验收专用网关：只有本地假 Provider，不使用真实凭据。"""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import threading
import time

from experiments.budget.ledger import RequestLedger
from experiments.model_proxy.audit import ProxyAudit
from experiments.model_proxy.fixture import FixtureThread
from experiments.model_proxy.server import ModelProxy, ProxyThread
from experiments.protocol.io import write_json_atomic


class ProbeHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--internal-ip", required=True)
    parser.add_argument("--egress-ip", required=True)
    args = parser.parse_args()
    directory = Path("/tmp/c12")
    ledger = RequestLedger(call_limit=10)
    audit = ProxyAudit(directory / "audit", secrets=["fixture-upstream-key", "c12-worker-token"])
    probe = ThreadingHTTPServer((args.egress_ip, 8182), ProbeHandler)
    probe_thread = threading.Thread(target=probe.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    probe_thread.start()
    try:
        with FixtureThread() as provider:
            proxy = ModelProxy((args.internal_ip, 8080), upstream_url=f"http://127.0.0.1:{provider.server_port}/v1/chat/completions",
                               upstream_key=provider.key, model_id="fixture-model", worker_tokens={"pi-001": "c12-worker-token"},
                               ledger=ledger, audit=audit, max_output_tokens=65536, timeout_seconds=10,
                               allow_loopback_http=True)
            with ProxyThread(proxy):
                write_json_atomic(directory / "ready.json", {"proxy_port": 8080, "external_probe_port": 8182})
                while not (directory / "stop").exists():
                    time.sleep(0.05)
            write_json_atomic(directory / "ledger.json", ledger.snapshot())
            write_json_atomic(directory / "provider-requests.json", [
                {"authorized": row["authorized"], "path": row["path"]} for row in provider.requests])
    finally:
        probe.shutdown()
        probe.server_close()


if __name__ == "__main__":
    main()
