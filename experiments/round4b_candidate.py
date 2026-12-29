"""Round4b 软件冻结。清单保存身份函数的全部输入，不生成 observed。"""

from __future__ import annotations

import base64
import hashlib
import subprocess

from experiments.config import ROOT, canonical_bytes
from experiments.model_proxy.deepseek_contract import FILES, software_identity
from experiments.protocol.identity import protocol_identity, schema_paths
from cairn.dispatcher.recovery.round4b_kill import LABEL, LENGTHS, SEEDS, planned_k

KIND = "round4b-candidate-software-tree"
RECORD = "docs/experiments/round4b_candidate_tree.json"
MANIFEST_KIND = "round4b-campaign-software-manifest"
MANIFEST = "docs/experiments/round4b_software_manifest.json"

# 这些文件曾改过费用结算。candidate 要求它们与基线 commit 一致。
EXCLUDED = (
    "experiments/budget/pricing.py",
    "experiments/tests/test_deepseek_budget.py",
)

MEMBER_ROLES = {
    "cairn/src/cairn/dispatcher/contracts.py": "fact-commit-contract",
    "cairn/src/cairn/dispatcher/output_parser.py": "fact-commit-contract",
    "cairn/src/cairn/dispatcher/prompts/round4-fact/bootstrap.md": "fact-commit-contract",
    "cairn/src/cairn/dispatcher/prompts/round4-fact/explore.md": "fact-commit-contract",
    "cairn/src/cairn/dispatcher/prompts/round4-fact/reason.md": "fact-commit-contract",
    "cairn/src/cairn/dispatcher/recovery/kill_plan.py": "recovery-runtime",
    "cairn/src/cairn/dispatcher/recovery/round4b_kill.py": "round4b-kill-policy",
    "cairn/src/cairn/dispatcher/recovery/session_visibility.py": "recovery-runtime",
    "cairn/src/cairn/dispatcher/recovery/settings.py": "round4b-kill-dispatch",
    "cairn/src/cairn/dispatcher/recovery/watch.py": "recovery-runtime",
    "cairn/src/cairn/dispatcher/tasks/bootstrap.py": "recovery-runtime",
    "cairn/src/cairn/dispatcher/tasks/common.py": "recovery-runtime",
    "cairn/src/cairn/dispatcher/tasks/reason.py": "recovery-runtime",
    "experiments/c54_observed.py": "round4b-freeze-gate",
    "experiments/deepseek_admission.py": "round4-baseline-carried",
    "experiments/model_proxy/deepseek_contract.py": "round4-baseline-carried",
    "experiments/protocol/identity.py": "protocol-identity",
    "experiments/round4.py": "round4-baseline-carried",
    "experiments/round4b.py": "round4b-campaign",
    "experiments/round4b_candidate.py": "candidate-gate",
    "experiments/runner.py": "recovery-runtime",
    "experiments/runtime/entry.py": "recovery-runtime",
    "experiments/tests/test_kill_policy_protocol.py": "protocol-audit",
    "experiments/tests/test_round4_campaign.py": "round4-baseline-carried",
    "experiments/tests/test_round4b_campaign.py": "round4b-campaign",
    "experiments/tests/test_round4b_candidate.py": "candidate-gate",
}

OUTSIDE_ROLES = {
    "cairn/tests/test_contracts_and_drivers.py": "unit-tests-outside-identity",
    "cairn/tests/test_recovery.py": "unit-tests-outside-identity",
    "cairn/tests/test_s43_replay.py": "round4-baseline-carried",
    "configs/experiments/admissions/deepseek-round4-a0.json": "round4-campaign-pin",
    "configs/experiments/admissions/deepseek-round4-a1.json": "round4-campaign-pin",
    "configs/experiments/admissions/deepseek-round4-a2.json": "round4-campaign-pin",
    "configs/experiments/admissions/deepseek-round4-a3.json": "round4-campaign-pin",
    "configs/experiments/admissions/deepseek-round4-pilot.json": "round4-pilot-scaffold",
    "configs/experiments/admissions/deepseek-round4b-a0.json": "round4b-admission-pointer",
    "configs/experiments/admissions/deepseek-round4b-a1.json": "round4b-admission-pointer",
    "configs/experiments/admissions/deepseek-round4b-a2.json": "round4b-admission-pointer",
    "configs/experiments/admissions/deepseek-round4b-a3.json": "round4b-admission-pointer",
    "configs/experiments/campaigns/round4-a0-pilot.json": "round4-pilot-scaffold",
    "configs/experiments/campaigns/round4b-a0-recovery.json": "round4b-campaign",
    "configs/experiments/campaigns/round4b-a1-recovery.json": "round4b-campaign",
    "configs/experiments/campaigns/round4b-a2-recovery.json": "round4b-campaign",
    "configs/experiments/campaigns/round4b-a3-recovery.json": "round4b-campaign",
    "configs/experiments/campaigns/round4-a0-recovery.json": "round4-campaign-pin",
    "configs/experiments/campaigns/round4-a1-recovery.json": "round4-campaign-pin",
    "configs/experiments/campaigns/round4-a2-recovery.json": "round4-campaign-pin",
    "configs/experiments/campaigns/round4-a3-recovery.json": "round4-campaign-pin",
    "configs/experiments/heldout/round4-execution-order.json": "round4-pilot-scaffold",
    "configs/experiments/heldout/round4-kill-plan.json": "round4-campaign-pin",
    "configs/experiments/heldout/round4b-execution-order.json": "round4b-campaign",
    "configs/experiments/heldout/round4b-kill-plan.json": "round4b-campaign",
    "configs/experiments/models/deepseek-flash-round4-pilot.json": "round4-pilot-scaffold",
    "configs/experiments/models/deepseek-flash-round4b-a0.json": "round4b-campaign",
    "configs/experiments/models/deepseek-flash-round4b-a1.json": "round4b-campaign",
    "configs/experiments/models/deepseek-flash-round4b-a2.json": "round4b-campaign",
    "configs/experiments/models/deepseek-flash-round4b-a3.json": "round4b-campaign",
    "configs/experiments/prices/deepseek-stable-round4-pilot.json": "round4-pilot-scaffold",
    "configs/experiments/prices/deepseek-stable-round4b-a0.json": "round4b-campaign",
    "configs/experiments/prices/deepseek-stable-round4b-a1.json": "round4b-campaign",
    "configs/experiments/prices/deepseek-stable-round4b-a2.json": "round4b-campaign",
    "configs/experiments/prices/deepseek-stable-round4b-a3.json": "round4b-campaign",
    "docs/experiments/ROUND4B_CANDIDATE_TREE.md": "research-record",
    "docs/experiments/ROUND4B_PREFLIGHT_FAILURE.md": "research-record",
    "docs/experiments/ROUND4B_SOFTWARE_FREEZE.md": "research-record",
    "docs/experiments/ROUND4_PROVENANCE_AUDIT.md": "research-record",
    "docs/experiments/ROUND4_RECOVERY_DESIGN.md": "round4-preregistration-edit",
    "docs/experiments/ROUND4_SUCCESSOR_RECOVERY_PLAN.md": "research-record",
    "docs/experiments/round4_provenance_gap.json": "research-record",
    "docs/experiments/round4b_candidate_tree.json": "research-record",
    "docs/experiments/round4b_software_manifest.json": "research-record",
    "schemas/run-v2/run-manifest.schema.json": "protocol-schema",
    "scripts/gen_kill_plan.py": "round4-baseline-carried",
    "scripts/watch_round4_session_visibility.py": "round4-baseline-carried",
}


def identity_paths() -> set[str]:
    names = set(FILES)
    for folder in (ROOT / "experiments", ROOT / "cairn/src"):
        names.update(
            path.relative_to(ROOT).as_posix()
            for path in folder.rglob("*")
            if path.is_file() and path.suffix in {".py", ".md"}
        )
    names.update(("cairn/pyproject.toml", "cairn/uv.lock", "scripts/verify_round1_readiness.py"))
    return names


def tracked_dirty_paths() -> set[str]:
    return _name_set(_git("diff", "--name-only", "HEAD"))


def untracked_paths() -> set[str]:
    return _name_set(_git("ls-files", "--others", "--exclude-standard"))


def dirty_paths() -> set[str]:
    return tracked_dirty_paths() | untracked_paths()


def head_blobs() -> dict[str, str]:
    found = {}
    for line in _git("ls-tree", "-r", "--full-tree", "HEAD").splitlines():
        if "\t" not in line:
            continue
        meta, path = line.split("\t", 1)
        found[path.replace("\\", "/")] = meta.split()[2]
    return found


def _protocol_identity() -> str:
    return protocol_identity()


def build_record() -> dict:
    dirty = dirty_paths()
    leaked = sorted(path for path in EXCLUDED if path in dirty)
    if leaked:
        raise ValueError("candidate 含有被排除的费用改动：" + ", ".join(leaked))
    identity = identity_paths()
    members = dirty & identity
    outside = dirty - identity
    missing_members = sorted(members - MEMBER_ROLES.keys())
    extra_members = sorted(set(MEMBER_ROLES) - members)
    missing_outside = sorted(outside - OUTSIDE_ROLES.keys())
    extra_outside = sorted(set(OUTSIDE_ROLES) - outside)
    if missing_members or extra_members or missing_outside or extra_outside:
        raise ValueError(
            "工作区与分类表不一致："
            f" 未分类成员={missing_members}"
            f" 多余成员={extra_members}"
            f" 未分类树外={missing_outside}"
            f" 多余树外={extra_outside}"
        )
    tasks = {
        task: {"L_t": length, "K_t": planned_k("a0", task, SEEDS[0])}
        for task, length in LENGTHS.items()
    }
    return {
        "kind": KIND,
        "status": "frozen",
        "base_commit": _git("rev-parse", "HEAD").strip(),
        "freeze_manifest": MANIFEST,
        "identity_function": "experiments.model_proxy.deepseek_contract.software_identity",
        "protocol_identity_function": "experiments.protocol.identity.protocol_identity",
        "software_sha256": software_identity(),
        "protocol_sha256": _protocol_identity(),
        "excluded_matching_base": list(EXCLUDED),
        "kill": {
            "policy_version": LABEL,
            "formula": "max(2, floor(0.5 * L_t))",
            "seeds": list(SEEDS),
            "preserved_round4_policy": "cairn-round4-kill-v2",
            "tasks": tasks,
        },
        "members": [
            {
                "path": path,
                "role": MEMBER_ROLES[path],
                "sha256": hashlib.sha256((ROOT / path).read_bytes()).hexdigest(),
            }
            for path in sorted(members)
        ],
        "outside_software_identity": [
            {"path": path, "role": OUTSIDE_ROLES[path]}
            for path in sorted(outside)
        ],
    }


def build_software_manifest() -> dict:
    """身份函数的完整输入。字节与 blob 相同才算 clean，其余文件带上工作区原始字节。"""
    identity = sorted(identity_paths())
    git_dirty = tracked_dirty_paths()
    untracked = untracked_paths()
    blobs = head_blobs()
    tracked = [path for path in identity if path in blobs]
    blob_bytes = _read_blobs([blobs[path] for path in tracked])
    files = []
    hashes = {}
    for path in identity:
        raw = (ROOT / path).read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        hashes[path] = digest
        if path not in blobs:
            if path not in untracked:
                raise ValueError(f"身份文件不在 commit 里，也不是未跟踪文件：{path}")
            status = "untracked"
            head_blob = None
            reported = False
        else:
            head_blob = blobs[path]
            same = hashlib.sha256(blob_bytes[head_blob]).hexdigest() == digest
            status = "clean" if same else "modified"
            reported = path in git_dirty
        row = {
            "git_diff_dirty": reported,
            "git_status": status,
            "head_blob": head_blob,
            "path": path,
            "sha256": digest,
        }
        if status != "clean":
            row["workspace_bytes_base64"] = base64.b64encode(raw).decode("ascii")
        files.append(row)
    software = hashlib.sha256(canonical_bytes(hashes)).hexdigest()
    if software != software_identity():
        raise ValueError("清单重算的软件身份与 software_identity() 不一致")
    protocol_paths = schema_paths()
    protocol_blob_bytes = _read_blobs([blobs[path] for path in protocol_paths if path in blobs])
    protocol_rows = []
    protocol_hashes = {}
    for path in protocol_paths:
        raw = (ROOT / path).read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        protocol_hashes[path] = digest
        if path not in blobs:
            raise ValueError(f"protocol schema 不在 commit 里：{path}")
        head_blob = blobs[path]
        same = hashlib.sha256(protocol_blob_bytes[head_blob]).hexdigest() == digest
        status = "clean" if same else "modified"
        row = {
            "git_diff_dirty": path in git_dirty,
            "git_status": status,
            "head_blob": head_blob,
            "path": path,
            "sha256": digest,
        }
        if status != "clean":
            row["workspace_bytes_base64"] = base64.b64encode(raw).decode("ascii")
        protocol_rows.append(row)
    protocol = hashlib.sha256(canonical_bytes(protocol_hashes)).hexdigest()
    if protocol != protocol_identity():
        raise ValueError("清单重算的 protocol identity 与 protocol_identity() 不一致")
    return {
        "kind": MANIFEST_KIND,
        "status": "frozen",
        "git_commit": _git("rev-parse", "HEAD").strip(),
        "identity_function": "experiments.model_proxy.deepseek_contract.software_identity",
        "protocol_identity_function": "experiments.protocol.identity.protocol_identity",
        "canonicalization": "sha256(canonical_bytes({path: sha256(file bytes)}))",
        "software_sha256": software,
        "protocol_sha256": protocol,
        "file_count": len(files),
        "byte_dirty": [row["path"] for row in files if row["git_status"] == "modified"],
        "git_diff_dirty": sorted(git_dirty),
        "untracked": sorted(untracked),
        "files": files,
        "protocol": {"files": protocol_rows},
    }


def reconstructed_software_sha256(manifest: dict) -> str:
    """只使用清单和 commit 里的 blob，重算软件身份。"""
    wanted = [row["head_blob"] for row in manifest["files"] if row["git_status"] == "clean"]
    blobs = _read_blobs(wanted)
    hashes = {}
    for row in manifest["files"]:
        if row["git_status"] == "clean":
            raw = blobs[row["head_blob"]]
        else:
            raw = base64.b64decode(row["workspace_bytes_base64"])
        digest = hashlib.sha256(raw).hexdigest()
        if digest != row["sha256"]:
            raise ValueError(f"无法按清单还原字节：{row['path']}")
        hashes[row["path"]] = digest
    if sorted(hashes) != [row["path"] for row in manifest["files"]]:
        raise ValueError("清单文件顺序或路径集合无法还原")
    return hashlib.sha256(canonical_bytes(hashes)).hexdigest()


def reconstructed_protocol_sha256(manifest: dict) -> str:
    """只使用 protocol 清单和 commit blob，重算 protocol identity。"""
    rows = manifest["protocol"]["files"]
    wanted = [row["head_blob"] for row in rows if row["git_status"] == "clean"]
    blobs = _read_blobs(wanted)
    hashes = {}
    for row in rows:
        if row["git_status"] == "clean":
            raw = blobs[row["head_blob"]]
        else:
            raw = base64.b64decode(row["workspace_bytes_base64"])
        digest = hashlib.sha256(raw).hexdigest()
        if digest != row["sha256"]:
            raise ValueError(f"无法按清单还原 protocol 字节：{row['path']}")
        hashes[row["path"]] = digest
    if sorted(hashes) != [row["path"] for row in rows]:
        raise ValueError("protocol 清单文件顺序或路径集合无法还原")
    return hashlib.sha256(canonical_bytes(hashes)).hexdigest()


def _read_blobs(oids: list[str]) -> dict[str, bytes]:
    unique = list(dict.fromkeys(oids))
    if not unique:
        return {}
    raw = _git_bytes("cat-file", "--batch", input_bytes=("\n".join(unique) + "\n").encode("ascii"))
    found = {}
    cursor = 0
    for oid in unique:
        newline = raw.index(b"\n", cursor)
        header = raw[cursor:newline].decode("ascii")
        cursor = newline + 1
        kind, size_text = header.split()[1:3]
        if kind != "blob":
            raise ValueError(f"commit 中不是 blob：{header}")
        size = int(size_text)
        blob = raw[cursor:cursor + size]
        if len(blob) != size:
            raise ValueError(f"blob 被截断：{oid}")
        cursor += size + 1
        found[oid] = blob
    return found


def _name_set(blob: str) -> set[str]:
    found = set()
    for line in blob.splitlines():
        text = line.strip().strip('"').replace("\\", "/")
        if text:
            found.add(text)
    return found


def _git(*args: str) -> str:
    completed = subprocess.run(
        ["git", *args],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout


def _git_bytes(*args: str, input_bytes: bytes) -> bytes:
    completed = subprocess.run(
        ["git", *args],
        cwd=ROOT,
        check=True,
        capture_output=True,
        input=input_bytes,
    )
    return completed.stdout
