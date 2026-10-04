"""一条命令运行指定 system、task、model、workers、budget、seed。"""

import argparse
import json
from pathlib import Path
import sys

from experiments.config import CONFIG_ROOT, ROOT, ConfigError, resolve_spec


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="实验运行器；mock 与文件任务预算/评测")
    for name in ("system", "task", "model", "budget"):
        parser.add_argument(f"--{name}", required=True)
    parser.add_argument("--workers", type=int, required=True)
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--config-root", type=Path, default=CONFIG_ROOT)
    parser.add_argument("--output", type=Path, help="指定不存在的最终归档目录；活动 I/O 始终在 ext4")
    parser.add_argument("--runtime-root", type=Path, help="WSL 本地活动目录；默认 ~/cairn-runtime")
    parser.add_argument("--archive-mode", choices=("background", "deferred", "inline"), default="background",
                        help="默认独立进程归档，TRACE_FINALIZED 后返回；deferred 仅完成 trace")
    parser.add_argument("--dry-run", action="store_true", help="只解析配置；不启动进程、不创建目录")
    parser.add_argument("--allow-real-provider", action="store_true", help="显式允许通过准入的真实 API")
    args = parser.parse_args(argv)
    try:
        spec = resolve_spec(args.system, args.task, args.model, args.workers, args.budget, args.seed,
                            config_root=args.config_root)
        if args.output and args.output.exists():
            raise ConfigError("output 已存在；运行目录不能覆盖或续写")
        if args.dry_run:
            file_task = spec.task.get("kind") == "files"
            value = {"spec": spec.to_dict(), "task_hash": spec.task_hash,
                     "dispatch_preview": spec.dispatch_config("http://127.0.0.1:<运行时端口>", Path("<run>/_runtime/workspaces")),
                     "requirements": (["Linux/WSL Docker、已缓存的冻结 Worker 镜像",
                                      "真实凭据只保留在研究侧进程内存" if spec.system.get("network_policy") == "deepseek-ipc-v1" else "模型代理凭据只保留在 gateway"] if file_task else
                                      ["实际运行使用 Linux/WSL + 已有 Cairn Python 环境", "PATH 上存在 python3"]),
                     "limitations": ((["固定 DeepSeek 推理出口；容器无网络；缓冲 SSE", "输入/费用硬预算启用；未知 usage 保留全额预留；账单费用未核对"] if spec.system.get("network_policy") == "deepseek-ipc-v1" else
                                      ["C5-1+C5-2 全离线；只允许人工文件与本地假 Provider", "真实推理待 C5-3，--allow-real-provider 不能绕过"] if "network_policy" in spec.system else
                                      ["C3+C4 已接通；真实 API 需要 --allow-real-provider"]) +
                                      (["当前软件身份的受限单/双 Worker 观测对照已通过；非全局 V0 等价", "不保证 provider seed"]
                                       if spec.model.get("metering", {}).get("price_table") in ("deepseek-20261004-round1", "deepseek-stable") else
                                       ["尚未验收当前软件身份的 V0 observed 等价性", "不保证 provider seed"]) if file_task else
                                     ["人工 mock fixture，不代表真实能力", "seed 固定 Dispatcher 随机源，不能保证并发和 mock 子进程逐次复现"]),
                     "output": str(args.output) if args.output else str(ROOT / "runs" / "<new-run-id>")}
            print(json.dumps(value, ensure_ascii=False, indent=2))
            return 0
        from experiments.runner import run
        summary = run(spec, args.output, allow_real_provider=args.allow_real_provider, runtime_root=args.runtime_root, archive_mode=args.archive_mode)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 3 if not summary["protocol_valid"] else 2 if summary["status"] == "RUNTIME_INVALID" else 0
    except (ConfigError, FileExistsError, RuntimeError, ImportError, OSError) as exc:
        print(f"运行器错误：{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
