"""Result Closure v1 只追加静态提示词。off 与现模板一致。"""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from cairn.dispatcher.config import DispatchConfig
from cairn.dispatcher.ledger.prompt import render_ledger_section, scan_forbidden_terms
from cairn.dispatcher.ledger.result_closure import closure_addon
from cairn.dispatcher.ledger.runtime import LedgerSettings
from cairn.dispatcher.ledger.store import FileLedger
from cairn.dispatcher.prompting import load_prompt, render_prompt
from cairn.dispatcher.recovery.runtime import render_recovery_prompt

PHASES = {
    "bootstrap.md": {"origin": "origin", "goal": "goal", "hints": "[]"},
    "bootstrap_conclude.md": {"origin": "origin", "goal": "goal", "hints": "[]"},
    "reason.md": {
        "graph_yaml": "graph",
        "fact_ids": "[]",
        "open_intents": "[]",
        "max_intents": "3",
    },
    "explore.md": {
        "graph_yaml": "graph",
        "intent_id": "i001",
        "intent_description": "follow the recorded attempt",
    },
    "explore_conclude.md": {
        "graph_yaml": "graph",
        "intent_id": "i001",
        "intent_description": "follow the recorded attempt",
    },
}


def _config(tmp_path: Path, mode: str | None) -> DispatchConfig:
    ledger = {"task": "t", "path": str(tmp_path / "ledger.json")}
    if mode is not None:
        ledger["result_closure"] = mode
    return DispatchConfig.model_validate(
        {
            "server": "http://127.0.0.1:8000",
            "runtime": {
                "interval": 5,
                "max_workers": 1,
                "max_running_projects": 1,
                "max_project_workers": 1,
                "healthcheck_timeout": 5,
                "execution": "local",
                "prompt_group": "round5-ledger",
                "hypothesis_ledger": ledger,
            },
            "tasks": {
                "bootstrap": {"timeout": 10, "conclude_timeout": 5},
                "reason": {"timeout": 10, "max_intents": 3},
                "explore": {"timeout": 10, "conclude_timeout": 5},
            },
            "workers": [
                {
                    "name": "w1",
                    "type": "mock",
                    "task_types": ["bootstrap", "reason", "explore"],
                    "max_running": 1,
                    "priority": 0,
                }
            ],
        }
    )


def _section(tmp_path: Path) -> str:
    path = str(tmp_path / "ledger.json")
    document = FileLedger(path, task_id="t").load()
    return render_ledger_section(document, path=path)


def _render(config: DispatchConfig, filename: str, replacements: dict[str, str]) -> str:
    return render_recovery_prompt(config, filename, replacements, None, None, None)


def test_result_closure_prompt(tmp_path: Path) -> None:
    assert LedgerSettings(task="t").result_closure == "off"
    with pytest.raises(ValidationError):
        LedgerSettings(task="t", result_closure="v2")
    with pytest.raises(ValueError):
        closure_addon("v2", "explore.md")

    section = _section(tmp_path)
    omitted = _config(tmp_path, None)
    off = _config(tmp_path, "off")
    enabled = _config(tmp_path, "v1")

    for filename, replacements in PHASES.items():
        baseline = render_prompt(
            load_prompt("round5-ledger", filename),
            {**replacements, "hypothesis_ledger": section},
        )
        addon = closure_addon("v1", filename)
        assert scan_forbidden_terms(addon) == []
        assert _render(omitted, filename, replacements) == baseline
        assert _render(off, filename, replacements) == baseline
        assert _render(enabled, filename, replacements) == baseline + addon

    working = closure_addon("v1", "explore.md")
    assert working == closure_addon("v1", "bootstrap.md")
    assert "1. Interpret the result" in working
    assert "supports, contradicts, insufficient, or execution_failure" in working
    assert 'Write "hypothesis unchanged"' in working
    assert "Leaving the status OPEN is allowed" in working
    assert "Do not treat the attempt as absent" in working
    assert "A FAILED or INFEASIBLE attempt does not itself become REFUTED" in working
    assert "3. Recheck the next experiment" in working
    assert "which premise still holds" in working
    assert "4. Commit the attempt, then close" in working
    assert "stale_hypothesis or stale_attempt" in working
    assert "Do not start the next technical experiment until that second fence is accepted." in working
    assert "5. An open Closure is not optional" in working
    assert "does not finish those refs" in working

    reason = closure_addon("v1", "reason.md")
    assert "Last proposed experiment (not re-reviewed after finished attempts)" in reason
    assert "which premise still holds" in reason
    assert "This phase does not execute experiments." in reason
    assert "Do not read the ledger file." in reason
    assert "hypothesis unchanged" not in reason
    assert "4. Commit the attempt, then close" not in reason

    conclude = closure_addon("v1", "explore_conclude.md")
    assert "register that finished attempt" in conclude
    assert "The next working session that sees the accepted attempt does those steps." in conclude
    assert "do not recheck the next experiment in this message" in conclude
    assert "already listed refs" in conclude
    assert "does not finish those refs" in conclude
    assert "hypothesis unchanged" not in conclude
    assert "4. Commit the attempt, then close" not in conclude

    assert closure_addon("v1", "bootstrap_conclude.md") == ""
    assert "Result Closure" not in _render(
        enabled, "bootstrap_conclude.md", PHASES["bootstrap_conclude.md"]
    )


def test_open_v4_gate_skips_the_stacked_addon(tmp_path: Path) -> None:
    _section(tmp_path)
    config = _config(tmp_path, "v1")
    config.runtime.hypothesis_ledger.v4lite_gate = "shadow"
    text = _render(config, "explore.md", PHASES["explore.md"])
    assert "5. An open Closure is not optional" not in text
    assert "No open closure. An empty ledger reply is allowed." in text
    assert "register_attempt" in text
