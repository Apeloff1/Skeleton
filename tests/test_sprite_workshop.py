"""Exercise Jeeves pixel compilation, project import, playback and edit boundaries."""
import io
import json
import os
import shutil
import sqlite3
import subprocess
from zipfile import ZipFile, ZipInfo

import pytest

from skeleton.app import sprite_workshop as sprites


def defaults():
    return {key: default for key, _, _, default in sprites.options()}


@pytest.fixture(scope="module")
def preview():
    return sprites.build(defaults())[0]


def test_sprite_archive_identity_survives_windows_zip_defaults(preview, monkeypatch):
    original = ZipInfo.__init__

    def windows_default(self, *args, **kwargs):
        original(self, *args, **kwargs)
        self.create_system = 0

    monkeypatch.setattr(ZipInfo, "__init__", windows_default)
    assert sprites.build(defaults())[0] == preview
    with ZipFile(io.BytesIO(preview)) as outer, ZipFile(io.BytesIO(outer.read("art.zip"))) as art:
        assert all(entry.create_system == 3 for entry in art.infolist())


def test_cli_reports_database_failure_without_publishing(tmp_path, monkeypatch, capsys):
    from skeleton.app.offline_cli import main

    def unavailable(*args, **kwargs):
        raise sqlite3.OperationalError("sensitive local database path")

    monkeypatch.setattr(sqlite3, "connect", unavailable)
    args = ["workshop", "sprite", "--trusted-local-operator", "--out", str(tmp_path / "art.zip"), "--json"]
    assert main(args) == 2
    out, err = capsys.readouterr()
    assert not out and "temporary folder" in err and "sensitive" not in err
    assert not list(tmp_path.iterdir())


def test_project_replays_and_design_reopens(preview, tmp_path):
    from skeleton.app.creator_design import load
    from skeleton.app.creator_workshops import SPRITE
    from skeleton.jeeves.ai.studio_sprite_zip_verify import verify_published_sprite_package

    assert len(preview) <= 512 * 1024
    with ZipFile(io.BytesIO(preview)) as z:
        assert z.testzip() is None
        assert sprites.standalone(preview) == z.read("index.html")
        z.extract("design.json", tmp_path)
        assert load(tmp_path / "design.json") == (SPRITE, defaults())
        proof = json.loads(z.read("art-verification.json"))
        z.extract("art.zip", tmp_path)
        assert verify_published_sprite_package(
            tmp_path / "art.zip", project_id=proof["project_id"],
            source_head_sha256=proof["source_head_sha256"],
            expected_archive_sha256=proof["archive_sha256"]) == proof
        assert proof["palette_variants_replayed"] == 1
        assert proof["frame_cue_resources_replayed"] == 2
        with ZipFile(tmp_path / "art.zip") as verified:
            for name in verified.namelist():
                assert z.read(name) == verified.read(name)
        assert z.read("sprites/runner.png") != z.read("sprites/alternate.png")
        meta = json.loads(z.read("sprites/runner.json"))
        assert len(meta["frames"]) == 34
        assert len(meta["derived_frame_proofs"]) == 12
        assert len(meta["animations"]) == 9
        assert meta["pixels_losslessly_verified"]
        assert not meta["generated_with_model_image_weights"]


@pytest.mark.parametrize("changes", [
    {"actor": "<script>"}, {"palette": []}, {"speed": 4}, {"padding": "5"},
    {"gear": "hat"}, {"scale": "0"}, {"extra": ""}, {"speed": "04"},
])
def test_reject_unknown_settings(changes):
    with pytest.raises(ValueError):
        sprites.build({**defaults(), **changes})


def test_untrusted_activity_rejected(preview):
    tampered = io.BytesIO(preview)
    with ZipFile(tampered, "a") as z:
        z.writestr("script.js", "unexpected")
    with pytest.raises(ValueError, match="changed"):
        sprites.standalone(tampered.getvalue())
    with pytest.raises(ValueError):
        sprites.standalone(b"broken")


def test_palette_controls_and_top_bounds():
    fields = dict(actor="beetle", palette="ember", gear="lantern", speed="20", scale="4", padding="4")
    data, summary = sprites.build(fields)
    with ZipFile(io.BytesIO(data)) as z:
        assert "Beetle" in summary and "Ember" in summary
        meta = json.loads(z.read("sprites/runner.json"))
        assert meta["frame_width_px"] == 64
        assert meta["atlas_geometry"]["padding_px"] == 4
        assert meta["animations"][1]["duration_ms"] == 200
        assert meta["sheet_width_px"] == 432


def test_all_costumes_have_complete_frames():
    for actor in sprites.options()[0][2]:
        for gear in sprites.options()[2][2]:
            doc = sprites._design(dict(defaults(), actor=actor, gear=gear))
            for f in doc["frames"]:
                assert len(f["pixels"]) == 256
                assert min(f["pixels"]) == 0 and max(f["pixels"]) < len(doc["palette"])


@pytest.mark.skipif(not shutil.which("chromium"), reason="Chromium needed")
def test_browser_collect_inspect_save(preview):
    api = pytest.importorskip("playwright.sync_api")
    errors = []
    with api.sync_playwright() as p, ZipFile(io.BytesIO(preview)) as z:
        browser = p.chromium.launch(executable_path=shutil.which("chromium"))
        page = browser.new_page(offline=True, viewport={"width": 740, "height": 800})
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("request", lambda req: errors.append(req.url))
        page.clock.install()
        page.set_content(z.read("index.html").decode())
        page.clock.run_for(100)
        box = page.locator("#field").bounding_box()
        for i, (x, y) in enumerate(page.evaluate("data.lights")):
            page.mouse.click(box["x"] + x*box["width"]/640, box["y"] + (y-40)*box["height"]/288)
            page.clock.run_for(2200)
            assert f"{i+1} / 6" in page.locator("#status").inner_text()
        page.locator("#reset").click()
        page.keyboard.press("c")
        with page.expect_download() as download:
            page.locator("#png").click()
        assert download.value.path().read_bytes() == z.read("sprites/alternate.png")
        page.locator("#inspect").click()
        page.locator("#pause").click()
        page.locator("#cycle").select_option("north_west")
        page.clock.run_for(100)
        page.locator("#next").click()
        page.locator("#mask").check()
        page.clock.run_for(100)
        assert "2 / 4" in page.locator("#status").inner_text()
        assert not errors
        browser.close()


@pytest.mark.skipif(not shutil.which("godot"), reason="Godot 4 needed")
def test_godot_collect_all(preview, tmp_path):
    native = tmp_path / "trail"
    with ZipFile(io.BytesIO(preview)) as z:
        z.extractall(native)
    (native / "probe.gd").write_text("""extends SceneTree

func _initialize():
    call_deferred("check")

func check():
    var game = load("res://trail.tscn").instantiate()
    root.add_child(game)
    await physics_frame
    for point in game.LIGHTS:
        for i in range(200):
            var diff = point - game.actor.position
            Input.action_release("ui_up")
            Input.action_release("ui_down")
            Input.action_release("ui_left")
            Input.action_release("ui_right")
            if not game.lights.has(point):
                break
            if abs(diff.x) > 4:
                Input.action_press("ui_right" if diff.x > 0 else "ui_left")
            if abs(diff.y) > 4:
                Input.action_press("ui_down" if diff.y > 0 else "ui_up")
            await physics_frame
    assert(game.lights.is_empty())
    game.reset()
    assert(game.lights.size() == 6)
    assert(game.actor.sprite_frames.get_animation_names().size() == 9)
    print("TRAIL_OK")
    quit()
""", encoding="utf-8")
    for args in (["--import"], ["--fixed-fps", "60", "--script", "probe.gd", "--quit-after", "1400"]):
        result = subprocess.run([shutil.which("godot"), "--headless", "--path", str(native), *args],
                                text=True, capture_output=True, timeout=90,
                                env={**os.environ, "HOME": str(tmp_path), "XDG_DATA_HOME": str(tmp_path)})
        out = result.stdout + result.stderr
        assert not result.returncode and "ERROR:" not in out, out[-800:]
    assert "TRAIL_OK" in out
