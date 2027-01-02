"""Focused acceptance tests for the real Godot scene smoke command boundary."""
from pathlib import Path

import pytest

from skeleton.godot_export.runner import GodotRunner, RunResult


def test_scene_smoke_invokes_engine_with_bounded_frame_count(tmp_path: Path) -> None:
    calls = []

    def execute(argv, cwd, timeout):
        calls.append((tuple(argv), cwd, timeout))
        return RunResult(0, "engine started and exited", tuple(argv))

    runner = GodotRunner("godot", exec_fn=execute)
    result = runner.play_scene(tmp_path, "res://scenes/first_playable.tscn", frames=180)
    assert result.ok
    assert calls == [(
        ("godot", "--headless", "--path", str(tmp_path), "--quit-after", "180",
         "res://scenes/first_playable.tscn"),
        tmp_path, 90,
    )]


@pytest.mark.parametrize("scene", [
    "", "scenes/start.tscn", "res://", "res://../outside.tscn",
    "res://scenes//start.tscn", "res://scenes/./start.tscn",
    "res://scenes/../../start.tscn", "res://scenes\\start.tscn",
    "res://scenes/start.gd", "res://scenes/start\n.tscn",
])
def test_scene_smoke_rejects_invalid_resource_paths(tmp_path: Path, scene: str) -> None:
    runner = GodotRunner("godot", exec_fn=lambda *_: pytest.fail("must not execute"))
    with pytest.raises(ValueError):
        runner.play_scene(tmp_path, scene)


@pytest.mark.parametrize("frames", [True, 0, -1, 36001, 1.5, None])
def test_scene_smoke_rejects_invalid_frame_budget(tmp_path: Path, frames) -> None:
    runner = GodotRunner("godot", exec_fn=lambda *_: pytest.fail("must not execute"))
    with pytest.raises(ValueError):
        runner.play_scene(tmp_path, "res://start.tscn", frames=frames)


@pytest.mark.parametrize("timeout", [True, 0, -1, 3601, 1.5, None])
def test_scene_smoke_rejects_invalid_timeout(tmp_path: Path, timeout) -> None:
    runner = GodotRunner("godot", exec_fn=lambda *_: pytest.fail("must not execute"))
    with pytest.raises(ValueError):
        runner.play_scene(tmp_path, "res://start.tscn", timeout=timeout)


def test_scene_smoke_preserves_native_failure(tmp_path: Path) -> None:
    runner = GodotRunner("godot", exec_fn=lambda argv, cwd, timeout: RunResult(127, "missing binary", tuple(argv)))
    result = runner.play_scene(tmp_path, "res://start.tscn")
    assert result.launch_failed and not result.ok


def test_lantern_crossing_has_playable_scene_and_restart(tmp_path: Path) -> None:
    """Play the standalone Godot sample without writing importer state into the tree."""
    import os
    import shutil
    import subprocess

    source = Path(__file__).resolve().parents[1] / "complete-vision/godot_project"
    for name in ("project.godot", "world.tscn", "player.gd"):
        shutil.copyfile(source / name, tmp_path / name)
    assert 'run/main_scene="res://world.tscn"' in (tmp_path / "project.godot").read_text()
    scene = (tmp_path / "world.tscn").read_text()
    assert 'path="res://player.gd"' in scene
    assert 'script = ExtResource("1_player")' in scene
    binary = shutil.which("godot4") or shutil.which("godot")
    if binary is None:
        pytest.skip("Godot 4.3+ not installed")
    version = subprocess.check_output([binary, "--version"], timeout=10, text=True)
    if tuple(map(int, version.split(".")[:2])) < (4, 3):
        pytest.skip("Godot 4.3+ required")
    harness = tmp_path / "check.gd"
    harness.write_text("""
extends SceneTree

func _initialize() -> void:
    change_scene_to_file(ProjectSettings.get_setting("application/run/main_scene"))
    run.call_deferred()

func frames(count: int) -> void:
    for i in count:
        await physics_frame

func run() -> void:
    await frames(30)
    var player = current_scene.get_node("Player")
    assert(player.is_on_floor())
    Input.action_press("ui_right")
    await frames(12)
    Input.action_release("ui_right")
    assert(player.position.x > 0.5)
    player.position = Vector3(9, -3.5, 0)
    await frames(30)
    assert(player.is_on_floor() and player.position.x == 0)
    for x in [-5, 5]:
        player.position = Vector3(x, 0.71, 1)
        await frames(2)
    player.position = Vector3(0, 0.71, -3)
    await frames(5)
    assert(player.collected == 2)
    Input.action_press("ui_accept")
    await frames(20)
    Input.action_release("ui_accept")
    assert(player.collected == 3)
    assert(current_scene.get_node("HUD/Score").text.contains("Crossing lit"))
    Input.action_press("ui_accept")
    await frames(10)
    Input.action_release("ui_accept")
    assert(current_scene.get_node("Player").collected == 0)
    print("Lantern run verified")
    quit()
""", encoding="utf-8")
    result = subprocess.run(
        [binary, "--headless", "--path", str(tmp_path), "--fixed-fps", "60",
         "--quit-after", "240", "--script", str(harness)],
        env={**os.environ, "HOME": str(tmp_path)}, capture_output=True, timeout=30, text=True,
    )
    assert result.returncode == 0 and "ERROR:" not in result.stderr, result.stderr
    assert "Lantern run verified" in result.stdout
