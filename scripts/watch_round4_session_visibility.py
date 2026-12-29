"""在 pilot 的 worker 容器还活着时，记录 session 文件在进程结束后是否仍在。

不读取 transcript 正文。只记录路径、大小和 SHA-256。
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "smoke-results" / "20261007-round4-recovery" / "pilot-visibility"
INVENTORY = r"""
set -eu
echo '---files---'
if [ -d /tmp/cairn-pi ]; then
  find /tmp/cairn-pi -type f -print
else
  echo 'NO_TREE'
fi
echo '---sha---'
if [ -d /tmp/cairn-pi ]; then
  find /tmp/cairn-pi -type f -exec sha256sum {} +
fi
echo '---agents---'
found=0
for envf in /proc/[0-9]*/environ; do
  if tr '\0' '\n' < "$envf" | grep -q '^PI_CODING_AGENT_DIR='; then
    found=1
    echo "$envf"
    tr '\0' '\n' < "$envf" | grep '^PI_CODING_AGENT_DIR='
  fi
done
if [ "$found" -eq 0 ]; then
  echo 'NO_PI'
fi
echo '---journal---'
if [ -f /home/kali/workspace/.cairn/journal.jsonl ]; then
  echo PRESENT
else
  echo ABSENT
fi
"""


def code_scan() -> dict:
    pi = (ROOT / "cairn/src/cairn/dispatcher/workers/adapters/pi.py").read_text(encoding="utf-8")
    recovery = ROOT / "cairn/src/cairn/dispatcher/recovery"
    hits = []
    for path in sorted(recovery.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        if "cairn-pi" in text or ("unlink" in text and "session" in text):
            hits.append(path.relative_to(ROOT).as_posix())
    return {
        "recovery_mentions_session_deletion": hits,
        "session_dir_expression_present": 'PurePosixPath("/tmp/cairn-pi")' in pi and '"sessions"' in pi,
    }


def parse_inventory(text: str) -> dict:
    files, sha, agents, mode = [], {}, [], "files"
    journal = None
    for line in text.splitlines():
        if line == "---files---":
            mode = "files"
            continue
        if line == "---sha---":
            mode = "sha"
            continue
        if line == "---agents---":
            mode = "agents"
            continue
        if line == "---journal---":
            mode = "journal"
            continue
        if mode == "files" and line.startswith("/tmp/cairn-pi/"):
            files.append(line)
        elif mode == "sha" and line:
            digest, path = line.split(None, 1)
            sha[path] = digest
        elif mode == "agents" and line.startswith("PI_CODING_AGENT_DIR="):
            agents.append(line.split("=", 1)[1])
        elif mode == "journal" and line in {"PRESENT", "ABSENT"}:
            journal = line
    return {"files": files, "sha256": sha, "live_agent_dirs": agents, "journal": journal}


def worker_of(path: str) -> str:
    parts = path.split("/")
    # /tmp/cairn-pi/<worker>/sessions/...
    return parts[3] if len(parts) > 3 else ""


def conclude(samples: list[dict]) -> dict:
    survived = []
    for sample in samples:
        for path, digest in sample["sha256"].items():
            if "/sessions/" not in path:
                continue
            worker = worker_of(path)
            agent = f"/tmp/cairn-pi/{worker}"
            if agent not in sample["live_agent_dirs"]:
                continue
            for later in samples:
                if later["at"] <= sample["at"]:
                    continue
                if later["container_id"] != sample["container_id"]:
                    continue
                if agent in later["live_agent_dirs"]:
                    continue
                if later["sha256"].get(path) == digest:
                    survived.append({"path": path, "sha256": digest, "worker": worker,
                                     "seen_live_at": sample["at"], "still_present_at": later["at"]})
                    break
    kept_across_new_file = []
    by_container = {}
    for sample in samples:
        by_container.setdefault(sample["container_id"], []).append(sample)
    for rows in by_container.values():
        seen = {}
        for sample in rows:
            for path, digest in sample["sha256"].items():
                if "/sessions/" not in path:
                    continue
                previous = seen.get(path)
                if previous and previous != digest:
                    seen[path] = digest
                elif path not in seen:
                    seen[path] = digest
            for path, digest in list(seen.items()):
                siblings = [other for other in sample["sha256"] if other != path and worker_of(other) == worker_of(path)
                            and "/sessions/" in other]
                if siblings and sample["sha256"].get(path) == digest:
                    kept_across_new_file.append({"path": path, "sha256": digest, "siblings": siblings})
    journals = {row["journal"] for row in samples}
    if not samples:
        status = "NO_CONTAINER"
    elif survived:
        status = "OLD_TRANSCRIPT_REMAINED"
    else:
        status = "NO_SESSION_DEATH_OBSERVED"
    return {
        "kept_when_a_later_session_file_exists": kept_across_new_file,
        "journal_states": sorted(journals),
        "status": status,
        "survived_process_exit": survived,
    }


def main() -> int:
    import docker

    OUTPUT.mkdir(parents=True, exist_ok=True)
    client = docker.from_env(timeout=5)
    started = time.time()
    deadline = started + 45 * 60
    samples = []
    container_ids = set()
    log_path = OUTPUT / "samples.jsonl"
    while time.time() < deadline:
        containers = []
        for container in client.containers.list():
            labels = container.labels or {}
            if labels.get("cairn.experiment.component") != "c2" or not container.name.endswith("-worker"):
                continue
            created = container.attrs.get("Created")
            containers.append(container)
        if container_ids and not containers:
            break
        for container in containers:
            container_ids.add(container.id)
            result = container.exec_run(["/bin/sh", "-lc", INVENTORY])
            text = result.output.decode("utf-8", "replace")
            parsed = parse_inventory(text)
            sample = {"at": time.time(), "container_id": container.id, "container_name": container.name,
                      "exit_code": result.exit_code, **parsed}
            previous = samples[-1] if samples else None
            changed = previous is None or previous["sha256"] != sample["sha256"] or previous["live_agent_dirs"] != sample["live_agent_dirs"]
            if changed:
                samples.append(sample)
                with log_path.open("a", encoding="utf-8", newline="\n") as handle:
                    handle.write(json.dumps(sample, ensure_ascii=False, sort_keys=True) + "\n")
        time.sleep(15)
    report = {
        "code_scan": code_scan(),
        "conclusion": conclude(samples),
        "kind": "round4-session-visibility-v1",
        "sample_count": len(samples),
        "scope": "pilot worker 容器存续期间。不保存 transcript 正文。",
    }
    payload = (json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
    report_path = OUTPUT / "report.json"
    report_path.write_bytes(payload)
    print(json.dumps({"status": report["conclusion"]["status"], "samples": len(samples),
                      "sha256": hashlib.sha256(payload).hexdigest()}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
