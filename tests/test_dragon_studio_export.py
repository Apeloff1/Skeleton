"""End-to-end Dragon map editing through the installed CLI and native game."""
from __future__ import annotations

import argparse
from copy import deepcopy
from hashlib import sha256
import json
import os
import shutil
import subprocess
from zipfile import ZipFile

import pytest

from skeleton.app import dragon_tools
from skeleton.app.cli import run_app_cli
from skeleton.ai.webcrawler.game_scale_studio import MAP_LIMIT


def options_for(genre, *options):
    parser = argparse.ArgumentParser()
    dragon_tools.add_dragon_parser(parser.add_subparsers())
    return parser.parse_args(["dragon-game", "--original", "--trusted-local-operator",
                              "--genre", genre, *options])


def archive(args, target):
    preview = dragon_tools._build(args)
    args.accept_plan = preview["plan_digest"]
    args.out = target
    saved = dragon_tools._build(args)
    assert saved == {**preview, "exported": True}
    assert target.stat().st_size <= 512 * 1024
    assert sha256(target.read_bytes()).hexdigest() == saved["archive_sha256"]
    return saved


@pytest.fixture(scope="module", params=["platformer", "action", "exploration"])
def project(request, tmp_path_factory):
    # Exercise the whole path from template approval to both engine targets.
    genre = request.param
    root = tmp_path_factory.mktemp(genre)
    target = root / "level.zip"
    args = options_for(genre)
    saved = archive(args, target)
    with ZipFile(target) as z:
        assert not z.testzip()
        assert saved["godot_project"] in z.namelist()
        web = json.loads(z.read("scene.json"))
        native = json.loads(z.read("godot/level.json"))
        for key in ("blueprint", "collision", "physics", "entities", "genre", "mechanics"):
            assert web[key] == native[key]
        assert web["blueprint"] == saved["blueprint"]
        z.extractall(root)
    return genre, root, json.loads((root / "game-level.json").read_bytes())


def test_cli_edited_map_matches_both_exports_and_binds_approval(project, tmp_path, capsys):
    genre, root, level = project
    edited = deepcopy(level)
    edited["grid"] = [line[::-1] for line in edited["grid"]]
    src = tmp_path / "edited.json"
    src.write_text(json.dumps(edited), encoding="utf-8")
    target = tmp_path / "revised.zip"
    args = ["dragon-game", "--original", "--trusted-local-operator",
            "--genre", genre, "--map", str(src), "--json"]
    assert run_app_cli(args) == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["blueprint"] != level["source_blueprint"]
    assert preview["map"]["changed_tiles"] >= 2
    assert preview["map"]["sha256"] == sha256(src.read_bytes()).hexdigest()
    confirm = args + ["--accept-plan", preview["plan_digest"], "--out", str(target)]
    src.write_text(json.dumps(level), encoding="utf-8")
    assert run_app_cli(confirm) == 2
    assert "differs" in capsys.readouterr().err and not target.exists()
    src.write_text(json.dumps(edited), encoding="utf-8")
    assert run_app_cli(confirm) == 0
    saved = json.loads(capsys.readouterr().out)
    with ZipFile(target) as z:
        assert json.loads(z.read("game-level.json")) == edited
        native = json.loads(z.read("godot/level.json"))
        web = json.loads(z.read("scene.json"))
        assert native["blueprint"] == web["blueprint"] == saved["blueprint"]
        assert web["entities"] == native["entities"]
        player = next(row for row in native["entities"] if row["type"] == "player")
        assert edited["grid"][player["y"]//32][player["x"]//32] == "P"
        assert native["collision"] == [[int(ch == "#") for ch in row] for row in edited["grid"]]


def test_import_rejects_untrusted_or_unreachable_tile_changes(tmp_path):
    args = options_for("platformer")
    base, _ = dragon_tools._level(args, None)
    from skeleton.ai.webcrawler.game_scale_studio import studio_map
    m = studio_map(base)
    source = tmp_path / "private-file.json"
    for data in [
        {**m, "script": "malicious"},
        {**m, "source_blueprint": "x" * 64},
        {**m, "title": "Other title"},
        {**m, "genre": "action"},
        {**m, "grid": m["grid"][:-1]},
        {**m, "grid": [row.replace("G", "P") for row in m["grid"]]},
        {**m, "grid": [row[:2] + "^" + row[3:] for row in m["grid"]]},
        {**m, "grid": [row.replace("G", "!") for row in m["grid"]]},
        {**m, "grid": [row.replace(".", "C") for row in m["grid"]]},
        {**m, "grid": [row.replace(".", "E") for row in m["grid"]]},
    ]:
        source.write_text(json.dumps(data))
        with pytest.raises(ValueError, match="editor export"):
            dragon_tools._import_map(base, source)
    for raw in (b"x" * (MAP_LIMIT+1), b"\xff", b'{"title":0,'+json.dumps(m).encode()[1:]):
        source.write_bytes(raw)
        with pytest.raises(ValueError, match="editor export"):
            dragon_tools._import_map(base, source)
    source.write_text(json.dumps(m))
    if os.name == "posix":
        link = tmp_path / "link"
        link.symlink_to(source)
        with pytest.raises(ValueError, match="editor export"):
            dragon_tools._import_map(base, link)
    original, metadata = dragon_tools._import_map(base, source)
    assert original == base and metadata["changed_tiles"] == 0


def test_browser_edits_preview_download_import_and_undo(project, tmp_path):
    genre, root, level = project
    api = pytest.importorskip("playwright.sync_api")
    executable = shutil.which("chromium") or shutil.which("google-chrome")
    if not executable:
        pytest.skip("local Chromium required")
    with api.sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=executable, headless=True)
        try:
            page = browser.new_page(offline=True, viewport={"width": 390, "height": 840})
            page.set_default_timeout(6000)
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.set_content((root / "studio.html").read_text(encoding="utf-8"))
            api.expect(page.locator("#stale")).to_contain_text("matches")
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.locator("#flip").click()
            api.expect(page.locator("#stale")).to_contain_text("Unsynced")
            page.locator("#undo").click()
            assert page.locator("#restore").is_disabled()
            page.locator("#redo").click()
            page.locator("#preview").click()
            api.expect(page.locator("#stale")).to_contain_text("matches")
            preview = page.frame_locator("#game")
            api.expect(preview.locator("canvas")).to_be_visible()
            with page.expect_download() as dl:
                page.locator("#save-json").click()
            data = dl.value.path().read_bytes()
            src = tmp_path / "edited.json"
            src.write_bytes(data)
            edited = json.loads(data)
            assert edited["grid"] == [row[::-1] for row in level["grid"]]
            reviewed = archive(options_for(genre, "--map", str(src)), tmp_path / "from-editor.zip")
            assert reviewed["map"]["sha256"] == sha256(data).hexdigest()
            with page.expect_download() as dl:
                page.locator("#save-html").click()
            html = dl.value.path().read_text(encoding="utf-8")
            assert "data:image/svg+xml;base64," in html
            play = browser.new_page(offline=True)
            play.on("pageerror", lambda e: errors.append(str(e)))
            play.set_content(html)
            assert play.evaluate("scene.blueprint") is None
            with ZipFile(tmp_path / "from-editor.zip") as z:
                scene = json.loads(z.read("scene.json"))
            assert play.evaluate("scene.collision") == scene["collision"]
            assert play.evaluate("scene.entities") == scene["entities"]
            page.locator("#restore").click()
            page.locator("#file").set_input_files(str(src))
            api.expect(page.locator("#status")).to_contain_text("Map imported")
            assert page.evaluate("snapshot()") == edited["grid"]
            page.locator("#tool").select_option("C")
            # Keyboard editing is available even when the map needs horizontal scrolling.
            page.locator("#restore").click()
            page.locator("#editor").focus()
            page.keyboard.press("ArrowRight")
            page.keyboard.press("Space")
            if genre != "exploration":
                assert page.evaluate("snapshot()[0][1]") == "C"
                page.keyboard.press("Control+z")
                assert page.evaluate("snapshot()") == level["grid"]
            page.locator("#zoom").check()
            assert page.locator("#viewport").evaluate("x=>x.scrollWidth>x.clientWidth")
            assert not errors
        finally:
            browser.close()


@pytest.mark.skipif(not shutil.which("godot"), reason="Godot 4 required")
def test_real_godot_movement_damage_objectives_and_completion(project, tmp_path):
    genre, root, _ = project
    native = tmp_path / "native"
    shutil.copytree(root / "godot", native)
    (native / "probe.gd").write_text("""extends SceneTree

func _initialize():
    call_deferred("probe")

func probe():
    var game = load("res://main.tscn").instantiate()
    root.add_child(game)
    await physics_frame
    var body = game.player
    var origin = body.position
    var action = "move_down" if game.top_down else "move_right"
    if game.top_down:
        body.position = Vector2(48, 48)
        # The exploration controller must accept vertical movement without gravity.
        body.collision_mask = 0
    origin = body.position
    Input.action_press(action)
    for i in range(6):
        await physics_frame
    Input.action_release(action)
    assert(body.position.y > origin.y if game.top_down else body.position.x > origin.x)
    body.set_physics_process(false)
    game.set_physics_process(false)
    body.position = game.spawn
    game.hazards.append(Rect2(game.spawn - Vector2(10,10), Vector2(20,20)))
    var lives = game.lives
    game._physics_process(0.02)
    assert(game.lives == lives - 1)
    game.hazards.clear()
    if game.data.genre == "action":
        body.position = game.goal.get_center()
        game._physics_process(0.02)
        assert(not game.won)
        for pickup in game.pickups:
            body.position = pickup.pos
            game._physics_process(0.02)
        for enemy in game.foes:
            body.position = enemy.pos
            Input.action_press("attack")
            # Just-pressed actions become visible on the following physics frame.
            await physics_frame
            game._physics_process(0.02)
            Input.action_release("attack")
            await physics_frame
        assert(game.collected >= game.need_tokens and game.defeated >= game.need_defeats)
    body.position = game.goal.get_center()
    game._physics_process(0.02)
    assert(game.won)
    var score = game.score
    game._physics_process(0.02)
    assert(game.score == score)
    print("DRAGON_PLAY_OK ", game.data.genre)
    quit()
""", encoding="utf-8")
    result = subprocess.run(
        [shutil.which("godot"), "--headless", "--path", str(native), "--script", "probe.gd", "--quit-after", "80"],
        capture_output=True, text=True, timeout=15, env={**os.environ, "HOME": str(tmp_path)},
    )
    output = result.stdout + result.stderr
    assert result.returncode == 0 and "ERROR:" not in output and "DRAGON_PLAY_OK " + genre in output, output
