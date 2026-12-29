"""独立子进程入口；保持 Cairn 原有 Server 和 Dispatcher 实现。"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import random
import signal
import socket

from experiments.protocol.io import write_json_atomic


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("role", choices=("server", "dispatcher"))
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--owner-pid", type=int)
    args = parser.parse_args()
    if args.owner_pid:
        import ctypes
        if ctypes.CDLL(None).prctl(1, signal.SIGTERM, 0, 0, 0) != 0 or os.getppid() != args.owner_pid:
            raise RuntimeError("supervisor 身份变化；拒绝启动孤儿服务")
    if args.role == "server":
        import uvicorn
        from cairn.server import db
        db.configure(args.directory / "cairn.db")
        from cairn.server.app import app
        with socket.socket() as bound:
            bound.bind(("127.0.0.1", 0))
            bound.listen(128)
            write_json_atomic(args.directory / "server-ready.json", {"port": bound.getsockname()[1], "pid": os.getpid()})
            uvicorn.run(app, fd=bound.fileno(), log_level="warning", access_log=False)
    else:
        from cairn.dispatcher.logging import configure_logging
        from cairn.dispatcher.scheduler.loop import DispatcherLoop
        from experiments.recording.observer import ObservedBackend, TraceSink, observed_client
        config = json.loads((args.directory / "dispatch.json").read_bytes())
        secrets = [worker["env"]["PI_API_KEY"] for worker in config["workers"] if "PI_API_KEY" in worker["env"]]
        sink = TraceSink(args.directory / "observations.jsonl", secrets=secrets)
        random.seed(args.seed)
        sink.emit("dispatcher_seed", seed=args.seed,
                  state_sha256=hashlib.sha256(repr(random.getstate()).encode()).hexdigest())
        configure_logging("INFO")
        loop = DispatcherLoop(args.directory / "dispatch.json")
        if (args.directory / "file-runtime.json").exists():
            from experiments.runtime.owned_backend import OwnedContainerManager
            from experiments.runtime.pi_budget import BudgetPiDriver
            from cairn.dispatcher.workers.registry import DRIVERS
            DRIVERS["pi"] = BudgetPiDriver()
            loop.container_manager.close()
            loop.container_manager = OwnedContainerManager(loop.config.container,
                json.loads((args.directory / "file-runtime.json").read_bytes()),
                execution_trace=args.directory / "driver-commands.jsonl", secrets=secrets)
        if os.environ.get("EXPERIMENT_REFERENCE_UNOBSERVED") != "1":
            loop.client = observed_client(loop.client, sink)
            loop.container_manager = ObservedBackend(loop.container_manager, sink)
        write_json_atomic(args.directory / "dispatcher-ready.json", {"pid": os.getpid()})
        recovery = loop.config.runtime.recovery
        if recovery is not None:
            receipt_path = args.directory / "kill-receipt.json"

            def write_receipt(payload: dict) -> None:
                write_json_atomic(receipt_path, payload)

            recovery.bind_receipt(write_receipt)

        ledger = loop.config.runtime.hypothesis_ledger
        if ledger is not None:
            # round5 B1 台账观测：dispatcher 进程内的注入/推送增量落 run 目录，
            # 由 runner 汇总进 manifest（接收/使用两层证据）。
            observations_path = args.directory / "ledger-observations.jsonl"

            def write_observation(event: dict) -> None:
                import json as _json
                with observations_path.open("a", encoding="utf-8") as handle:
                    handle.write(_json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")
                    handle.flush()
                    os.fsync(handle.fileno())

            ledger.bind_observer(write_observation)

        def interrupt(_signum, _frame):
            raise KeyboardInterrupt

        signal.signal(signal.SIGTERM, interrupt)
        try:
            loop.run()
        except KeyboardInterrupt:
            pass
        finally:
            if recovery is not None:
                recovery.publish_receipt()
            sink.close()


if __name__ == "__main__":
    main()
