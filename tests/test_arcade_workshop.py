"""Original Arcade template interoperability, play, unlocks and editor round trips."""
from __future__ import annotations

import base64
import hashlib
from io import BytesIO
import json
import os
import shutil
import subprocess
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from skeleton.ai.webcrawler.game_scale_studio import apply_studio_map
from skeleton.app import arcade_workshop as arcade
from skeleton.app import creator_design, creator_desktop, dragon_tools


def settings(**changes):
    return {**{k: default for k, _, _, default in arcade.options()}, **changes}


@pytest.mark.parametrize("style,kit,count,path,seed", [
    ("mixed", "guardian", "7", "fork", "99999"),
    ("action", "scout", "3", "open", "0"),
    ("platformer", "jumper", "5", "linear", "509"),
    ("exploration", "jumper", "3", "fork", "32767"),
])
def test_dragon_maps_and_stage_unlocks(style, kit, count, path, seed, tmp_path):
    fields = settings(style=style, kit=kit, seed=seed, chapters=count, path=path, pickups="12", enemies="6")
    raw, summary = arcade.build(fields)
    assert arcade.build(dict(reversed(list(fields.items())))) == (raw, summary)
    assert len(raw) <= creator_desktop.MAX_ZIP
    with ZipFile(BytesIO(raw)) as archive:
        assert not archive.testzip() and all(0 < f.file_size <= creator_desktop.MAX_MEMBER for f in archive.infolist())
        assert json.loads(archive.read("design.json")) == creator_design.document("Arcade", fields)
        html = archive.read("index.html")
        digest = hashlib.sha256(html.split(b"<script>")[1].split(b"</script>")[0]).digest()
        assert b"script-src 'sha256-" + base64.b64encode(digest) + b"'" in html
        assert arcade.standalone(raw) == html
        assert archive.read("project.godot") and b"res://dragon.gd" in archive.read("main.gd")
        stages = json.loads(archive.read("campaign.json"))["stages"]
        assert len(stages) == int(count)
        replay = json.loads(archive.read("progression.json"))
        completed = set()
        for i, stage in enumerate(stages):
            unlocked = [s["code"] for s in stages if s["code"] not in completed
                        and all(stages[x]["code"] in completed for x in s["needs"])]
            assert replay["clear"][i]["available"] == unlocked
            assert stage["code"] in unlocked
            completed.add(stage["code"])
            src = tmp_path / "dragon.json"
            src.write_bytes(archive.read(f"dragon/{stage['code']}.json"))
            mode, design = creator_design.load(src)
            assert mode == creator_desktop.DRAGON
            if design["genre"] != "exploration":
                design["rooms"] = None
            params = {k: int(v) if k in ("pickups", "enemies", "seed", "rooms") and v else v
                      for k, v in design.items()}
            base, _ = dragon_tools._level(SimpleNamespace(**params), None)
            assert apply_studio_map(base, archive.read(f"maps/{stage['code']}.json")) == base
            assert stage["level"]["grid"] == list(base.grid)
            assert stage["route"] > 1
            native = json.loads(archive.read(f"level-{i}.json"))
            assert native["physics"] == stage["physics"] and native["mechanics"] == stage["mechanics"]
            assert native["collision"] == [[int(c == "#") for c in row] for row in base.grid]
        length = int(count)
        assert len(replay["finale"]) == (1 if path == "open" else length)
        assert replay["clear"][-1]["xp"] == length * (length+1)*50


@pytest.mark.parametrize("change", [
    {"seed": "100000"}, {"seed": 1}, {"seed": "001"}, {"path": "locked"}, {"pickups": "0"},
    {"style": "cloned"}, {"theme": "</script>"}, {"kit": "bad"}, {"trusted_local_operator": True},
])
def test_invalid_fields(change):
    with pytest.raises(ValueError):
        arcade.build(settings(**change))


def test_offline_game_and_map_editor():
    playwright = pytest.importorskip("playwright.sync_api")
    browser = shutil.which("chromium") or shutil.which("google-chrome")
    if not browser:
        pytest.skip("Chromium required")
    fields = settings(style="platformer", chapters="3", path="linear", enemies="0")
    with ZipFile(BytesIO(arcade.build(fields)[0])) as archive:
        page_bytes = archive.read("index.html")
    errors = []
    with playwright.sync_playwright() as pw:
        b = pw.chromium.launch(executable_path=browser)
        context = b.new_context(offline=True, accept_downloads=True, viewport={"width": 350, "height": 780})

        def open_page(content):
            view = context.new_page()
            view.set_default_timeout(12000)
            view.on("pageerror", lambda error: errors.append(str(error)))
            view.on("console", lambda event: errors.append(event.text[:120]) if event.type == "error" else None)
            view.route("http://127.0.0.1/arcade", lambda route: route.fulfill(body=content, content_type="text/html"))
            view.goto("http://127.0.0.1/arcade")
            view.on("request", lambda req: errors.append(req.url[:100]) if req.url.startswith(("http:", "https:")) else None)
            assert view.evaluate("document.documentElement.scrollWidth<=innerWidth")
            return view

        def download(selector):
            with page.expect_download() as result:
                page.locator(selector).click()
            return result.value.path().read_bytes()

        def upload(selector, doc):
            page.locator(selector).set_input_files(
                dict(name="input.json", mimeType="application/json", buffer=json.dumps(doc).encode()))

        try:
            page = open_page(page_bytes)
            assert page.locator("#stageList button").nth(1).is_disabled()
            page.keyboard.press("p")
            assert page.evaluate("state.paused")
            page.keyboard.press("r")
            # Drive the fixed-step player using real keyboard input. Advance the
            # animation callbacks in batches without teleporting or setting score.
            page.keyboard.down("ArrowRight")
            assert page.evaluate("""()=>{
                const schedule=window.requestAnimationFrame;
                try{
                    window.requestAnimationFrame=()=>0;
                    let t=performance.now();
                    for(let i=0;i<110&&!state.won;i++)frame(t+=100);
                    return state.won;
                } finally {window.requestAnimationFrame=schedule}
            }""")
            page.keyboard.up("ArrowRight")
            assert page.locator("#stageList button").nth(1).is_enabled()
            page.locator("#skills button").first.click()
            page.click("#next")
            assert page.evaluate("active===1&&state.lives===4")
            checkpoint = json.loads(download("#save"))
            page.click("#clearSave")
            page.click("#clearSave")
            assert page.evaluate("progress.done.length===0")
            for bad in [dict(checkpoint, done=[1]), dict(checkpoint, skills={"health": 3, "movement": 0, "combat": 0}),
                        dict(checkpoint, campaign="other")]:
                upload("#saveFile", bad)
                playwright.expect(page.locator("#status")).to_contain_text("exact maps")
                assert page.evaluate("progress.done.length===0")
                page.click("#retry")
            upload("#saveFile", checkpoint)
            playwright.expect(page.locator("#status")).to_contain_text("Progress restored")
            assert page.evaluate("active===1&&state.lives===4")
            page.click("#edit")
            page.select_option("#editStage", "0")
            page.select_option("#brush", "C")
            page.locator("#paint").press("ArrowRight")
            page.locator("#paint").press("Space")
            page.click("#undo")
            page.click("#redo")
            stage = json.loads(download("#exportMap"))
            assert stage["grid"][-2][2] == "C"
            base, _ = dragon_tools._level(SimpleNamespace(
                title="Beacon Pier", genre="platformer", pickups=8, enemies=0, seed=84), None)
            assert apply_studio_map(base, json.dumps(stage).encode()).grid[-2][2] == "C"
            page.click("#restore")
            upload("#mapFile", dict(stage, grid=["</script>"]))
            playwright.expect(page.locator("#status")).to_contain_text("clear route")
            upload("#mapFile", stage)
            playwright.expect(page.locator("#status")).to_contain_text("Imported")
            page.click("#apply")
            assert page.evaluate("active===0&&progress.done.length===0")
            exported = download("#share")
            restored = open_page(exported)
            assert restored.evaluate("grids[0][12][2]==='C'&&state.pickups.length===9")
            assert not errors, errors
        finally:
            b.close()


def test_godot_stage_selection_and_finish(tmp_path):
    engine = shutil.which("godot4") or shutil.which("godot")
    if not engine:
        pytest.skip("Godot 4 required")
    fields = settings(style="platformer", chapters="3", path="linear", enemies="0")
    with ZipFile(BytesIO(arcade.build(fields)[0])) as archive:
        archive.extractall(tmp_path)
    probe = """extends SceneTree
func _initialize():
    call_deferred("play")
func press(main, key):
    var event = InputEventKey.new()
    event.pressed = true
    event.keycode = key
    event.physical_keycode = key
    main._unhandled_input(event)
func play():
    var game = load("res://main.tscn").instantiate()
    root.add_child(game)
    current_scene = game
    await process_frame
    press(game, KEY_3)
    await process_frame
    if current_scene != game:
        quit(1)
        return
    for k in range(3):
        game = current_scene
        Input.action_press("move_right")
        for step in range(600):
            if game.won:break
            await physics_frame
        Input.action_release("move_right")
        if not game.won or game.stage != k or game.cleared.size() != k + 1:
            quit(2)
            return
        print("RELAY ",game.stage," ",game.rank_xp)
        press(game, KEY_ENTER)
        await process_frame
        await process_frame
    quit()
"""
    (tmp_path / "probe.gd").write_text(probe, encoding="utf-8")
    result = subprocess.run([engine, "--headless", "--path", str(tmp_path), "--fixed-fps", "60",
                             "--script", "probe.gd", "--quit-after", "2000"],
                            env={**os.environ, "HOME": str(tmp_path)}, capture_output=True, text=True, timeout=55)
    assert result.returncode == 0 and "ERROR:" not in result.stderr, result.stdout + result.stderr
    assert "RELAY 2 600" in result.stdout
