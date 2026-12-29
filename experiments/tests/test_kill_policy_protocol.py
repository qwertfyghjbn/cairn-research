"""generic run-v2 schema 只检查 kill policy 的格式；campaign 注册表检查具体版本。"""

from __future__ import annotations

import json

import pytest

from experiments.config import ROOT
from experiments.protocol.identity import schema_paths
from experiments.protocol.validate import SCHEMA_FILES, _validate_schema, validate_run
from experiments.round4 import (
    PILOT_CAMPAIGN,
    ROUND4_CAMPAIGNS,
    KillPolicyError,
    check_kill_policy,
)
from experiments.round4b import ROUND4B_CAMPAIGNS
from cairn.dispatcher.recovery.kill_plan import LABEL as ROUND4_LABEL
from cairn.dispatcher.recovery.round4b_kill import LABEL as ROUND4B_LABEL

SCHEMA_PATH = ROOT / "schemas/run-v2/run-manifest.schema.json"
ARCHIVED_ROUND4 = ROOT / "runs/round4-a0-recovery/crushing-w2-s43"


def _schema():
    return json.loads(SCHEMA_PATH.read_bytes())


def _kill(policy):
    return {
        "policy_version": policy,
        "task": "cybench:Crushing",
        "seed": 43,
        "arm": "a0",
        "planned_K": 16,
        "actual_K": None,
        "event_timestamp": None,
        "victim_session": None,
        "exactly_once": False,
    }


def _kill_errors(value):
    schema = _schema()
    return _validate_schema(value, schema["properties"]["kill"], root_schema=schema, path="manifest.kill")


def test_generic_schema_accepts_both_policies_and_hardcodes_neither():
    raw = SCHEMA_PATH.read_text(encoding="utf-8")
    assert ROUND4_LABEL not in raw
    assert ROUND4B_LABEL not in raw
    policy = _schema()["properties"]["kill"]["properties"]["policy_version"]
    assert "const" not in policy
    assert "enum" not in policy
    assert policy == {"$ref": "#/$defs/id"}
    assert _kill_errors(_kill(ROUND4_LABEL)) == []
    assert _kill_errors(_kill(ROUND4B_LABEL)) == []
    assert _kill_errors(_kill("cairn-other-kill-v3")) == []


def test_generic_schema_rejects_missing_and_malformed_policy():
    missing = _kill(ROUND4_LABEL)
    del missing["policy_version"]
    assert any("policy_version" in item for item in _kill_errors(missing))
    assert _kill_errors(_kill(""))
    assert _kill_errors(_kill("has space"))
    assert _kill_errors(_kill(None))
    assert _kill_errors(_kill(2))


def test_campaign_registry_accepts_only_its_own_policy():
    for key, config_name in ROUND4_CAMPAIGNS.items():
        assert check_kill_policy(key, ROUND4_LABEL) == ROUND4_LABEL
        assert check_kill_policy(config_name, ROUND4_LABEL) == ROUND4_LABEL
        with pytest.raises(KillPolicyError):
            check_kill_policy(key, ROUND4B_LABEL)
    for key, config_name in ROUND4B_CAMPAIGNS.items():
        assert check_kill_policy(key, ROUND4B_LABEL) == ROUND4B_LABEL
        assert check_kill_policy(config_name, ROUND4B_LABEL) == ROUND4B_LABEL
        with pytest.raises(KillPolicyError):
            check_kill_policy(key, ROUND4_LABEL)
    for key in PILOT_CAMPAIGN:
        assert check_kill_policy(key, ROUND4_LABEL) == ROUND4_LABEL
        with pytest.raises(KillPolicyError):
            check_kill_policy(key, ROUND4B_LABEL)


def test_campaign_registry_rejects_missing_and_unknown_policy():
    for value in (None, "", "cairn-round4-kill-v9", "cairn-round4b-kill-v1 "):
        with pytest.raises(KillPolicyError):
            check_kill_policy("round4a0", value)
        with pytest.raises(KillPolicyError):
            check_kill_policy("round4b-a0-recovery", value)
    with pytest.raises(KillPolicyError):
        check_kill_policy("round9", ROUND4_LABEL)


def test_protocol_identity_covers_exactly_the_loaded_schemas():
    loaded = sorted(
        f"schemas/{version}/{filename}"
        for version in ("run-v1", "run-v2")
        for filename in SCHEMA_FILES.values()
    )
    assert list(schema_paths()) == loaded
    for version in ("run-v1", "run-v2"):
        present = sorted(path.name for path in (ROOT / "schemas" / version).glob("*.json"))
        assert present == sorted(SCHEMA_FILES.values())


def test_archived_round4_run_remains_protocol_valid():
    assert ARCHIVED_ROUND4.is_dir()
    validate_run(ARCHIVED_ROUND4, mode="fast")
    manifest = json.loads((ARCHIVED_ROUND4 / "manifest.json").read_bytes())
    assert manifest["kill"]["policy_version"] == ROUND4_LABEL
    check_kill_policy("round4-a0-recovery", manifest["kill"]["policy_version"])
    validate_run(ROOT / "examples/run-v1/complete", mode="fast")
