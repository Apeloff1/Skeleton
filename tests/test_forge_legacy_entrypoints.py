"""Legacy clients must produce the canonical builder's actual source and evidence."""

import hashlib
from importlib import import_module
import json
import os

import pytest

from skeleton.forge.projector import ProjectExistsError
from skeleton.forge.source_manifest import source_manifest

# Historical directory names aren't valid identifiers in import statements.
builder = import_module("game-builder.full_game_builder")
exporter = import_module("10x.enhanced_godot")
BRIEF = "Rainbell Ridge, a small platformer about rooftop gardens."


def test_original_builder_and_exporter_run_the_canonical_game(tmp_path):
    game = builder.FullGameBuilder().build(BRIEF)
    assert game["ok"], game.get("error")
    assert game["spec"]["genre"] == game["genre"] == "platformer"
    assert game["title"] == game["spec"]["title"]
    assert game["id"] == game["execution_id"]
    assert game["steps"][-1] == {"name": "complete", "output": "100%"}
    assert game["source_manifest"] == source_manifest(game["files"])
    assert sorted(game["files"]) == game["godot_files"]
    assert game["playable"] == game["interactive"]["input_journey_verified"]
    assert not any(game[k] for k in ("local_model", "full_game", "beta_ready"))
    assert "_operator" not in game
    game["files"]["scripts/foreign.gd"] = "should never be installed"
    destination = tmp_path / "project"
    published = exporter.EnhancedGodot().emit(game, destination)
    assert published["ok"] and published["enhanced"], published["error"]
    assert published["playable"] == published["interactive"]["input_journey_verified"]
    assert not published["beta_ready"]
    if os.getenv("SKELETON_GAME_BUILDER_REQUIRE_GODOT") == "1":
        assert game["playable"] and published["playable"]
    assert not (destination / "scripts/foreign.gd").exists()
    receipt = json.loads((destination / "FORGE_MANIFEST.json").read_bytes())
    assert published["files"] == receipt["count"] == len(receipt["files"])
    assert published["project"] == receipt
    assert receipt["meta"]["spec_id"] == game["spec"]["spec_id"]
    assert "scenes/gameplay.tscn" in receipt["files"]
    for name, expected in receipt["sha256"].items():
        assert hashlib.sha256((destination / name).read_bytes()).hexdigest() == expected


def test_no_native_runtime_never_announces_a_playtest(tmp_path, monkeypatch):
    playtest = import_module("skeleton.forge.playtest")
    monkeypatch.setattr(playtest, "resolve_binary", lambda binary: (None, "unavailable", False))
    game = builder.FullGameBuilder().build(BRIEF)
    assert game["ok"] and not game["playable"]
    assert game["playtest"]["status"] == "unavailable"
    target = tmp_path / "original"
    published = exporter.EnhancedGodot().emit({"title": "Ice puzzle"}, target)
    assert published["ok"] and not published["playable"]
    assert published["project"]["meta"]["genre"] == "puzzle"
    original = (target / "project.godot").read_bytes()
    with pytest.raises(ProjectExistsError):
        exporter.EnhancedGodot().emit({"brief": BRIEF}, target)
    assert (target / "project.godot").read_bytes() == original


@pytest.mark.parametrize("brief", ["", "   ", None, {"title": "not a string"}])
def test_malformed_legacy_brief_is_rejected(brief):
    with pytest.raises(ValueError):
        builder.FullGameBuilder().build(brief)


@pytest.mark.parametrize("spec", [
    {}, {"title": "Game", "files": {}}, {"brief": BRIEF, "out": "/other"},
    {"schema_version": "skeleton.game_builder_run.v1", "ok": False, "spec": {"brief": BRIEF}},
])
def test_unsupported_fields_and_failed_runs_cannot_publish(tmp_path, spec):
    target = tmp_path / "unwritten"
    with pytest.raises(ValueError):
        exporter.EnhancedGodot().emit(spec, target)
    assert not target.exists()


def test_compiler_failure_never_exposes_a_partial_game(tmp_path, monkeypatch):
    def fail(*args, **kwargs):
        return {"ok": False, "error": "deadline", "files": {"partial.gd": "bad"}}

    monkeypatch.setattr(builder, "build_playable_game", fail)
    monkeypatch.setattr(exporter, "build_playable_game", fail)
    game = builder.FullGameBuilder().build(BRIEF)
    assert not game["playable"] and not game["ok"] and not game["godot_files"]
    assert game["error"] == "deadline" and game["source_manifest"] is None
    assert "files" not in game
    target = tmp_path / "unwritten"
    result = exporter.EnhancedGodot().emit({"brief": BRIEF}, target)
    assert not result["ok"] and not result["playable"] and result["files"] == 0
    assert result["error"] == "deadline"
    assert not target.exists()
