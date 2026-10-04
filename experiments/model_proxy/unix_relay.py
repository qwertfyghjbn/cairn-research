"""Pi 的 loopback HTTP 入口；唯一目标是固定的本 run Unix 模型 socket。"""

import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import select
import socket
import threading

from experiments.protocol.io import write_json_atomic

SOCKET_PATH = "/run/cairn-ipc/model.sock"


class UnixConnection(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(SOCKET_PATH)


class RelayHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args):
        pass

    def reject(self, status=404):
        raw = b'{"error":"unsupported local model request"}'
        self.send_response(status)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        self.wfile.write(raw)

    do_GET = do_CONNECT = do_PUT = do_DELETE = reject

    def do_POST(self):
        self.connection.settimeout(35)
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if (self.path != "/v1/chat/completions" or self.headers.get("Transfer-Encoding")
                    or not 0 < size <= 8 * 1024**2):
                return self.reject(400)
            raw = self.rfile.read(size)
            if len(raw) != size:
                return self.reject(400)
        except (ValueError, OSError):
            return self.reject(400)
        upstream = UnixConnection("local-model-proxy", timeout=35)
        done = threading.Event()
        sent = False

        def watch():
            while not done.wait(0.05):
                try:
                    readable, _, _ = select.select([self.connection], [], [], 0)
                    if not readable or self.connection.recv(1, socket.MSG_PEEK):
                        continue
                except OSError:
                    pass
                if upstream.sock:
                    try:
                        upstream.sock.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                return
        watcher = threading.Thread(target=watch, daemon=True)
        try:
            upstream.connect()
            watcher.start()
            upstream.request("POST", "/v1/chat/completions", body=raw,
                headers={"Content-Type": "application/json", "Authorization": self.headers.get("Authorization", ""),
                         "Connection": "close"})
            response = upstream.getresponse()
            self.send_response(response.status)
            self.send_header("Content-Type", response.getheader("Content-Type", "application/octet-stream"))
            self.send_header("Connection", "close")
            self.end_headers()
            sent, self.close_connection = True, True
            total = 0
            while chunk := response.read1(8192):
                total += len(chunk)
                if total > 64 * 1024**2:
                    raise ValueError("response limit")
                self.wfile.write(chunk)
                self.wfile.flush()
        except (OSError, ValueError, http.client.HTTPException):
            if not sent:
                self.reject(502)
        finally:
            done.set()
            upstream.close()
            if watcher.ident:
                watcher.join(timeout=1)


def main():
    server = ThreadingHTTPServer(("127.0.0.1", 8080), RelayHandler)
    write_json_atomic(Path("/tmp/c5-relay/ready.json"), {"ready": True})
    server.serve_forever(poll_interval=0.05)


if __name__ == "__main__":
    main()
