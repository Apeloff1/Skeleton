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
    assert checks["binding_controls"]["domains_checked"] == 40
    assert checks["binding_controls"]["source_only"] is True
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


def _claim_examples(selection):
    from importlib.resources import files
    from skeleton.ai.runtime.operational_ai import reliability_fabric
    from skeleton.ai.runtime.operational_ai.reliability_fabric.catalog import domains
    from skeleton.ai.runtime.operational_ai.reliability_fabric.flows.preflight import REQUIRED_INFERENCE

    required = REQUIRED_INFERENCE if selection == "inference" else domains()
    cases = files(reliability_fabric).joinpath("cases")
    return {name: json.loads(cases.joinpath(name, "00_valid.json").read_bytes())["record"] for name in required}


def _input_claims(monkeypatch, capsys, raw, selection="inference", expected=0, extra=()):
    monkeypatch.setattr(sys, "stdin", TextIOWrapper(BytesIO(raw)))
    monkeypatch.setattr(diagnostics, "_model", lambda _: pytest.fail("claim checks must not inspect the model"))
    return _run(capsys, "--check-claims", selection, "--tenant", "local", "--subject", "operator",
                "--model-sha256", "a" * 64, *extra, expected=expected)


@pytest.mark.parametrize(("selection", "count"), [("inference", 9), ("all", 40)])
def test_input_claims_check_only_selected_domains_and_return_redacted_receipt(monkeypatch, capsys, selection, count):
    from skeleton.ai.runtime.operational_ai.reliability_fabric.flows.evidence_bundle import EvidenceBundle

    records = _claim_examples(selection)
    bundle = EvidenceBundle()
    for name in reversed(records):
        bundle.add(name, records[name])
    digest = bundle.seal(required=tuple(records)).evidence_sha256
    raw = json.dumps(records).encode()
    result = _input_claims(monkeypatch, capsys, raw, selection)["claims"]
    assert result == {"domains_checked": count, "bundle_sha256": digest, "source_only": True,
                      "live_freshness_verified": False, "origin_verified": False}


@pytest.mark.parametrize("failure", ["missing", "extra", "time", "subject", "model", "duplicate", "oversize", "mixed"])
def test_claims_reject_inconsistent_or_ambiguous_input(monkeypatch, capsys, failure):
    records = _claim_examples("inference")
    if failure == "missing":
        del records["session_scope"]
    elif failure == "extra":
        records["private-canary"] = {}
    elif failure == "time":
        records["lease_epoch"]["timing"]["observed_ns"] += 1
    elif failure == "subject":
        for record in records.values():
            record["identity"].update(subject="private-canary", scope="local:private-canary")
    elif failure == "model":
        for record in records.values():
            record["identity"]["model_sha256"] = "b" * 64
    raw = json.dumps(records).encode()
    if failure == "duplicate":
        raw = b'{"session_scope":null,' + raw[1:]
    elif failure == "oversize":
        raw += b" " * 524288
    extra = ("--model-root", "/private-canary") if failure == "mixed" else ()
    assert set(_input_claims(monkeypatch, capsys, raw, expected=3, extra=extra)) == {"safeguards"}


def test_claims_reject_missing_identity_before_reading_stdin(monkeypatch, capsys):
    monkeypatch.setattr(diagnostics, "_claims", lambda _: pytest.fail("missing identity"))
    assert set(_run(capsys, "--check-claims", "all", expected=3)) == {"safeguards"}


def test_claims_explain_missing_domains_without_echoing_supplied_keys(monkeypatch, capsys):
    parser = argparse.ArgumentParser()
    diagnostics.add_diagnostics_parser(parser.add_subparsers())
    args = parser.parse_args(["ai-diagnostics", "--check-claims", "inference", "--tenant", "local",
                              "--subject", "operator", "--model-sha256", "a" * 64])
    monkeypatch.setattr(sys, "stdin", TextIOWrapper(BytesIO(b'{"private-canary":{}}')))
    assert diagnostics.run_diagnostics(args) == 3
    output = capsys.readouterr().out
    assert "native_identity" in output and "lease_epoch" in output
    assert "private-canary" not in output


def test_disagreeing_ephemeral_receipt_stops_bundle_and_clears_evidence(monkeypatch, capsys):
    from skeleton.ai.runtime.operational_ai.reliability_fabric.states.native_identity import Evidence

    original = Evidence.read
    cleared = []

    def disagree(self, key):
        if original(self, key) is None:
            cleared.append(key)
            return None
        return {"unexpected": "private-canary"}

    forget = Evidence.forget

    def erase(self, key):
        forget(self, key)
        assert self.read(key) is None

    monkeypatch.setattr(Evidence, "read", disagree)
    monkeypatch.setattr(Evidence, "forget", erase)
    raw = json.dumps(_claim_examples("inference")).encode()
    assert set(_input_claims(monkeypatch, capsys, raw, expected=3)) == {"safeguards"}
    assert cleared == ["native_identity"]
