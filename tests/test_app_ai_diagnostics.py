"""Read-only local diagnostics are source checks, never release evidence."""
from __future__ import annotations

import argparse
from io import BytesIO, TextIOWrapper
import json
import socket
import sqlite3
import sys

import pytest

from skeleton.app import ai_diagnostics as diagnostics


def _run(capsys, *options, expected=0):
    parser = argparse.ArgumentParser()
    diagnostics.add_diagnostics_parser(parser.add_subparsers(dest="command"))
    args = parser.parse_args(["ai-diagnostics", "--json", *options])
    assert diagnostics.run_diagnostics(args) == expected
    out, err = capsys.readouterr()
    assert not err
    assert "private-canary" not in out
    payload = json.loads(out)
    assert payload["model_activated"] is False and payload["release_certified"] is False
    assert bool(payload["holds"]) == bool(expected)
    return payload["checks"]


def test_all_suites_use_real_installed_owners_without_external_io(capsys, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("source checks may not open storage, a network or a model")

    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(sqlite3, "connect", forbidden)
    monkeypatch.setattr(diagnostics, "_device", forbidden)
    monkeypatch.setattr(diagnostics, "_model", forbidden)
    checks = _run(capsys, "--suite", "all")
    assert checks["safeguards"] == {"domains": 20, "positive_examples": 20, "rejections_checked": 160}
    assert checks["reasoning"] == {
        "families": 64, "profile_cases": 2560, "pure_checks": 2048, "absent_owner_checks": 256,
    }
    assert checks["reliability"] == {"domains": 40, "input_examples": 880, "rejections_checked": 800}
    assert checks["worlds"]["worlds"] == 72
    assert checks["worlds"]["reachable_endings"] == 144
    assert checks["worlds"]["dialogue_nodes"] == 96
    assert checks["worlds"]["quests"] == 144


def test_partial_model_configuration_never_runs_a_model_or_shows_paths(capsys, monkeypatch):
    monkeypatch.setattr(diagnostics, "_model", lambda _: pytest.fail("incomplete model identity"))
    checks = _run(capsys, "--model-root", "/private-canary", expected=3)
    assert set(checks) == {"safeguards"}


def test_unavailable_installation_reports_holds_without_creating_state(capsys, tmp_path):
    model = tmp_path / "private-canary"
    state = tmp_path / "private-state"
    checks = _run(capsys, "--model-root", str(model), "--state-dir", str(state),
                  "--tenant", "local", "--subject", "owner",
                  "--model-sha256", "a" * 64, "--tokenizer-sha256", "b" * 64, expected=3)
    assert not model.exists() and not state.exists()
    assert "installed_source_verification_failed" in checks["model"]["holds"]
    assert "protected_native_state_unavailable" in checks["model"]["holds"]
    assert checks["model"]["actual_native_model_loaded"] is False


def test_metric_calculates_remaining_context_without_echoing_inputs(monkeypatch, capsys):
    raw = b'{"context_ceiling":4096,"prompt_tokens":3400,"output_tokens":800}'
    monkeypatch.setattr(sys, "stdin", TextIOWrapper(BytesIO(raw)))
    result = _run(capsys, "--measure", "context.available_token_margin")["measurement"]
    assert result["value"] == -104
    assert "prompt_tokens" not in result


@pytest.mark.parametrize("raw", [
    b'{"context_ceiling":1,"context_ceiling":2,"prompt_tokens":0,"output_tokens":0}',
    b'{"context_ceiling":1,"prompt_tokens":true,"output_tokens":0}',
    b'{"context_ceiling":1,"prompt_tokens":0,"output_tokens":NaN}',
    b'{"context_ceiling":1,"prompt_tokens":0,"output_tokens":0,"secret":"private-canary"}',
    b'{"context_ceiling":1,"prompt_tokens":0,"output_tokens":0}' + b" " * 4096,
])
def test_measurement_holds_bad_input_but_preserves_other_results(monkeypatch, capsys, raw):
    monkeypatch.setattr(sys, "stdin", TextIOWrapper(BytesIO(raw)))
    checks = _run(capsys, "--measure", "context.available_token_margin", expected=3)
    assert set(checks) == {"safeguards"}


def test_suite_error_cannot_leak_paths_or_turn_into_a_pass(monkeypatch, capsys):
    def broken():
        raise OSError("failed to read /private-canary")
    monkeypatch.setattr(diagnostics, "_worlds", broken)
    checks = _run(capsys, "--suite", "worlds", expected=3)
    assert set(checks) == {"safeguards"}
