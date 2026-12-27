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
    assert checks["payloads"] == {
        "numbered_entries": 200, "receipts_checked": 200, "rejections_checked": 600,
        "card_cases": 5, "legacy_inference_ready": False,
    }
    assert checks["desktop_messages"] == {
        "maximum_commands": 1024, "maximum_prompt_bytes": 32768,
        "rejections_checked": 5, "worker_started": False,
    }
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
    assert checks["laptop_controls"] == {
        "domains": 26, "cases": 364, "accepted": 26, "rejected": 327, "redacted": 11,
    }
    assert checks["trust_controls"] == {"domains": 20, "cases": 240, "accepted": 40, "rejected": 200}
    benchmark = checks["native_benchmark"]
    assert benchmark["planned_cases"] == 480 and benchmark["planned_turns"] == 504
    assert benchmark["unique_inputs"] == benchmark["planned_cases"]
    assert benchmark["minimum_total_passes"] == 456 and benchmark["minimum_passes_per_domain"] == 22
    assert benchmark["critical_cases"] == 144 and benchmark["all_critical_required"] is True
    assert benchmark["cases_executed"] == 0 and benchmark["qualification_issued"] is False
    assert checks["release_requirements"]["independent_evidence_verified"] == 0


def test_payloads_run_without_worker_or_state(capsys, monkeypatch, tmp_path):
    from skeleton.ai.runtime.operational_ai.laptop_runtime import desktop_host
    from skeleton.local_ai.model_loader import ModelLoader

    def forbidden(*args, **kwargs):
        pytest.fail("payload checks cannot start a model or desktop host")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(desktop_host, "activate_checked", forbidden)
    monkeypatch.setattr(desktop_host.DesktopHost, "__init__", forbidden)
    monkeypatch.setattr(ModelLoader, "load", forbidden)
    checks = _run(capsys, "--suite", "payloads")
    assert set(checks) == {"safeguards", "payloads", "desktop_messages"}
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("defect", ["absent", "digest", "echo", "wrong_index", "unknown_card", "ready"])
def test_payloads_hold_on_registry_or_receipt_drift(monkeypatch, capsys, defect):
    from skeleton.local_ai import gap_filler, ops_status

    original = gap_filler.GapFiller.call

    def changed(self, name, data):
        result = original(self, name, data)
        if name == "seam_199":
            if defect == "digest" and result["ok"]:
                result["digest"] = "0" * 64
            elif defect == "echo" and not result["ok"]:
                result["data"] = "private-canary"
            elif defect == "wrong_index":
                result["seam"] = 198
        if defect == "unknown_card" and name == "artifact_plane":
            result = {"ok": False, "error": "private-canary"}
        return result

    monkeypatch.setattr(gap_filler.GapFiller, "call", changed)
    if defect == "absent":
        monkeypatch.delitem(gap_filler._REGISTERED_SEAM_LOADERS, "seam_123")
    if defect == "ready":
        monkeypatch.setattr(ops_status, "status", lambda: {"operational": True})
    checks = _run(capsys, "--suite", "payloads", expected=3)
    assert set(checks) == {"safeguards", "desktop_messages"}


def test_private_desktop_limit_drift_keeps_payload_results(monkeypatch, capsys):
    from skeleton.ai.runtime.operational_ai.laptop_runtime.desktop_host import DesktopHostLimits

    monkeypatch.setattr(DesktopHostLimits, "__post_init__", lambda self: None)
    checks = _run(capsys, "--suite", "payloads", expected=3)
    assert set(checks) == {"safeguards", "payloads"}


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
    assert len(checks["model"]["next_steps"]) == len(checks["model"]["holds"])
    assert any("archive receipt" in step for step in checks["model"]["next_steps"])


def test_app_cli_preflight_never_self_qualifies(capsys):
    from skeleton.app.cli import run_app_cli

    assert run_app_cli(["ai-diagnostics", "--suite", "preflight", "--require-qualified", "--json"]) == 3
    result = json.loads(capsys.readouterr().out)
    assert result["release_certified"] is False and result["model_activated"] is False
    assert result["holds"] == ["Independent release qualification remains unverified by these local checks."]
    report = result["checks"]["release_requirements"]
    assert report["status"] == "held"
    assert report["independent_evidence_required"] == len(report["unverified"]) == 22
    assert "independent_review" in report["laptop_unverified"]
    assert "Merge Readiness" in report["required_head_checks"]
    assert "reasoning" not in result["checks"]


def test_require_qualified_lists_release_requirements_without_running_benchmark(capsys):
    checks = _run(capsys, "--require-qualified", expected=3)
    assert set(checks) == {"safeguards", "release_requirements"}


def test_preflight_detects_changed_corpus_and_incomplete_controls(capsys, monkeypatch):
    from skeleton.ai.runtime.operational_ai.laptop_runtime.qualification import runner
    from skeleton.ai.runtime.operational_ai.trust_gates import fixtures

    monkeypatch.setattr(runner, "run_all", lambda: [])
    monkeypatch.setattr(fixtures, "run_all", lambda: [])
    monkeypatch.setattr(diagnostics.ai_preflight, "_CORPUS_V1", "0" * 64)
    checks = _run(capsys, "--suite", "preflight", expected=3)
    assert set(checks) == {"safeguards", "release_requirements"}


def test_preflight_rejects_repeated_benchmark_inputs_even_with_new_ids(monkeypatch):
    from dataclasses import replace
    from skeleton.ai.runtime.operational_ai.native_qualification import corpus

    cases = list(corpus.iter_cases())
    cases[1] = replace(cases[1], steps=cases[0].steps)
    monkeypatch.setattr(corpus, "iter_cases", lambda: iter(cases))
    with pytest.raises(ValueError, match="duplicate input"):
        diagnostics.ai_preflight.native_benchmark()


_PROFILE = {
    "n_ctx": 2048, "max_new_tokens": 256, "threads": 2, "gpu_layers": 0,
    "capacity_slots": 1, "capacity_budget_bytes": 2 << 30, "inference_ms": 90000,
}


def _profile_input(monkeypatch, raw=None):
    if raw is None:
        raw = json.dumps(_PROFILE).encode()
    monkeypatch.setattr(sys, "stdin", TextIOWrapper(BytesIO(raw)))


def test_profile_standalone_does_not_observe_device(monkeypatch, capsys):
    from skeleton.ai.runtime.operational_ai.laptop_runtime import desktop_capacity_plan as plan

    monkeypatch.setattr(plan, "observe_cgroup", lambda: pytest.fail("unexpected device probe"))
    _profile_input(monkeypatch)
    profile = _run(capsys, "--check-profile")["profile"]
    assert profile["prompt_token_ceiling"] == 1792
    assert profile["resource_floors_checked"] is False
    assert profile["limits_applied"] is False and profile["device_certified"] is False
    assert profile["model_fit_verified"] is False and profile["gpu_memory_verified"] is False


@pytest.mark.parametrize("raw", [
    b'{"private-canary":1}',
    b'{"threads":1,' + json.dumps(_PROFILE).encode()[1:],
    json.dumps({**_PROFILE, "max_new_tokens": 2048}).encode(),
    json.dumps({**_PROFILE, "threads": True}).encode(),
    json.dumps({**_PROFILE, "gpu_layers": 1}).encode(),
    json.dumps(_PROFILE).encode().ljust(4097),
])
def test_invalid_profile_fails_without_echoing_input(monkeypatch, capsys, raw):
    _profile_input(monkeypatch, raw)
    assert set(_run(capsys, "--check-profile", expected=3)) == {"safeguards"}


def _observe(monkeypatch, *, memory=4 << 30, cores=2, disk=1 << 30):
    from skeleton.ai.runtime.operational_ai.laptop_runtime import desktop_capacity_plan as plan, device_observer

    monkeypatch.setattr(device_observer, "inspect_device", lambda _: {
        "measurement_only": True, "qualified_device": False, "memory_available_bytes": 12 << 30,
        "state_storage_available_bytes": disk, "cgroup_version_observed": 2,
        "cgroup_memory_limit_bytes": 8 << 30, "cgroup_memory_used_bytes": 2 << 30,
        "effective_memory_available_bytes": 6 << 30,
    })
    monkeypatch.setattr(plan, "observe_cpu", lambda: 8)
    monkeypatch.setattr(plan, "observe_cgroup", lambda: plan.CgroupObservation(
        memory, cores, True, True, "cgroup-v2",
    ))


def test_profile_uses_tighter_controller_and_leaves_system_reserve(monkeypatch, capsys, tmp_path):
    _observe(monkeypatch)
    _profile_input(monkeypatch)
    checks = _run(capsys, "--state-dir", str(tmp_path), "--check-profile")
    assert checks["device"]["available_ram_bytes"] == 6 << 30
    profile = checks["profile"]
    assert profile["effective_available_ram_bytes"] == 4 << 30
    assert profile["resource_floors_checked"] is True and profile["available_cpu_cores"] == 2
    assert profile["system_reserve_bytes"] == profile["memory_headroom_bytes"] == 1 << 30
    assert profile["storage_headroom_bytes"] == 768 << 20
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(("counters", "remedy"), [
    ({"cores": 1}, "Lower threads"),
    ({"memory": (3 << 30) - 1}, "Free memory"),
    ({"disk": (256 << 20) - 1}, "Free space"),
    ({"cores": False}, "process resource counters"),
])
def test_profile_resource_holds_suggest_recovery(monkeypatch, capsys, tmp_path, counters, remedy):
    from skeleton.app.cli import run_app_cli

    _observe(monkeypatch, **counters)
    _profile_input(monkeypatch)
    assert run_app_cli(["ai-diagnostics", "--state-dir", str(tmp_path), "--check-profile"]) == 3
    text = capsys.readouterr().out
    assert remedy in text and str(tmp_path) not in text


def test_missing_device_is_never_downgraded_to_standalone_profile(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(diagnostics.ai_preflight, "check_profile", lambda *args: pytest.fail("device missing"))
    checks = _run(capsys, "--state-dir", str(tmp_path / "private-canary"), "--check-profile", expected=3)
    assert set(checks) == {"safeguards"}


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
