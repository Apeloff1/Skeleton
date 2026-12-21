"""Live Forge game acceptance, distinct from the static CoreLoop startup proof.

Native cases run the actual installed Godot and the emitted input replay. Set
SKELETON_GAME_BUILDER_REQUIRE_GODOT=1 in a native CI job to make absence fail.
These cases do not establish framebuffer, device-controller or release quality.
"""
from __future__ import annotations

import base64
from io import BytesIO
import json
import wave
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

import pytest

from skeleton.audio.original_synthesis import SoundPatch, synthesize
from skeleton.forge.game_builder import build_playable_game
from skeleton.forge.game_design_spec import GOLDEN_BRIEFS, compile_brief
from skeleton.forge.gdscript_check import check_files
from skeleton.forge.genre_project import CORE_LOOP_GD, attach_genre
from skeleton.forge.playable_runtime import (
    INTERACTIVE_SCHEMA, RUNTIME_PATH, SCENE_PATH, SMOKE_PATH,
    attach_playable, runtime_manifest,
)
from skeleton.forge.playtest import scan_log


LIVE_GENRES = ["top_down_shooter", "platformer", "rpg_roguelike", "puzzle"]


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    root = tmp_path_factory.mktemp("forge-interactive")
    results = {}
    for item in GOLDEN_BRIEFS:
        destination = root / item["genre"]
        result = build_playable_game(item["brief"], playtest_mode="off", out=str(destination))
        assert result["ok"] is True, result.get("error") or result.get("check")
        results[item["genre"]] = (result, destination)
    return results


@pytest.fixture(scope="module")
def godot():
    selected = os.environ.get("SKELETON_GODOT_BIN") or shutil.which("godot4") or shutil.which("godot")
    required = os.environ.get("SKELETON_GAME_BUILDER_REQUIRE_GODOT") == "1"
    if not selected or not Path(selected).is_file():
        if required:
            pytest.fail("native Forge acceptance requires an installed Godot 4 binary")
        pytest.skip("native Godot not installed; interactive source is not qualified by this skip")
    version = subprocess.run([selected, "--version"], capture_output=True, text=True, timeout=10, check=False)
    assert version.returncode == 0 and version.stdout.strip().startswith("4."), version.stdout + version.stderr
    return selected


def engine(binary: str, project: Path, *arguments: str) -> str:
    with tempfile.TemporaryDirectory(prefix="forge-interactive-private-") as private:
        completed = subprocess.run(
            [binary, "--headless", "--path", str(project), *arguments],
            capture_output=True, text=True, timeout=90, check=False,
            env={**os.environ, "GODOT_SILENCE_ROOT_WARNING": "1",
                 "XDG_DATA_HOME": private, "SKELETON_FORGE_NATIVE_PROOF": "1"},
        )
    output = completed.stdout + completed.stderr
    assert completed.returncode == 0, output[-14000:]
    assert not scan_log(output), output[-14000:]
    return output


@pytest.mark.parametrize("genre", LIVE_GENRES)
def test_generated_main_scene_is_live_and_preserves_existing_content_proof(built, genre):
    result, destination = built[genre]
    files = result["files"]
    assert not check_files(files)
    assert f'run/main_scene="res://{SCENE_PATH}"' in files["project.godot"]
    assert files["scripts/autoloads/core_loop.gd"] == CORE_LOOP_GD
    assert RUNTIME_PATH in files and SMOKE_PATH in files
    manifest = json.loads(files["data/interactive_runtime.json"])
    assert manifest["schema"] == INTERACTIVE_SCHEMA
    assert manifest["genre"] == genre
    assert manifest["external_assets"] is False
    assert "input_journey_verified" not in manifest
    assert json.loads(files["data/design_spec.json"]) == result["spec"]
    assert (destination / SCENE_PATH).is_file()
    # Reattachment is deterministic and preserves one main scene and the
    # exact original spec identity; a repair never creates a parallel project.
    assert attach_genre(files, result["spec"], result["content"]) == files


@pytest.mark.parametrize("theme", ["moss", "ember", "neon", "frost"])
def test_generated_effects_match_offline_synthesizer_and_portable_receipts(theme):
    spec = compile_brief(f"A small platformer. Theme: {theme}.")
    files = attach_playable({"project.godot": 'config_version=5\nconfig/name="Forge"\nrun/main_scene="res://start.tscn"\n'}, spec)
    text = files["data/forge_sounds.json"]
    assert len(text.encode("utf-8")) <= 32768
    bank = json.loads(text)
    assert bank["theme"] == theme and bank["schema"] == 1
    assert set(bank["cues"]) == {"reward", "hit", "attack", "jump", "won", "lost"}
    for cue in bank["cues"].values():
        sound = synthesize(SoundPatch.from_mapping(cue["patch"]))
        assert cue["receipt"] == sound.receipt()
        assert sound.patch.license == "CC0-1.0"
        pcm = base64.b64decode(cue["pcm"], validate=True)
        assert any(pcm) and 0 < len(pcm) <= 5120
        with wave.open(BytesIO(sound.wav_bytes), "rb") as source:
            assert (source.getframerate(), source.getsampwidth(), source.getnchannels()) == (8000, 2, 1)
            assert source.readframes(source.getnframes()) == pcm


@pytest.mark.parametrize("genre", LIVE_GENRES)
def test_exported_title_and_guide_match_the_accepted_design(built, genre):
    result, _ = built[genre]
    files = result["files"]
    manifest = json.loads(files["data/interactive_runtime.json"])
    title = result["spec"]["title"]
    assert f'config/name="{title}"' in files["project.godot"]
    assert files["PLAY.md"].startswith("# " + title + "\n")
    assert all(line in files["PLAY.md"] for line in manifest["guide"].values())
    assert ("dash" in manifest["controls"]) == (genre in {"rpg_roguelike", "top_down_shooter"})
    if genre == "platformer":
        assert "at least 5 crystals" in files["PLAY.md"]
        assert "const GEM_GOAL: int = 5" in files[RUNTIME_PATH]
    else:
        assert "crystals" not in files["PLAY.md"]
    if genre == "top_down_shooter":
        for scope, waves in (("small", 3), ("large", 4)):
            guide = runtime_manifest({**result["spec"], "scope": scope})["guide"]
            assert f"{waves} waves" in guide["goal"]


def test_project_name_never_accepts_settings_or_ambiguous_projects(built):
    result, _ = built["platformer"]
    spec = {**result["spec"], "title": 'Dawn"\n[autoload]\nOther="*res://not_allowed.gd'}
    files = attach_playable(result["files"], spec)
    project = files["project.godot"]
    assert project.count("[autoload]") == project.count("config/name=") == 1
    assert 'Other=' not in project and 'res://not_allowed.gd' not in project
    assert files[RUNTIME_PATH] == result["files"][RUNTIME_PATH]
    for duplicate in ('run/main_scene="res://extra.tscn"', 'config/name="Another"'):
        with pytest.raises(ValueError):
            attach_playable({**files, "project.godot": project + "\n" + duplicate + "\n"}, spec)


@pytest.mark.parametrize("genre", LIVE_GENRES)
def test_real_godot_field_guide_and_focus_loss_freeze_player_and_clock(built, godot, genre):
    result, destination = built[genre]
    script = destination / "scripts/runtime/guide_acceptance.gd"
    script.write_text('''extends SceneTree
func _initialize() -> void:
    call_deferred("_run")

func _run() -> void:
    change_scene_to_file("res://scenes/gameplay.tscn")
    await process_frame
    await physics_frame
    var game: Node2D = current_scene
    assert(game.title == ProjectSettings.get_setting("application/config/name"))
    assert(str(game.guide["goal"]).length() > 0)
    var key := InputEventKey.new()
    key.physical_keycode = KEY_H
    assert(InputMap.action_has_event("forge_pause", key))
    key.physical_keycode = KEY_M
    assert(InputMap.action_has_event("forge_effects", key))
    game.notification(Node.NOTIFICATION_APPLICATION_FOCUS_OUT)
    assert(game.paused and not game.reduced_effects)
    assert(game.emitters.size() == 3)
    for emitter: Dictionary in game.content["vfx"]:
        var key_name: String = emitter["emitter_id"].get_slice("-", 0)
        var budget: Dictionary = game.emitters[key_name]
        assert(budget["limit"] == emitter["max_particles"])
        assert(is_equal_approx(budget["life"] * 1000, emitter["lifetime_ms"]))
        game._burst(game.player, Color.WHITE, 999, key_name)
        game._burst(game.player, Color.WHITE, 999, key_name)
    assert(game.particles.size() == 144)
    var location: Vector2 = game.player
    var clock: float = game.elapsed
    var state: Dictionary = game.profile.duplicate(true)
    Input.action_press("forge_right")
    Input.action_press("forge_effects")
    await physics_frame
    Input.action_release("forge_effects")
    await physics_frame
    assert(game.reduced_effects and game.profile == state)
    game._burst(game.player, Color.WHITE, 16)
    assert(game.particles.is_empty())
    assert(game.paused and game.elapsed == clock and game.player == location)
    game.notification(Node.NOTIFICATION_APPLICATION_FOCUS_IN)
    assert(game.paused)
    Input.action_press("forge_pause")
    await physics_frame
    Input.action_release("forge_pause")
    await physics_frame
    Input.action_release("forge_right")
    assert(not game.paused and game.elapsed > clock and game.reduced_effects)
    Input.action_press("forge_restart")
    await physics_frame
    Input.action_release("forge_restart")
    await physics_frame
    assert(game.reduced_effects and not game.paused)
    print("GUIDE_OK ", game.title)
    quit(0)
''')
    output = engine(godot, destination, "--fixed-fps", "60", "--quit-after", "120",
                    "--script", "res://scripts/runtime/guide_acceptance.gd")
    assert "GUIDE_OK " + result["spec"]["title"] in output


def test_runtime_manifest_consumes_only_closed_validated_gameplay_data():
    spec = compile_brief("A small platformer. Theme: frost. Difficulty: hard. Player speed: 300.")
    manifest = runtime_manifest(spec)
    assert manifest["gameplay"]["theme"] == "frost"
    assert manifest["gameplay"]["difficulty"] == "hard"
    assert manifest["gameplay"]["player_speed"] == 300
    for invalid in ({**manifest["gameplay"], "player_speed": True},
                    {**manifest["gameplay"], "theme": "load external code"},
                    {**manifest["gameplay"], "script": "res://foreign.gd"}):
        with pytest.raises(ValueError):
            runtime_manifest({**spec, "gameplay": invalid})
    legacy = dict(spec)
    legacy.pop("gameplay", None)
    assert runtime_manifest(legacy)["gameplay"]["player_speed"] == 230


def test_live_attachment_rejects_unknown_genre_and_missing_main_scene():
    spec = compile_brief("A small top-down shooter")
    with pytest.raises(ValueError):
        runtime_manifest({**spec, "genre": "remote-script"})
    with pytest.raises(ValueError):
        attach_playable({"project.godot": "config_version=5\n"}, spec)


@pytest.mark.parametrize("genre", LIVE_GENRES)
def test_real_godot_input_playthrough_wins_pauses_and_restarts(built, godot, genre):
    _, destination = built[genre]
    engine(godot, destination, "--import")
    output = engine(godot, destination, "--fixed-fps", "60", "--script", "res://" + SMOKE_PATH)
    assert "ObjectDB instances were leaked" not in output, output[-1200:]
    lines = [line.split("FORGE_INTERACTIVE_OK ", 1)[1] for line in output.splitlines()
             if line.startswith("FORGE_INTERACTIVE_OK ")]
    assert len(lines) == 1, output
    receipt = json.loads(lines[0])
    assert receipt["genre"] == genre and receipt["phase"] == "won"
    assert receipt["input_frames"] >= 20 and receipt["movement_distance"] > 100
    assert receipt["pause_verified"] is True and receipt["restart_verified"] is True
    assert receipt["sound_controls_verified"] is True and receipt["cues_started"] > 1
    if genre == "platformer":
        assert receipt["jumps"] > 0 and receipt["collected"] >= 5
    elif genre == "puzzle":
        result, _ = built[genre]
        assert receipt["mistakes"] == 0 and receipt["puzzle_solved"] is True
        assert receipt["activations"] == result["content"]["puzzle"]["moves"]
        assert receipt["room"] == len(result["content"]["puzzle"]["rooms"])
    else:
        assert receipt["shots"] > 0 and receipt["defeated"] >= 3


@pytest.mark.parametrize("genre", LIVE_GENRES)
def test_real_godot_boot_never_autocompletes_the_live_game(built, godot, genre):
    _, destination = built[genre]
    output = engine(godot, destination, "--fixed-fps", "60", "--quit-after", "60")
    assert "CORE_LOOP_OK genre=" + genre in output
    assert "FORGE_INTERACTIVE_OK" not in output
    assert "FORGE_GAMEPLAY_RESULT" not in output


def test_real_platformer_missing_jumps_loses_and_restart_recovers(built, godot):
    _, destination = built["platformer"]
    script = destination / "scripts/runtime/loss_acceptance.gd"
    script.write_text('''extends SceneTree
func _initialize() -> void:
    call_deferred("_run")
func _run() -> void:
    change_scene_to_file("res://scenes/gameplay.tscn")
    await process_frame
    await physics_frame
    var game: Node2D = current_scene
    Input.action_press("forge_right")
    for frame: int in range(3600):
        await physics_frame
        if str(game.phase) == "lost":
            break
    Input.action_release("forge_right")
    if str(game.phase) != "lost" or float(game.hp) > 0.0:
        push_error("ordinary movement without jumps did not lose")
        quit(1)
        return
    Input.action_press("forge_restart")
    await physics_frame
    Input.action_release("forge_restart")
    await physics_frame
    if str(game.phase) != "playing" or float(game.hp) != 100.0:
        push_error("restart did not recover from a genuine loss")
        quit(1)
        return
    print("FORGE_LOSS_RESTART_OK")
    quit(0)
''')
    output = engine(godot, destination, "--fixed-fps", "60", "--script", "res://scripts/runtime/loss_acceptance.gd")
    assert "FORGE_GAMEPLAY_RESULT genre=platformer outcome=lost" in output
    assert "FORGE_LOSS_RESTART_OK" in output


_PUZZLE_ACCEPTANCE = '''extends SceneTree
## Wrong pads cost vitality and reset progress; repeated mistakes lose; restart recovers.
func _initialize() -> void:
    call_deferred("_run")

func _press(game: Node2D) -> void:
    Input.action_press("forge_interact")
    await physics_frame
    Input.action_release("forge_interact")
    await physics_frame

func _walk_to(game: Node2D, target: Vector2) -> void:
    for frame: int in range(600):
        var direction: Vector2 = target - Vector2(game.player)
        for action: String in ["forge_left", "forge_right", "forge_up", "forge_down"]:
            Input.action_release(action)
        if direction.length() < 12.0:
            break
        if direction.x > 8.0:
            Input.action_press("forge_right")
        elif direction.x < -8.0:
            Input.action_press("forge_left")
        if direction.y > 8.0:
            Input.action_press("forge_down")
        elif direction.y < -8.0:
            Input.action_press("forge_up")
        await physics_frame
    for action: String in ["forge_left", "forge_right", "forge_up", "forge_down"]:
        Input.action_release(action)
    for settle: int in range(10):
        await physics_frame

func _run() -> void:
    change_scene_to_file("res://scenes/gameplay.tscn")
    await process_frame
    await physics_frame
    var game: Node2D = current_scene
    var first: int = int(game.puzzle_order[0])
    var wrong: int = (first + 1) % game.pads.size()
    if game.puzzle_order.size() > 1 and int(game.puzzle_order[1]) == wrong:
        wrong = int(game.puzzle_order[1])
    await _walk_to(game, Vector2(game.pads[first]["pos"]))
    await _press(game)
    if int(game.puzzle_progress) != 1:
        push_error("correct pad did not advance the sequence")
        quit(1)
        return
    var decoy: int = -1
    for index: int in range(game.pads.size()):
        if index != int(game.puzzle_order[1]) and not bool(game.pads[index]["lit"]):
            decoy = index
            break
    await _walk_to(game, Vector2(game.pads[decoy]["pos"]))
    var before: float = float(game.hp)
    await _press(game)
    if int(game.puzzle_progress) != 0 or int(game.mistakes) != 1 or float(game.hp) >= before:
        push_error("wrong pad did not reset progress and cost vitality")
        quit(1)
        return
    for attempt: int in range(40):
        if str(game.phase) == "lost":
            break
        await _press(game)
    if str(game.phase) != "lost" or float(game.hp) > 0.0:
        push_error("repeated wrong pads did not lose")
        quit(1)
        return
    Input.action_press("forge_restart")
    await physics_frame
    Input.action_release("forge_restart")
    await physics_frame
    if str(game.phase) != "playing" or float(game.hp) != 100.0 or int(game.mistakes) != 0 or int(game.puzzle_progress) != 0:
        push_error("restart did not recover the puzzle from a genuine loss")
        quit(1)
        return
    print("FORGE_PUZZLE_ACCEPTANCE_OK")
    quit(0)
'''


def test_real_puzzle_wrong_pads_reset_cost_vitality_lose_and_restart(built, godot):
    _, destination = built["puzzle"]
    script = destination / "scripts/runtime/puzzle_acceptance.gd"
    script.write_text(_PUZZLE_ACCEPTANCE)
    engine(godot, destination, "--import")
    output = engine(godot, destination, "--fixed-fps", "60", "--script", "res://scripts/runtime/puzzle_acceptance.gd")
    assert "FORGE_GAMEPLAY_RESULT genre=puzzle outcome=lost" in output
    assert "FORGE_PUZZLE_ACCEPTANCE_OK" in output


def test_live_loadouts_consume_emitted_recipes_and_freeze_venting_on_pause(built, godot):
    result, destination = built["top_down_shooter"]
    assert "loadout" in runtime_manifest(result["spec"])["controls"]
    script = destination / "scripts/runtime/weapon_acceptance.gd"
    script.write_text('''extends SceneTree
func _initialize() -> void:
    call_deferred("_run")

func _press(action: String) -> void:
    Input.action_press(action)
    await physics_frame
    Input.action_release(action)
    await physics_frame

func _run() -> void:
    change_scene_to_file("res://scenes/gameplay.tscn")
    await process_frame
    await physics_frame
    var game: Node2D = current_scene
    var manager: Node = root.get_node("ForgeManager")
    var heat: Node = root.get_node("HeatSystem")
    var state: Node = root.get_node("GameState")
    assert(state.current_room == game.content["levels"][0]["id"])
    assert(state.phase == state.RunPhase.RUNNING)
    assert(game.enemies[0]["loot"] == game.content["encounters"][0]["loot"])
    for index: int in [1, 2, 0]:
        while game.shot_timer > 0:
            await physics_frame
        await _press("forge_weapon_%d" % (index + 1))
        assert(manager.current_weapon == manager.known_recipes[index])
        await _press("forge_fire")
        var projectile: Dictionary = game.bullets.back()
        assert(projectile["damage"] == manager.current_weapon["damage"])
        assert(projectile["pulse"] == (index == 2))
        assert(game.shot_timer > 60.0 / manager.current_weapon["rpm"] - 0.05)
    assert(heat.current_heat > 0)
    await _press("forge_vent")
    await _press("forge_pause")
    var remaining: float = game.vent_time
    var paused_heat: float = heat.current_heat
    assert(game.paused and remaining > 0)
    for tick: int in range(12):
        await physics_frame
    assert(game.vent_time == remaining and heat.current_heat == paused_heat)
    await _press("forge_pause")
    var shots: int = game.shots_fired
    await _press("forge_fire")
    assert(game.shots_fired == shots)
    for tick: int in range(50):
        await physics_frame
    assert(game.vent_time == 0 and heat.current_heat == 0)
    await _press("forge_fire")
    assert(game.shots_fired == shots + 1)
    await _press("forge_restart")
    assert(heat.current_heat == 0 and game.shots_fired == 0)
    assert(manager.current_weapon == manager.known_recipes[0])
    print("WEAPONS_OK")
    quit(0)
''')
    output = engine(godot, destination, "--fixed-fps", "60", "--quit-after", "360",
                    "--script", "res://scripts/runtime/weapon_acceptance.gd")
    assert "WEAPONS_OK" in output


@pytest.mark.parametrize(("scope", "difficulty", "speed", "gaps"), [
    ("small", "easy", 360, 3), ("medium", "normal", 180, 5), ("large", "hard", 120, 8),
])
def test_native_platform_course_uses_accepted_gap_table(tmp_path, godot, scope, difficulty, speed, gaps):
    result = build_playable_game(
        f"A {scope} platformer. Scope: {scope}. Difficulty: {difficulty}. Player speed: {speed}.",
        playtest_mode="off", out=str(tmp_path),
    )
    assert result["ok"] and len(result["content"]["platforms"]) == gaps
    assert "loadout" not in runtime_manifest(result["spec"])["controls"]
    script = tmp_path / "scripts/runtime/course_acceptance.gd"
    script.write_text('''extends SceneTree
func _initialize() -> void:
    call_deferred("_run")
func _run() -> void:
    change_scene_to_file("res://scenes/gameplay.tscn")
    await process_frame
    await physics_frame
    var game: Node2D = current_scene
    var steps: Array = game.content["platforms"]
    assert(game.platforms.size() == 2 * (steps.size() + 1))
    for i: int in range(steps.size()):
        var gap: float = game.platforms[i * 2 + 2].position.x - game.platforms[i * 2].end.x
        assert(gap == 40 + 16 * steps[i]["gap"])
    assert(game.checkpoints.size() == steps.size() - 1)
    assert(game.goal_x == game.course_end - 78)
    print("COURSE_OK")
    quit(0)
''')
    engine(godot, tmp_path, "--import")
    output = engine(godot, tmp_path, "--fixed-fps", "60", "--quit-after", "60",
                    "--script", "res://scripts/runtime/course_acceptance.gd")
    assert "COURSE_OK" in output
    output = engine(godot, tmp_path, "--fixed-fps", "60", "--script", "res://" + SMOKE_PATH)
    assert "FORGE_INTERACTIVE_OK" in output


@pytest.mark.parametrize(("loop", "landmark"), [
    ("Ring the copper bell at the summit", "bell"),
    ("Run to light a blue beacon", "beacon"),
    ("Open the treasure chest", "chest"),
    ("Collect bellflowers and jump", "gate"),
    ("Enter res://custom.gd", "gate"),
])
def test_goal_art_only_uses_closed_landmarks(loop, landmark):
    spec = compile_brief(f"A small platformer. Core loop: {loop}.")
    guide = runtime_manifest(spec)["guide"]
    assert guide["landmark"] == landmark
    assert landmark in guide["goal"] and "res://" not in guide["goal"]


@pytest.mark.parametrize("genre", LIVE_GENRES)
def test_source_contracts_match_real_games_and_reject_modified_offers(built, genre):
    from skeleton.app.source_contracts import inspect_contracts

    files = dict(built[genre][0]["files"])
    assert inspect_contracts(files) == {"checked": 44, "failed": [], "passed": True}
    bundle = json.loads(files["data/content_bundle.json"])
    expedition = bundle["expedition"]
    expedition["convoy"]["healing"] = 45 if expedition["convoy"]["healing"] != 45 else 44
    expedition["courier"]["via"] = ["start", "safehouse", "goal"]
    expedition["profiles"]["route_planners_v1"] = "../unexpected"
    files["data/content_bundle.json"] = json.dumps(bundle)
    assert inspect_contracts(files)["failed"] == ["expedition_policies", "convoy", "courier"]


@pytest.mark.parametrize("genre", LIVE_GENRES)
def test_source_contract_requires_an_explicit_or_shipped_ending(built, genre):
    from skeleton.app.source_contracts import inspect_contracts

    files = dict(built[genre][0]["files"])
    runtime = json.loads(files["data/interactive_runtime.json"])
    if genre == "platformer":
        del runtime["guide"]["ending"]
        files["data/interactive_runtime.json"] = json.dumps(runtime)
    else:
        files[RUNTIME_PATH] = files[RUNTIME_PATH].replace('guide.get("ending", "You made it back.")', '""')
    assert inspect_contracts(files)["failed"] == ["ending_guide"]
