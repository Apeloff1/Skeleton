"""Local template and signed-library projects through the consolidated CLI."""
from hashlib import sha256
import json
from zipfile import ZipFile

import pytest

from skeleton.app import dragon_tools
from skeleton.app.cli import run_app_cli
from tests.test_dragon_delivery import NOW, setup_knowledge


TRUST = "--trusted-local-operator"
ORIGINAL = ["--original", TRUST]


def invoke(capsys, *args, status=0):
    assert run_app_cli(["dragon-game", "--json", *args]) == status
    output = capsys.readouterr()
    if status:
        assert not output.out and "private-file" not in output.err
        return json.loads(output.err)["error"]
    assert not output.err
    return json.loads(output.out)


def export(capsys, args, plan, target, status=0):
    return invoke(capsys, *args, "--accept-plan", plan["plan_digest"], "--out", str(target), status=status)


def test_reviewed_controls_require_current_approval_and_never_publish_sources(tmp_path, capsys, monkeypatch):
    database = tmp_path / "library.sqlite"
    store, delivery, review = setup_knowledge(database)
    monkeypatch.setattr(dragon_tools, "time", lambda: NOW + 2)
    args = [TRUST, "--database", str(database), "--query", "movement", "--owner", "alice"]
    target = tmp_path / "local.zip"
    with store:
        before = store.db.execute("PRAGMA data_version").fetchone()
        plan = invoke(capsys, *args)
        assert plan["suggested_control"] == "dash"
        assert plan["guidance"]["independent_groups"] == 2
        refs = plan["guidance"]["references"]
        assert len(refs) == 2
        assert all(ref["matched_terms"] == ["movement"] and ref["score"] > 0 for ref in refs)
        assert all(ref["review_digest"] == review["digest"] for ref in refs)
        assert not plan["training_authorized"] and not plan["release_authorized"]
        assert not target.exists() and not plan["exported"]
        saved = export(capsys, args, plan, target)
        assert saved == {**plan, "exported": True}
        assert store.db.execute("PRAGMA data_version").fetchone() == before
        assert sha256(target.read_bytes()).hexdigest() == plan["archive_sha256"]
        with ZipFile(target) as archive:
            assert archive.testzip() is None
            scene = json.loads(archive.read("scene.json"))
            assert "dash" in scene["mechanics"] and not scene["knowledge_refs"]
            assert b'scene.mechanics.includes("dash")' in archive.read("index.html")
            assert b"Play Preview" in archive.read("studio.html")
            assert b"data:image/svg+xml;base64," in archive.read("studio.html")
            assert b"data:audio/wav;base64," in archive.read("studio.html")
            assert archive.read("assets/hero.svg").startswith(b"<svg")
            for name in archive.namelist():
                for private in (b"alice", b"example.org", b"source-a", b"measured collision"):
                    assert private not in archive.read(name)
        denied = tmp_path / "private-file.zip"
        assert "independent" in export(capsys, [*args[:-1], "bob"], plan, denied, status=2)
        monkeypatch.setattr(dragon_tools, "time", lambda: NOW + 3600)
        assert "independent" in export(capsys, args, plan, denied, status=2)
        delivery.pyramid.revoke("alice", review["digest"], reason="changed_source",
                                now=NOW + 3, authorized=True, trusted_worker=True)
        monkeypatch.setattr(dragon_tools, "time", lambda: NOW + 4)
        assert "independent" in export(capsys, args, plan, denied, status=2)
        assert not denied.exists()


def test_room_project_is_pinned_and_never_overwrites(tmp_path, capsys):
    args = [*ORIGINAL, "--genre", "exploration", "--rooms", "20", "--theme", "ice",
            "--pickups", "17", "--enemies", "5", "--seed", "41"]
    plan = invoke(capsys, *args)
    assert plan["rooms"] == 20 and plan["guidance"] is None and plan["route_tiles"] > 1
    assert not list(tmp_path.iterdir())
    target = tmp_path / "private-file.zip"
    assert "differs" in export(capsys, [*args, "--title", "Changed"], plan, target, status=2)
    assert not target.exists()
    saved = export(capsys, args, plan, target)
    assert saved["bytes"] == target.stat().st_size <= 512 * 1024
    with ZipFile(target) as archive:
        scene = json.loads(archive.read("scene.json"))
        assert scene["genre"] == "exploration" and scene["blueprint"] == plan["blueprint"]
        roles = [item["type"] for item in scene["entities"]]
        assert roles.count("collectible") == 17 and roles.count("enemy") == 5
        assert json.loads(archive.read("build-report.json"))["theme"] == "ice"
    target.write_bytes(b"keep")
    assert "exists" in export(capsys, args, plan, target, status=2)
    assert target.read_bytes() == b"keep" and list(tmp_path.iterdir()) == [target]


def test_feedback_is_bound_to_the_level_and_changes_playable_physics(tmp_path, capsys):
    args = [*ORIGINAL, "--genre", "action"]
    plan = invoke(capsys, *args)
    log = tmp_path / "private-file.json"
    log.write_text(json.dumps({
        "schema": "skeleton.original_game.telemetry.v1", "blueprint": plan["blueprint"],
        "events": [{"event": event, "second": n, "x": 10, "y": 20}
                   for n, event in enumerate(("spawn", "damage", "retry", "damage"))],
    }))
    args.extend(["--feedback", str(log)])
    assert "exact" in invoke(capsys, *args, "--seed", "19", status=2)
    tuned = invoke(capsys, *args)
    assert "adaptive_movement_and_jump_margin" in tuned["feedback"]["changes"]
    assert tuned["blueprint"] != plan["blueprint"]
    target = tmp_path / "tuned.zip"
    export(capsys, args, tuned, target)
    with ZipFile(target) as archive:
        scene = json.loads(archive.read("scene.json"))
        assert scene["physics"]["move_speed"] > 5.5 and scene["physics"]["gravity"] < 25
        assert tuned["blueprint"].encode() in archive.read("index.html")
    log.write_bytes(b" " * 3_000_001)
    invoke(capsys, *args, status=2)


@pytest.mark.parametrize("options", [
    ["--original"], [*ORIGINAL, "--owner", "alice"], [*ORIGINAL, "--query", "movement"],
    [*ORIGINAL, "--seed", "-1"], [*ORIGINAL, "--rooms", "2"], [*ORIGINAL, "--enemies", "13"],
    [*ORIGINAL, "--genre", "exploration", "--rooms", "21"], [*ORIGINAL, "--pickups", "41"],
    [*ORIGINAL, "--title", "</script>"], [*ORIGINAL, "--accept-plan", "0" * 64],
])
def test_reject_invalid_options(capsys, options):
    invoke(capsys, *options, status=2)


def test_never_create_missing_library_or_export_without_review(capsys, tmp_path):
    path = tmp_path / "private-file"
    invoke(capsys, TRUST, "--database", str(path), "--owner", "alice", "--query", "movement", status=2)
    invoke(capsys, *ORIGINAL, "--out", str(path.with_suffix(".zip")), status=2)
    assert not list(tmp_path.iterdir())


def test_offline_runtime_hazard_victory_once_and_full_restart(tmp_path):
    """Execute generated JS without browser, network or imported scripts."""
    import shutil
    import subprocess
    from skeleton.ai.webcrawler.game_scale_integration import build_enhanced_game
    from skeleton.ai.webcrawler.game_scale_world import generate_world_region, world_region_to_blueprint

    node = shutil.which("node")
    if not node:
        pytest.skip("the headless JavaScript check requires Node")
    region = generate_world_region("Crossing", rooms=3, seed=45)
    level = world_region_to_blueprint(region, title="Crossing", seed=45)
    game = build_enhanced_game(level)
    source = game.html.partition("<script>")[2].partition("</script>")[0]
    harness = """
const assert=require("node:assert/strict");
function addEventListener(){}
function requestAnimationFrame(){}
class Image{}
class Audio{cloneNode(){return this} play(){}}
const document={addEventListener,querySelectorAll(){return []},getElementById(){return {getContext(){return {}}}}};
"""
    exercise = """
const spawn=scene.entities.find(e=>e.type==="player");
scene.entities.push({...spawn,type:"hazard"});
restart();
state.player.invincible=0;
updateGameState();
assert.equal(state.lives,scene.physics.max_lives-1);
state.player.x=state.goal.x;
state.player.y=state.goal.y;
updateGameState();
updateGameState();
assert.equal(state.won,true);
assert.equal(gameTelemetry.events.filter(e=>e.event==="victory").length,1);
combatRuntime.ammo=0;
combatRuntime.defeated=10;
restart();
assert.equal(combatRuntime.ammo,12);
assert.equal(combatRuntime.defeated,0);
assert.equal(state.won,false);
"""
    script = tmp_path / "game.cjs"
    script.write_text(harness + source + exercise, encoding="utf-8")
    subprocess.run([node, str(script)], check=True, timeout=15)
