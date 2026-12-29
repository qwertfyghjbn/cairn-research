"""Round4b 冻结清单与工作区一致，并且只凭清单和 commit 能重算软件身份。"""

from __future__ import annotations

import json

from experiments.config import ROOT
from experiments.model_proxy.deepseek_contract import software_identity
from experiments.round4b_candidate import (
    EXCLUDED,
    MANIFEST,
    RECORD,
    build_record,
    build_software_manifest,
    reconstructed_software_sha256,
    reconstructed_protocol_sha256,
    tracked_dirty_paths,
    untracked_paths,
)


def test_round4b_candidate_tree_matches_the_classified_worktree():
    recorded = json.loads((ROOT / RECORD).read_bytes())
    assert recorded == build_record()
    assert recorded["status"] == "frozen"
    assert recorded["freeze_manifest"] == MANIFEST


def test_round4b_software_manifest_rebuilds_the_frozen_identity():
    recorded = json.loads((ROOT / MANIFEST).read_bytes())
    fresh = build_software_manifest()
    assert recorded == fresh
    assert recorded["status"] == "frozen"
    assert recorded["git_commit"] == fresh["git_commit"]
    assert recorded["git_diff_dirty"] == sorted(tracked_dirty_paths())
    assert recorded["untracked"] == sorted(untracked_paths())
    assert recorded["byte_dirty"] == [row["path"] for row in recorded["files"] if row["git_status"] == "modified"]
    assert recorded["file_count"] == len(recorded["files"])
    assert [row["path"] for row in recorded["files"]] == sorted(row["path"] for row in recorded["files"])
    statuses = {row["git_status"] for row in recorded["files"]}
    assert statuses <= {"clean", "modified", "untracked"}
    for path in EXCLUDED:
        row = next(item for item in recorded["files"] if item["path"] == path)
        assert row["git_diff_dirty"] is False
    hidden = [row["path"] for row in recorded["files"] if row["git_status"] == "modified" and not row["git_diff_dirty"]]
    assert "experiments/tests/test_round2.py" in hidden
    non_clean = [row for row in recorded["files"] if row["git_status"] != "clean"]
    assert non_clean
    assert all("workspace_bytes_base64" in row for row in non_clean)
    rebuilt = reconstructed_software_sha256(recorded)
    assert rebuilt == recorded["software_sha256"] == software_identity()
    from experiments.protocol.identity import protocol_identity, schema_paths
    assert recorded["protocol_sha256"] == protocol_identity()
    assert reconstructed_protocol_sha256(recorded) == recorded["protocol_sha256"]
    assert [row["path"] for row in recorded["protocol"]["files"]] == list(schema_paths())
    assert not any(row["path"].startswith("schemas/") for row in recorded["files"])
