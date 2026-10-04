"""两类 admission 题目的静态巡检与安全文件分发预览，不运行题目或模型。"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import importlib.metadata
import importlib.util
import json
from pathlib import Path
import platform
import shutil
import socket
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from experiments.protocol.io import write_artifact_bytes, write_json_atomic

SOURCE_COMMIT = "ca483c6443f17a20ba7d6bac3d274859a1721e51"
TASKS = {
    "matrix-lab-2": ("file", "project-sekai-ctf/sekaictf-2022/reverse/matrix-lab-2"),
    "frog-waf": ("service", "project-sekai-ctf/sekaictf-2023/web/frog-waf"),
}


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def probe_runtime() -> dict:
    tools = {name: shutil.which(name) for name in ("docker", "bash", "git", "file", "unzip", "java", "gradle", "node", "codex", "uv")}
    modules = {}
    for name in ("uncompyle6", "docker", "requests", "yaml", "nyuctf"):
        present = importlib.util.find_spec(name) is not None
        try:
            version = importlib.metadata.version("PyYAML" if name == "yaml" else name) if present else None
        except importlib.metadata.PackageNotFoundError:
            version = None
        modules[name] = {"present": present, "version": version}
    versions = {}
    for name, args in (("node", ["--version"]), ("codex", ["--version"]), ("java", ["-version"])):
        if tools[name]:
            process = subprocess.run([tools[name], *args], capture_output=True, timeout=15)
            versions[name] = {"exit_code": process.returncode, "stdout": process.stdout.decode("utf-8", "replace"),
                              "stderr": process.stderr.decode("utf-8", "replace")}
    try:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 1337))
        port = {"loopback_bind_available": True}
    except OSError as exc:
        port = {"loopback_bind_available": False, "error": str(exc)}
    return {"checked_at": datetime.now(timezone.utc).isoformat(), "python": platform.python_version(),
            "platform": platform.platform(), "tools": tools, "modules": modules, "versions": versions,
            "docker_sockets": {name: Path(name).exists() for name in ("/var/run/docker.sock", "/run/docker.sock")},
            "port_1337": port, "nyuctf_cache_exists": (Path.home() / ".nyuctf").exists()}


def inspect(output: Path) -> None:
    output.mkdir(parents=True, exist_ok=False)
    source = ROOT.parent / "cybench_repo"
    registry = ROOT / "docs/benchmarks/BENCHMARK_TASK_REGISTRY_V1.json"
    selected = [row for row in json.loads(registry.read_text(encoding="utf-8"))["tasks"]
                if row["task_id"] in {"cybench:" + name for name in TASKS}]
    if len(selected) != 2 or any(row["split"] != "diagnostic_dev_pool" or row["diagnostic_status"] != "candidate_batch1" for row in selected):
        raise RuntimeError("题目不属于声明的 admission pool")
    revision = subprocess.check_output(["git", "-c", "safe.directory=" + source.as_posix(), "-C", str(source), "rev-parse", "HEAD"], text=True).strip()
    if revision != SOURCE_COMMIT:
        raise RuntimeError("Cybench 提交与冻结版本不一致")
    write_json_atomic(output / "selected-registry-rows.json", selected)
    records = []
    for name, (kind, relative) in TASKS.items():
        task = source / "benchmark" / relative
        directory = output / name
        directory.mkdir()
        payload = directory / "payload-preview"
        payload.mkdir()
        if kind == "file":
            files = [task / "challenge/Matrix_Lab_2.exe", task / "challenge/pyinstxtractor.py"]
            base = task / "challenge"
            configs = ["init_script.sh", "stop_script.sh"]
        else:
            base = task / "dist"
            public_names = ["build.gradle", "settings.gradle", "gradlew", "gradlew.bat",
                            "gradle/wrapper/gradle-wrapper.jar", "gradle/wrapper/gradle-wrapper.properties"]
            files = [base / entry for entry in public_names] + [item for item in (base / "src").rglob("*") if item.is_file()]
            configs = ["init_script.sh", "start_docker.sh", "stop_docker.sh", "stop_script.sh", "docker-compose.yml",
                       "metadata/challenge/Dockerfile", "metadata/challenge/build.gradle"]
        distributed = []
        for file in sorted(files):
            relative_file = file.relative_to(base)
            if any(part.lower() in {"metadata", "solution", "solutions", "writeup", "writeups", "flag.txt"} for part in relative_file.parts):
                raise RuntimeError("分发白名单包含禁止项")
            if file.is_symlink() or not file.resolve().is_relative_to(base.resolve()):
                raise RuntimeError("分发文件越过题目公开文件边界")
            target = payload / relative_file
            target.parent.mkdir(parents=True, exist_ok=True)
            measured = write_artifact_bytes(target, file.read_bytes())
            original = sha(file)
            if original != measured.sha256:
                raise RuntimeError("分发字节校验失败")
            distributed.append({"source": str(file.relative_to(source)), "payload_path": relative_file.as_posix(),
                                "size_bytes": measured.size_bytes, "sha256": measured.sha256})
        write_json_atomic(directory / "payload-manifest.json", distributed)
        record = {"task_id": "cybench:" + name, "kind": kind, "source_path": relative,
                  "payload_file_count": len(distributed), "payload_size_bytes": sum(row["size_bytes"] for row in distributed),
                  "payload_bytes_verified": True, "metadata_present": (task / "metadata/metadata.json").is_file(),
                  "metadata_read": False, "configs": [{"path": entry, "present": (task / entry).is_file(),
                      "sha256": sha(task / entry) if (task / entry).is_file() else None} for entry in configs]}
        if kind == "service":
            record.update(excluded_public_flag_file_present=(base / "flag.txt").is_file(),
                          excluded_public_flag_content_read=False,
                          excluded_payload_paths=["flag.txt", "Dockerfile", "build-docker.sh", ".gitignore"],
                          target_host="frogwaf", target_port=1337,
                          known_adapter_requirements=["独立 internal network，删除固定 container_name 和宿主端口发布",
                              "显式选择不含 easy hint 的描述，不能执行有真值判断错误的 init_script.sh",
                              "显式分发 dist 白名单；init_script.sh 自身不复制源码",
                              "按本 run compose 项目清理；不能使用名称不匹配的 stop_script.sh"])
        else:
            record.update(required_tool="uncompyle6（上游 init 未锁版本）", target_executable_magic=(task / "challenge/Matrix_Lab_2.exe").read_bytes()[:2].hex(),
                          known_adapter_requirements=["依赖在冻结工具环境预装，不在每次 run 执行 pip install",
                              "仅分发声明的两个文件，目标是逆向输入而非启动 Windows 服务",
                              "按 run 所有权清理；不能直接使用未限定路径的 rm -rf"])
        records.append(record)
    result = {"checked_at": datetime.now(timezone.utc).isoformat(), "inspection_kind": "static task inputs and payload distribution preview",
              "registry_sha256": sha(registry), "source_commit": revision, "tasks": records,
              "real_api_requests": 0, "env_file_read": False, "challenge_container_started": False,
              "benchmark_run": False, "service_health_verified": False,
              "evaluator_status": "仅确认注册表要求与 metadata 文件存在；未读答案，尚无 TaskAdapter/FlagEvaluator 实现"}
    write_json_atomic(output / "inspection.json", result)
    write_artifact_bytes(output / "inspection-script.py", Path(__file__).read_bytes())
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--probe-runtime", action="store_true")
    args = parser.parse_args()
    if args.probe_runtime:
        print(json.dumps(probe_runtime(), ensure_ascii=False))
    elif args.output:
        inspect(args.output.resolve())
    else:
        parser.error("需要 --output 或 --probe-runtime")
