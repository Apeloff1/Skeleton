"""A decision runs once. A previous context or failed stage cannot authorize a step."""
import hashlib
import json
from unittest.mock import Mock

import pytest

from skeleton.distributed.galaxy.system import GalaxySystem
from skeleton.organism import context_loop, fieldwalk, follow, rotors, runloop, runtime, sleep
from skeleton.organism import next as decisions
from skeleton.organism.operator_cli import run_operator_cli
from skeleton.organism.organismer import Organismer
from skeleton.organism.pulse import pulse


@pytest.fixture
def org(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("SKL_ORGANISM_STATE_ROOT", raising=False)
    return Organismer(root=tmp_path / "active", galaxy=GalaxySystem(), persist=True)


def decide(monkeypatch, code):
    decision = {"kind": "next", "code": code, "why": "test"}
    monkeypatch.setattr(decisions, "hint", lambda *a, **kw: decision)
    return decision


def test_empty_history_and_compact_journal_do_not_force_sleep(org):
    for previous in ([], [{"topic": "map", "G": 1.02}]):
        org.log = previous
        result = context_loop.assess(org)
        assert result["turns"] == len(previous)
        assert not context_loop.should_dream(result)
        assert decisions.hint(org)["why"] != "rot"


@pytest.mark.parametrize("code", ["hold", "tighten", "dream", "bind-source", "invalid"])
def test_maintenance_never_dispatches_or_ticks_a_rotor(org, code, monkeypatch):
    decision = decide(monkeypatch, code)
    dispatch = Mock(side_effect=AssertionError("unexpected runtime dispatch"))
    monkeypatch.setattr(runtime, "dispatch", dispatch)
    result = pulse(org, stimulus="quiet")
    assert result["next"] == decision and result["runtime"] == {}
    assert result["ok"] == int(code != "invalid")
    assert not dispatch.called and org.steps == 0
    assert not (org.root / "chronicle" / "rotors.json").exists()
    if code in {"hold", "tighten", "invalid"}:
        assert not any(p.is_file() for p in org.root.rglob("*"))
    elif code == "dream":
        assert result["acted"]["sleep"]["ran"]
    else:
        assert result["acted"]["seed"]["minted"] > 0


@pytest.mark.parametrize("code", ["hold", "tighten"])
def test_walk_stops_without_rotating_or_publishing_a_plan(org, code, monkeypatch):
    decide(monkeypatch, code)
    report = runloop.walk(org, n=5)
    assert report["stopped"] == code
    assert report["topics"] == [code] and report["n"] == 1
    assert not any(p.is_file() for p in org.root.rglob("*"))


def test_active_walk_runs_one_rotor_and_follow_update_per_step(org, monkeypatch):
    decide(monkeypatch, "pulse")
    phrase = "inspect the chalk ridge"
    original_step = Mock(wraps=org.step)
    monkeypatch.setattr(org, "step", original_step)
    report = runloop.walk(org, n=2, stimulus=phrase)
    assert report["ok"] and report["n"] == 2
    assert len(original_step.call_args_list) == org.steps == 2
    assert all(c.args[0].count(phrase) == 1 for c in original_step.call_args_list)
    assert follow.load(org.root)["seen"] == rotors.load(org.root)["i"] == 2
    assert phrase not in rotors.path(org.root).read_text()
    assert (org.root / "chronicle" / "gov.json").is_file()


@pytest.mark.parametrize("available", [True, False])
def test_repeat_preserves_hint_and_only_claims_available_source(org, monkeypatch, available):
    decision = decide(monkeypatch, "contact")
    monkeypatch.setattr(runloop, "rotate_stimulus", lambda *a, **kw: "repeat")
    runtime.persist({"hash": hashlib.sha256(b"repeat").hexdigest()[:16]}, root=org.root)
    if not available:
        monkeypatch.setattr(fieldwalk, "unbound", lambda root: [])
    card = pulse(org, stimulus="repeat")
    assert card["next"] == decision
    if available:
        assert card["acted"]["rotated"] == 1
        assert follow.load(org.root)["seen"] == org.steps == 1
    else:
        assert card["acted"]["step"] == {"skipped": "ctx-hit"} and org.steps == 0


@pytest.mark.parametrize("flags, expected", [({}, 1), ({"ctx_reused": 1}, 0), ({"reused": 1}, 0)])
def test_only_current_runtime_may_skip_a_step(org, monkeypatch, flags, expected):
    decide(monkeypatch, "pulse")
    from skeleton.organism import context_step
    monkeypatch.setattr(context_step, "last", lambda *a: {"reused": 1})
    monkeypatch.setattr(runtime, "dispatch", lambda *a, **kw: flags)
    monkeypatch.setattr(runloop, "rotate_stimulus", lambda *a, **kw: "  ")
    card = pulse(org, stimulus="  ", persist=False)
    assert card["ok"] == 1 and org.steps == expected and org.persist_on
    assert card["acted"]["stimulus"] == "plan"


def test_runtime_exception_is_not_retried_and_fails_cli(org, monkeypatch, capsys):
    decide(monkeypatch, "pulse")
    dispatch = Mock(side_effect=OSError("sensitive information"))
    monkeypatch.setattr(runtime, "dispatch", dispatch)
    monkeypatch.setattr("skeleton.organism.organismer.live_organismer", lambda: org)
    assert run_operator_cli("pulse", ["signal", "--json"]) == 1
    text = capsys.readouterr().out
    assert "sensitive information" not in text
    card = json.loads(text)
    assert card["runtime"]["error"] == "OSError"
    assert card["acted"]["step"]["skipped"] == "runtime-failed"
    assert dispatch.call_count == 1 and org.steps == 0


def test_rejection_before_stock_cannot_be_cached_as_success(org, monkeypatch):
    decide(monkeypatch, "pulse")
    stage = Mock(return_value={"ok": 0})
    monkeypatch.setattr(runtime, "_stage", stage)
    report = runloop.walk(org, n=4)
    assert report["stopped"] == "error" and report["n"] == 1 and report["ok"] == 0
    assert stage.call_count == 1 and org.steps == 0
    assert not runtime.last(org.root).get("hash")


def test_step_failure_stops_walk_and_restores_persistence(org, monkeypatch):
    decide(monkeypatch, "pulse")
    monkeypatch.setattr(org, "step", Mock(return_value={"ok": 0, "error": "OSError"}))
    report = runloop.walk(org, n=3, persist=False)
    assert org.persist_on and report["ok"] == 0 and report["n"] == 1
    assert report["stopped"] == "error"


def test_sleep_cadence_survives_restart_and_legacy_state(org):
    org.steps = 12
    sleep.cycle(org, force=True)
    resumed = Organismer(root=org.root, galaxy=GalaxySystem(), persist=True)
    assert resumed.last_dream_step == 12 and not sleep.due(resumed, cadence=4)
    state = org.root / "organism" / "state.json"
    data = json.loads(state.read_text())
    data.pop("last_dream_step")
    state.write_text(json.dumps(data))
    legacy = Organismer(root=org.root, galaxy=GalaxySystem(), persist=True)
    assert legacy.last_dream_step == 0 and sleep.due(legacy, cadence=4)


def test_default_vault_respects_private_state_root(tmp_path, monkeypatch):
    from skeleton.distributed.galaxy import vault
    private = tmp_path / "data"
    private.mkdir(mode=0o700)
    monkeypatch.setenv("SKL_ORGANISM_STATE_ROOT", str(private))
    assert vault.load() == [] and not (private / "organism").exists()
    vault.dump(GalaxySystem().mesh)
    assert (private / "organism" / "vault.ccl").is_file()


def test_legacy_explicit_vault_is_read_only_and_isolated(tmp_path):
    from skeleton.distributed.galaxy import vault
    old = tmp_path / "skeleton" / "acquired" / "galaxy" / "vault.ccl"
    old.parent.mkdir(parents=True)
    old.write_text("T0_FLASH|capture|plan|0.8|\n")
    assert vault.load(root=tmp_path)
    assert not vault.load(root=tmp_path / "other")
    vault.dump(GalaxySystem().mesh, root=tmp_path)
    assert vault.load(root=tmp_path) == []
    assert "plan" in old.read_text()


def test_previous_rotor_file_cannot_replay_raw_operator_cue(org):
    rotors.path(org.root).write_text(json.dumps({"i": 2, "cue": "private signal"}))
    assert "private signal" not in rotors.card(org.root)["cue"]
