"""End-to-end checks for the prop workshop and its generated Godot scenes."""
import io
import json
import os
import shutil
import subprocess
from zipfile import ZipFile

import pytest

from skeleton.app.mesh_workshop import build, options, standalone
from skeleton.jeeves.ai.studio_original_mesh import verify_original_mesh


def settings(**changes):
    return {**{name: default for name, _, _, default in options()}, **changes}


@pytest.fixture(scope="module")
def sample():
    return build(settings())[0]


@pytest.mark.parametrize("shape,layout,n", [
    ("orb", "ring", 8), ("pillar", "tower", 4), ("cube", "single", 1),
    ("drum", "row", 5), ("beam", "pyramid", 6), ("tile", "tower", 4),
])
def test_model_layout_and_scene_header(shape, layout, n):
    raw, summary = build(settings(shape=shape, layout=layout, detail="40", size="160"))
    assert len(raw) < 512 * 1024
    with ZipFile(io.BytesIO(raw)) as z:
        assert not z.testzip() and f"{n} bodies" in summary
        source = json.loads(z.read("game/frontier/meshes/prop.source.json"))
        verify_original_mesh(source["record"], z.read("game/frontier/meshes/prop.glb"), source["metadata"])
        scene = z.read("game/frontier/mesh_placements.tscn").decode()
        assert scene.splitlines()[0] == "[gd_scene load_steps=2 format=3]"
        assert scene.count('parent="." instance=') == n
        assert "res://game/frontier/mesh_placements.tscn" in z.read("workshop.tscn").decode()
        proof = json.loads(z.read("inventory.json"))
        assert proof["native_collision_physics_verified"] is False
        if shape in ("orb", "drum", "pillar"):
            assert proof["packaged_original_mesh_lods"][0]["levels"] == 2
        else:
            assert proof["packaged_original_mesh_lods"] == []


@pytest.mark.parametrize("bad", [
    {"shape": "../x"}, {"size": "20.0"}, {"layout": "shell"}, {"detail": "15"},
    {"color": "#ff00ff"}, {"bounce": "96"}, {"size": 20}, {"path": "extra"}, {"finish": []},
])
def test_reject_invalid_inputs(bad):
    with pytest.raises(ValueError):
        build(settings(**bad))


def test_reject_modified_viewer(sample):
    assert build(settings())[0] == sample
    stream = io.BytesIO()
    with ZipFile(io.BytesIO(sample)) as z, ZipFile(stream, "w") as dst:
        for info in z.infolist():
            dst.writestr(info, b"other" if info.filename == "index.html" else z.read(info))
    with pytest.raises(ValueError):
        standalone(stream.getvalue())
    with pytest.raises(ValueError):
        standalone(b"bad")


@pytest.mark.skipif(not shutil.which("chromium"), reason="Chromium unavailable")
def test_offline_viewer(sample):
    api = pytest.importorskip("playwright.sync_api")
    with api.sync_playwright() as p:
        browser = p.chromium.launch(executable_path=shutil.which("chromium"))
        page = browser.new_page(offline=True, viewport={"width": 850, "height": 690})
        issues = []
        page.on("request", lambda req: issues.append(req.url))
        page.on("pageerror", lambda exc: issues.append(str(exc)))
        page.set_content(standalone(sample).decode())
        api.expect(page.locator("#count")).not_to_be_empty()
        old = page.locator("canvas").screenshot()
        page.locator("#wire").click()
        page.locator("#right").click()
        page.locator("#detail").select_option("2")
        api.expect(page.locator("#count")).to_contain_text("36 triangles")
        assert page.locator("canvas").screenshot() != old
        with page.expect_download() as dl:
            page.locator("#save").click()
        with ZipFile(io.BytesIO(sample)) as z:
            assert dl.value.path().read_bytes() == z.read("game/frontier/meshes/prop.lod2.glb")
        page.locator("#reset").click()
        assert page.locator("#detail").input_value() == "0"
        page.set_viewport_size({"width": 320, "height": 740})
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        assert not issues
        browser.close()


@pytest.mark.skipif(not shutil.which("godot"), reason="Godot 4 unavailable")
def test_godot_import_launch_contact_and_lod(sample, tmp_path):
    with ZipFile(io.BytesIO(sample)) as z:
        z.extractall(tmp_path)

    def launch(*args):
        result = subprocess.run(
            [shutil.which("godot"), "--headless", "--path", str(tmp_path), *args],
            env={**os.environ, "HOME": str(tmp_path)}, capture_output=True, text=True, timeout=50,
        )
        log = result.stdout + result.stderr
        assert result.returncode == 0 and "ERROR:" not in log, log
        return log

    launch("--import")
    (tmp_path / "test.gd").write_text("""extends SceneTree

func _initialize():
    call_deferred("run")

func run():
    var game = load("res://workshop.tscn").instantiate()
    root.add_child(game)
    await physics_frame
    var body = game.get_node("Props/piece_0")
    assert(body is RigidBody3D and body.freeze)
    assert(body.get_node("CollisionShape").shape is SphereShape3D)
    var lod = body.get_node("ImportedVisuals")
    assert(lod._active_level == 0)
    game.distance_factor = 8
    game._frame()
    lod._process(0.02)
    assert(lod._active_level == 2)
    var before = body.position.y
    var key = InputEventKey.new()
    key.keycode = KEY_SPACE
    key.pressed = true
    game._unhandled_input(key)
    for i in range(12):
        await physics_frame
    assert(not body.freeze and body.position.y > before)
    for i in range(240):
        await physics_frame
    assert(body.position.y > 0.3 and body.position.y < 0.7)
    print("PROP_SCENE_OK")
    quit()
""", encoding="utf-8")
    assert "PROP_SCENE_OK" in launch("--script", "test.gd", "--fixed-fps", "60", "--quit-after", "400")
