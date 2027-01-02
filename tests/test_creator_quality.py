"""Rebuild real offline games. Supplemental evidence here is test data only."""
from hashlib import sha256
import json

import pytest

from skeleton.app import creator_design, creator_quality, jeeves_expedition_run, jeeves_studio_tools
from skeleton.app.cli import run_app_cli
from skeleton.app.creator_desktop import JEEVES
from skeleton.app.offline_cli import main as offline


def test_default_checks_bind_a_reproducible_game_and_hold_for_real_evidence(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    result = creator_quality.review(authorized=True, challenge=True)
    game = jeeves_expedition_run.from_fields({k: str(v) for k, v in jeeves_studio_tools._DEFAULTS.items()})
    assert result["source_sha256"] == sha256(jeeves_studio_tools._archive(game, native=True)).hexdigest()
    assert len(result["gates"]) == 13
    assert {k for k, ok in result["gates"].items() if not ok} == {
        "performance", "rights", "accessibility", "controls", "resources",
    }
    assert result["simulation"]["extracted"] and result["simulation"]["rooms"] == len(game["rooms"])
    assert result["simulation"]["solution_moves"] == sum(len(r["route"]) for r in game["rooms"])
    assert result["dragon"] is None and not result["candidate_passed"]
    assert not result["native_executed"] and not result["release_certified"]
    assert result["edits"] == 0 and not list(tmp_path.iterdir())
    assert [r["operation"] for r in result["receipts"]] == ["game.quality.audit", "game.quality.repair.plan"]
    assert {t["owner"] for t in result["tasks"] if t["gate"] == "rights"} == {"human_rights_reviewer"}


@pytest.mark.parametrize("contract", ["classic", "boss_only", "seeded"])
def test_saved_route_and_zip_match_and_tampering_is_refused(tmp_path, contract):
    settings = dict(jeeves_studio_tools._DEFAULTS, seed=314, contract=contract, rooms=2, size="compact")
    fields = {k: str(v) for k, v in settings.items()}
    design, archive, save = (tmp_path / name for name in ("project.json", "play.zip", "run.json"))
    creator_design.save(design, JEEVES, fields)
    game = jeeves_expedition_run.from_fields(fields)
    moves = game["rooms"][0]["route"]
    archive.write_bytes(jeeves_studio_tools._archive(game, native=True, moves=moves))
    save.write_text(json.dumps(jeeves_expedition_run.checkpoint(game, moves)))
    result = creator_quality.review(save, authorized=True)
    assert result == creator_quality.review(archive, authorized=True)
    assert result["simulation"]["saved_moves"] == len(moves)
    assert result["simulation"]["rooms"] == 2 and result["gates"]["world"]
    assert result["source_sha256"] != creator_quality.review(design, authorized=True)["source_sha256"]
    archive.write_bytes(archive.read_bytes() + b"extra")
    with pytest.raises(ValueError):
        creator_quality.review(archive, authorized=True)
    save.write_text(json.dumps(jeeves_expedition_run.checkpoint(game, "X")))
    with pytest.raises(ValueError):
        creator_quality.review(save, authorized=True)


@pytest.mark.parametrize("tier,count", [
    ("deep", 13), ("frontier", 20), ("complete", 27), ("advanced", 34), ("expanded", 84),
])
def test_real_owner_challenges_all_requested_gates_with_simulated_observations(tmp_path, tier, count):
    # The unit-test evidence exercises validator contracts only. None of it is
    # shipped by the app as a native run, operator decision or release signature.
    from skeleton.testing.test_game_production_expanded_quality import candidate

    fixture = candidate()
    observations = {k: fixture[k] for k in ("source_sha256", "frames", "sources", "envelopes",
                                             "screens", "profiles", "frontier", "studio")}
    digest = creator_quality.review(authorized=True)["source_sha256"]
    evidence = tmp_path / "test.json"
    raw = json.dumps(observations).replace("a" * 64, digest)
    evidence.write_text(raw)
    result = creator_quality.review(authorized=True, evidence=evidence, suite=tier, challenge=True)
    assert all(result["gates"].values()) and len(result["gates"]) == count
    assert result["dragon"]["rejected_count"] == count
    assert result["candidate_passed"] and not result["tasks"]
    assert not result["observations_authenticated"] and not result["release_certified"]
    assert result["source_sha256"] == digest and evidence.read_text() == raw
    changed = json.loads(raw)
    changed["frames"][0]["draw_calls"] = 4000
    evidence.write_text(json.dumps(changed))
    held = creator_quality.review(authorized=True, evidence=evidence, suite=tier, challenge=True)
    assert not held["candidate_passed"] and held["dragon"] is None
    assert held["tasks"][0]["code"] == "draw_budget"


def test_cannot_replace_source_or_supply_commands_paths_grants_or_reports(tmp_path):
    data = tmp_path / "input.json"
    digest = creator_quality.review(authorized=True)["source_sha256"]
    for key in ("world", "assets", "design", "campaign", "session", "package", "builds", "operation",
                "payload", "approved", "candidate_passed", "owner", "path", "release_certified", "report"):
        data.write_text(json.dumps({"source_sha256": digest, key: True}))
        with pytest.raises(ValueError):
            creator_quality.review(authorized=True, evidence=data)
    for text in ('{"source_sha256":"' + digest + '","frames":[],"frames":[]}',
                 '{"source_sha256":"' + digest + '","frames":[NaN]}',
                 '{"source_sha256":"' + "0" * 64 + '","frames":[]}', " " * (256 * 1024 + 1)):
        data.write_text(text)
        with pytest.raises(ValueError):
            creator_quality.review(authorized=True, evidence=data)
    with pytest.raises(ValueError):
        creator_quality.review(authorized=True, suite="expanded")


def test_challenger_cannot_report_success_for_an_incomplete_rejection(monkeypatch, tmp_path):
    from skeleton.testing.test_game_production_deep_quality import candidate
    from skeleton.jeeves import game_production_quality_tools as tools

    source = candidate()
    data = tmp_path / "evidence.json"
    observations = {k: source[k] for k in ("frames", "sources", "envelopes", "screens", "profiles")}
    data.write_text(json.dumps(dict(observations, source_sha256=creator_quality.review(authorized=True)["source_sha256"])))
    monkeypatch.setattr(tools, "challenge_quality_verifiers", lambda _: {"attacks": [{"rejected": True}]})
    with pytest.raises(ValueError, match="Dragon"):
        creator_quality.review(evidence=data, authorized=True, challenge=True)


def test_operator_grant_and_limits_checked_before_open(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("unauthorized access")

    monkeypatch.setattr(creator_quality, "_candidate", unexpected)
    for granted in (False, 1, "yes"):
        with pytest.raises(PermissionError):
            creator_quality.review(authorized=granted)
    for options in ({"limit": 0}, {"limit": True}, {"limit": 65}, {"challenge": 1}, {"suite": "record"}):
        with pytest.raises(ValueError):
            creator_quality.review(authorized=True, **options)


@pytest.mark.parametrize("entry", [run_app_cli, offline])
def test_cli_and_console_read_only_fail_closed(entry, capsys):
    assert entry(["quality-lab"]) == 2
    assert "--trusted-local-operator" in capsys.readouterr().err
    options = ["quality-lab", "--trusted-local-operator", "--limit", "2"]
    assert entry([*options, "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert len(result["tasks"]) == 2 < result["findings_count"]
    assert entry([*options, "--require-clean"]) == 1
    assert result["source_sha256"] in capsys.readouterr().out
    assert entry([*options, "--challenge"]) == 1
    assert "needs a clean candidate" in capsys.readouterr().out
    assert entry([*options, "--suite", "expanded"]) == 2
