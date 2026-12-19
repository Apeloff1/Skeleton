"""E2E: every forge archetype ships a playable scene, controller and core loop.

Static gates always run. When a Godot 4.3 binary is available the forged
project is imported and each archetype scene is booted headless on autopilot;
the core loop must report completion inside its frame budget.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from skeleton.context.pipeline import GameForgeRun
from skeleton.forge.archetype_content import (
    COMPLETE_MARKER,
    FAILED_MARKER,
    archetype_files,
    attach_archetype_content,
    content_archetypes,
)
from skeleton.forge.archetypes import default_library
from skeleton.forge.gdscript_check import check_files
from skeleton.forge.projector import write_project


def _godot() -> str | None:
    for env in ("SKELETON_GODOT_BIN", "GODOT_BINARY"):
        value = os.environ.get(env)
        if value and Path(value).is_file():
            return value
    return shutil.which("godot4") or shutil.which("godot")


def test_every_library_archetype_has_playable_content():
    assert set(default_library().names()) <= set(content_archetypes())


@pytest.mark.parametrize("name", content_archetypes())
def test_archetype_files_are_complete(name):
    files = archetype_files(name)
    scene = files[f"scenes/archetypes/{name}/main.tscn"]
    controller = files[f"scripts/archetypes/{name}/player_controller.gd"]
    loop = files[f"scripts/archetypes/{name}/core_loop.gd"]
    assert f"res://scripts/archetypes/{name}/core_loop.gd" in scene
    assert 'type="CharacterBody2D"' in scene
    assert "extends CharacterBody2D" in controller and "move_and_slide()" in controller
    assert 'Input.get_vector("ui_left", "ui_right", "ui_up", "ui_down")' in controller
    assert "func _tick(" in loop and COMPLETE_MARKER in loop and FAILED_MARKER in loop
    assert "{{" not in loop and "}}" not in loop
    # Actual non-headless gameplay must show objectives, controls and player
    # movement, not an invisible script declaring a completed win marker.
    assert "func _draw() -> void:" in loop
    assert "func _draw_objectives() -> void:" in loop
    assert "func _hud_status() -> String:" in loop
    assert "draw_circle(player.global_position" in loop
    assert "queue_redraw()" in loop
    assert "ForgeGameplayHUD" in loop and "TouchControls" in loop
    assert "Control.PRESET_BOTTOM_LEFT" in loop
    assert "Input.action_press(action)" in loop
    assert "Input.action_release(action)" in loop
    assert "_press_action.bind(action)" in loop
    assert "_release_action.bind(action)" in loop
    assert 'controls.mouse_filter = Control.MOUSE_FILTER_IGNORE' in loop
    assert "TextServer.AUTOWRAP_WORD_SMART" in loop
    assert 'DisplayServer.get_name() == "headless"' in loop
    assert "Completed:" not in loop  # explicit outcome is uppercase
    assert "COMPLETED: " in loop and "FAILED: " in loop


@pytest.mark.parametrize("name", content_archetypes())
def test_pipeline_attaches_playable_slice(name):
    out = GameForgeRun().execute("neon raid through a collapsing arcology", archetype=name, playable_content=True)
    assert out["succeeded"] is True
    assert out["forge"]["playable_archetype"] == name
    files = out["files"]
    assert f"scenes/archetypes/{name}/main.tscn" in files
    assert check_files(files) == []
    from skeleton.forge.playable_portal import verify_playable_portal
    assert verify_playable_portal(files, name)
    assert out["playable_portal"]["return_supported"] is True
    assert out["playable_portal"]["sealed"] is True


def test_attach_is_additive_and_falls_back():
    base = {"project.godot": "keep", f"scripts/archetypes/extraction/core_loop.gd": "custom"}
    with pytest.raises(ValueError, match="collides"):
        attach_archetype_content(base, "vision")
    merged = attach_archetype_content({"project.godot":"keep"}, "vision")
    assert merged["project.godot"] == "keep"
    assert "scenes/archetypes/extraction/main.tscn" in merged


@pytest.mark.skipif(_godot() is None, reason="Godot 4.3 binary not installed")
@pytest.mark.parametrize("name", content_archetypes())
def test_core_loop_completes_in_real_godot(name, tmp_path):
    godot = _godot()
    out = GameForgeRun().execute("neon raid", archetype=name, playable_content=True)
    write_project(tmp_path, out["files"], overwrite=True)
    env = dict(os.environ, GODOT_SILENCE_ROOT_WARNING="1")
    subprocess.run([godot, "--headless", "--editor", "--quit", "--path", str(tmp_path)],
                   capture_output=True, timeout=180, check=False, env=env)
    proc = subprocess.run(
        [godot, "--headless", "--fixed-fps", "60", "--quit-after", "6000", "--path", str(tmp_path),
         f"res://scenes/archetypes/{name}/main.tscn"],
        capture_output=True, text=True, timeout=180, check=False, env=env,
    )
    log = proc.stdout + proc.stderr
    assert "SCRIPT ERROR" not in log, log[-2000:]
    assert f"{COMPLETE_MARKER} {name}" in log, log[-2000:]
    assert proc.returncode == 0



def test_pipeline_applies_selected_creator_axes_to_actual_godot_scripts():
    from skeleton.forge.archetype_content import verify_archetype_content
    axes = {"tempo": 0.9, "agency": 0.8, "grind": 0.95, "intimacy": 0.7}
    out = GameForgeRun().execute(
        "An original ore automation game", archetype="pipeline",
        playable_content=True, operator_axes=axes,
    )
    assert out["succeeded"] is True
    assert verify_archetype_content(out["files"], "pipeline", operator_axes=axes)
    assert out["playable_mechanics"]["source_verified"] is True
    assert out["playable_mechanics"]["applied_axes"] == {
        "tempo": 0.9, "agency": 0.8, "grind": 0.95,
    }
    assert "const QUOTA := 8" in out["files"]["scripts/archetypes/pipeline/core_loop.gd"]
    assert "speed: float = 384.0" in out["files"]["scripts/archetypes/pipeline/player_controller.gd"]


@pytest.mark.skipif(_godot() is None, reason="Godot 4 binary not installed")
def test_manual_hud_drives_real_input_and_preserves_terminal_state(tmp_path):
    """Exercise the interactive path separately from the scene autopilot."""
    files = {"project.godot": "config_version=5\n"}
    for mode in content_archetypes():
        files.update(archetype_files(mode))
    files["probe.gd"] = '''extends SceneTree


func _initialize() -> void:
    call_deferred("exercise")


func exercise() -> void:
    root.size = Vector2i(390, 720)
    for mode in OS.get_cmdline_user_args():
        var arena = load("res://scenes/archetypes/%s/main.tscn" % mode).instantiate()
        root.add_child(arena)
        # Normal headless runs stay inert. Build the production controls here
        # and exercise player input without granting completion by autopilot.
        assert(not arena.has_node("ForgeGameplayHUD"))
        arena.player.autopilot = false
        arena._build_hud()
        var controls = arena.get_node("ForgeGameplayHUD/TouchControls")
        var right = controls.get_node("MoveRIGHT")
        var label = arena.get_node("ForgeGameplayHUD/Objectives")
        var pause = controls.get_node("Pause")
        var retry = controls.get_node("Retry")
        assert(retry.position.x + retry.size.x < pause.position.x)
        assert(pause.position.x + pause.size.x <= root.size.x)
        assert(right.position.y + right.size.y < retry.position.y)
        arena._set_paused(true)
        assert(pause.text.begins_with("Start") and not retry.visible)
        assert("Arrow keys" in label.text)
        right.button_down.emit()
        await physics_frame
        await physics_frame
        assert(arena.frames == 0 and not Input.is_action_pressed("ui_right"))
        pause.pressed.emit()
        right.button_down.emit()
        assert(Input.is_action_pressed("ui_right"))
        await physics_frame
        await physics_frame
        assert(arena.player.position.x > 0.0)
        assert(label.text.ends_with(arena._hud_status()))
        pause.pressed.emit()
        assert(arena.paused and retry.visible and pause.text.begins_with("Resume"))
        assert(not Input.is_action_pressed("ui_right"))
        var stopped_at: int = arena.frames
        var stopped_pos: Vector2 = arena.player.position
        await physics_frame
        await physics_frame
        assert(arena.frames == stopped_at and arena.player.position == stopped_pos)
        var key := InputEventKey.new()
        key.keycode = KEY_ESCAPE
        key.pressed = true
        arena._unhandled_key_input(key)
        assert(not arena.paused and not retry.visible)
        right.button_up.emit()
        assert(not Input.is_action_pressed("ui_right"))
        if mode in ["crafting", "puzzle", "racing", "stealth", "survival"]:
            var use = controls.get_node("MoveUSE")
            assert(use.position.x > right.position.x + right.size.x)
            assert(use.position.x + use.size.x <= root.size.x)
            use.button_down.emit()
            assert(Input.is_action_pressed("ui_accept"))
            arena.notification(Node.NOTIFICATION_APPLICATION_FOCUS_OUT)
            assert(not Input.is_action_pressed("ui_accept") and arena.paused)
            pause.pressed.emit()
            assert(not arena.paused)
        if mode == "crafting":
            await physics_frame
            await physics_frame
            arena.player.position = arena.materials[0]
            await physics_frame
            assert(arena.collected == 0)
            controls.get_node("MoveUSE").button_down.emit()
            await physics_frame
            await physics_frame
            assert(arena.collected == 1 and "1/3" in label.text)
        right.button_down.emit()
        if mode == "survival":
            arena.hydration = 0.01
            await physics_frame
            assert(label.text.begins_with("FAILED: dehydrated"))
        elif mode == "puzzle":
            arena.next_switch = arena.switches.size()
            await physics_frame
            assert(label.text.begins_with("COMPLETED: switches=4"))
        else:
            arena.frames = arena.MAX_FRAMES
            await physics_frame
            assert(label.text.begins_with("FAILED: frame budget exhausted"))
        assert(not Input.is_action_pressed("ui_right"))
        assert(not Input.is_action_pressed("ui_accept"))
        right.button_down.emit()
        assert(not Input.is_action_pressed("ui_right"))
        assert(retry.visible and not pause.visible)
        arena.free()
        print("HUD_VERIFIED ", mode)
    quit(0)
'''
    write_project(tmp_path, files, overwrite=True)
    proc = subprocess.run(
        [_godot(), "--headless", "--fixed-fps", "60", "--quit-after", "300",
         "--path", str(tmp_path), "--script", "res://probe.gd", "--", *content_archetypes()],
        capture_output=True, text=True, timeout=30, check=False,
        env=dict(os.environ, GODOT_SILENCE_ROOT_WARNING="1", XDG_DATA_HOME=str(tmp_path / "user")),
    )
    log = proc.stdout + proc.stderr
    assert proc.returncode == 0 and "SCRIPT ERROR" not in log, log[-2000:]
    for mode in content_archetypes():
        assert f"HUD_VERIFIED {mode}" in log, log[-2000:]
