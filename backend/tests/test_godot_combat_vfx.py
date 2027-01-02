"""Godot combat VFX emit — catalog cues become .tscn / .gd text."""
from gameforge.godot_engine.combat_vfx import (
    NODE_NAME,
    SCRIPT_PATH,
    combat_vfx_scene,
    combat_vfx_script,
    cue_scene_assertions,
    palette_color,
    telegraph_scene_for,
)
from gameforge.godot_engine.project import ProjectSpec, available_templates, scaffold_project
from gameforge.godot_engine.scenes import platformer_scene, topdown_scene, empty_scene
from core.eras import ERA_ORDER
from core.vfx_combat_catalog import CATALOG, cue_for, telegraph_for
from pathlib import Path
import tempfile


def test_script_plays_cues_and_gates_hit_frame():
    src = combat_vfx_script()
    assert "func play_cue" in src
    assert "func play_telegraph" in src
    assert "func notify_hit_frame" in src
    assert "DANGER_RAMP" in src or "lethal" in src


def test_impact_cue_waits_for_contact_and_only_fires_once():
    script = combat_vfx_script()
    assert "_pending_hit_frame = cue_hit_frame" in script
    assert "_playing = cue_hit_frame < 0" in script
    assert "if _playing:\n        _emit_particles()" in script
    assert "if _pending_hit_frame >= 0 and frame == _pending_hit_frame:" in script
    assert "_pending_hit_frame = -1" in script
    # Readability telegraphs are shown immediately instead of deferred to impact.
    assert "play_cue(chosen, lead, 16 * slots, 0.0, tier, -1)" in script


def test_shape_emitter_traverses_nested_particles_in_godot_scene():
    script = combat_vfx_script()
    scene = combat_vfx_scene("modern")
    assert "for emitter in child.get_children():" in script
    assert "if emitter is GPUParticles2D:" in script
    assert "emitter.restart()" in script
    # Godot resolves parent paths relative to the packed scene root.
    assert 'name="Cone" type="Node2D" parent="."' in scene
    assert 'name="Particles" type="GPUParticles2D" parent="Cone"' in scene


def test_scene_has_combat_vfx_and_shape_nodes():
    text = combat_vfx_scene("modern")
    assert 'node name="CombatVfx"' in text
    assert SCRIPT_PATH in text
    for shape in ("Circle", "Cone", "Line", "Ring"):
        assert f'node name="{shape}"' in text
    assert "metadata/severity" in text
    assert "GPUParticles2D" in text


def test_pixel_era_uses_sprites_not_gpu_particles():
    text = combat_vfx_scene("8bit")
    assert "Sprite2D" in text
    assert "GPUParticles2D" not in text


def test_palette_color_is_grey_ramp_not_invented_rgb():
    assert palette_color(0, 1) == "Color8(255, 255, 255, 255)"
    c0, c1 = palette_color(0, 2), palette_color(1, 2)
    assert c0.startswith("Color8(") and c1.startswith("Color8(")
    assert c0 != c1


def test_telegraph_scene_carries_ramp_severity_and_hit_frame():
    tele = telegraph_for("modern", 100, 100, hit_frame=8)
    text = telegraph_scene_for("modern", 100, 100, hit_frame=8)
    facts = cue_scene_assertions(tele)
    assert f'metadata/severity = "{facts["severity"]}"' in text
    assert f'metadata/shape = "{facts["shape"]}"' in text
    assert f'metadata/particles = {facts["particles"]}' in text
    assert 'metadata/hit_frame = 8' in text
    assert f'metadata/colors = {facts["colors"]}' in text


def test_catalog_eras_all_emit_scenes():
    for era in ERA_ORDER:
        for cue_type in ("hit_spark", "crit", "telegraph", "death", "pickup"):
            cue = cue_for(era, cue_type)
            text = combat_vfx_scene(era)
            assert NODE_NAME in text
            assert cue.era == era


def test_platformer_and_topdown_include_combat_vfx():
    for builder in (platformer_scene, topdown_scene):
        text = builder()
        assert 'node name="CombatVfx"' in text
        assert "combat_vfx.gd" in text
    empty = empty_scene()
    assert "CombatVfx" not in empty


def test_scaffold_writes_combat_vfx_files():
    with tempfile.TemporaryDirectory() as tmp:
        result = scaffold_project(ProjectSpec(title="Vfx Emit"), Path(tmp))
        written = set(result.files_written)
        assert "scripts/combat_vfx.gd" in written
        assert "scenes/combat_vfx.tscn" in written
        gd = (result.project_dir / "scripts/combat_vfx.gd").read_text()
        tscn = (result.project_dir / "scenes/combat_vfx.tscn").read_text()
        main = (result.project_dir / "scenes/main.tscn").read_text()
        assert "func play_cue" in gd
        assert 'node name="CombatVfx"' in tscn
        assert 'node name="CombatVfx"' in main


def test_blank_template_has_no_combat_vfx():
    with tempfile.TemporaryDirectory() as tmp:
        result = scaffold_project(
            ProjectSpec(title="Blank Only", template="blank2d"), Path(tmp)
        )
        assert "scripts/combat_vfx.gd" not in result.files_written
        main = (result.project_dir / "scenes/main.tscn").read_text()
        assert "CombatVfx" not in main


def test_available_templates_still_lists_combat_capable():
    ids = {t["id"] for t in available_templates()}
    assert {"platformer2d", "topdown2d", "blank2d"} <= ids


def test_generated_projects_share_the_controller_catalog_and_export_contract(tmp_path):
    from gameforge.godot_engine.controllers import controller_for
    from gameforge.godot_engine.presets import preset_names
    from gameforge.godot_engine.scenes import playable_scene

    for kind in ("platformer", "topdown"):
        result = scaffold_project(ProjectSpec(title=kind, template=kind + "2d"), tmp_path)
        root = result.project_dir
        assert (root / "scenes/main.tscn").read_text() == playable_scene(kind)
        assert (root / "scripts/player.gd").read_text() == controller_for(kind)[1]
        assert (root / "scenes/combat_vfx.tscn").read_text() == combat_vfx_scene("modern")
        assert (root / "scripts/combat_vfx.gd").read_text() == combat_vfx_script()
        assert result.to_dict()["export_presets"] == preset_names()
        config = (root / "export_presets.cfg").read_text()
        for preset in ("linux", "windows", "web", "android", "macos"):
            assert f'name="{preset}"' in config


def test_playable_scaffolds_can_collect_stars_and_score_in_headless_godot(tmp_path):
    import os
    import shutil
    import subprocess
    import pytest

    godot = shutil.which("godot4") or shutil.which("godot")
    if not godot:
        pytest.skip("Godot 4 is required for the engine smoke test")
    for template in ("platformer2d", "topdown2d", "blank2d"):
        result = scaffold_project(ProjectSpec(title=template, template=template), tmp_path)
        root = result.project_dir
        # Exercise the generated scenes directly, even before the first editor import.
        (root / "check.gd").write_text('''extends SceneTree
func _initialize():
    call_deferred("run")

func run():
    var game = load("res://scenes/main.tscn").instantiate()
    root.add_child(game)
    if ProjectSettings.get_setting("application/config/name") != "blank2d":
        for star in game.get_node("Stars").get_children():
            game.get_node("Player").position = star.position
            game._physics_process(0.01)
            game._physics_process(0.01)
        assert(game.get_node("HUD").score == 3)
        assert(game.get_node("CombatVfx/Ring/Particles").emitting)
        assert(game.get_node("HUD/Margin/Score").text.contains("All stars"))
    print("Scaffold verified")
    quit()
''', encoding="utf-8")
        run = subprocess.run(
            [godot, "--headless", "--path", str(root), "--quit-after", "12", "--script", "res://check.gd"],
            env={**os.environ, "HOME": str(tmp_path), "GODOT_SILENCE_ROOT_WARNING": "1"},
            text=True, capture_output=True, timeout=30, check=False,
        )
        output = run.stdout + run.stderr
        assert run.returncode == 0 and "Scaffold verified" in output, output
        assert "ERROR:" not in output and "SCRIPT ERROR" not in output, output
