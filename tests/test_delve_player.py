"""Exercise both offline players against the same route and score proof."""
from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
from zipfile import ZipFile

import pytest

from skeleton.app import delve_player as player
from skeleton.app import delve_workshop as workshop


@pytest.fixture(scope="module")
def campaign():
    fields = {k: v for k, _, _, v in workshop.options()}
    payload, _ = workshop.build(fields)
    with ZipFile(io.BytesIO(payload)) as z:
        files = {name: z.read(name) for name in z.namelist()}
    game = json.loads(files["game.json"])
    assert files["index.html"] == player.browser(game)
    return files, json.loads(files["proof.json"])


def _room():
    # A locked shortcut, a fatal encounter, treasure and a last-light boss.
    return dict(title="Low Vault", settings={"terrain": "karst", "difficulty": "peril"},
                width=7, height=5, start=8, goal=12, hp=6, torch=6,
                colors=["#172238", "#315f68", "#366770", "#6d5590", "#3f7588"],
                tiles=[int(c) for c in "0000000" "0112340" "0100000" "0100000" "0000000"],
                route=[8, 15, 8, 9, 10, 11, 12], keys=[15], doors=[9],
                coins=[dict(pos=10, value=23)],
                encounters=[dict(pos=22, damage=6, name="Fox"), dict(pos=12, damage=5, name="Warden")])


@pytest.mark.skipif(not shutil.which("chromium"), reason="Chromium unavailable")
def test_delve_browser(campaign):
    api = pytest.importorskip("playwright.sync_api")
    files, proof = campaign
    errors = []
    with api.sync_playwright() as p:
        browser = p.chromium.launch(executable_path=shutil.which("chromium"))
        try:
            def play(data, width):
                page = browser.new_page(offline=True, viewport={"width": width, "height": 740})
                page.on("request", lambda r: errors.append(r.url))
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.set_content(data.decode())
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                return page

            page = play(files["index.html"], 1030)
            page.keyboard.press("h")
            assert page.locator("#hint").get_attribute("aria-pressed") == "true"
            size = page.locator("canvas").get_attribute("width")
            page.keyboard.press("m")
            assert page.locator("canvas").get_attribute("width") != size
            result = page.evaluate("""()=>{
                for(let i=1;i<game.route.length;i++){
                    const d=game.route[i]-game.route[i-1];
                    document.dispatchEvent(new KeyboardEvent('keydown',{key:d===1?'d':d===-1?'a':d<0?'w':'s'}));
                    if(state.pos!==game.route[i])throw Error('invalid turn '+i);
                }
                return state
            }""")
            assert result["end"] == "won" and result["score"] == proof["score"]
            assert result["hp"] == proof["hp_remaining"] and result["torch"] == proof["light_remaining"]
            page = play(player.browser(_room()), 320)
            page.locator('[data-dir="right"]').click()
            assert "Locked" in page.locator("#message").inner_text()
            page.locator('[data-dir="down"]').click()
            page.keyboard.press("s")
            assert page.evaluate("state.end") == "lost"
            page.keyboard.press("u")
            assert page.evaluate("state.hp") == 6
            for key in "wdddd":
                page.keyboard.press(key)
            assert page.evaluate("[state.end,state.score,state.hp,state.torch]") == ["won", 324, 1, 0]
            page.keyboard.press("p")
            api.expect(page.locator("#message")).to_contain_text("Escaped")
            assert page.evaluate("state.score") == 324
            page.keyboard.press("r")
            for key in "swswsw":
                page.keyboard.press(key)
            assert "exhausted" in page.locator("#message").inner_text()
            assert not errors
        finally:
            browser.close()


_PROBE = """extends SceneTree
var g
func _initialize():
    call_deferred("run")
func press(code):
    var event = InputEventKey.new()
    event.keycode = code
    event.pressed = true
    g._input(event)
func run():
    g = load("res://main.tscn").instantiate()
    root.add_child(g)
    await process_frame
    press(KEY_H)
    press(KEY_M)
    assert(g.zoom and g.hint)
    if g.w == 7:
        press(KEY_D)
        assert(g.state.pos==8 and g.steps.is_empty())
        press(KEY_S)
        press(KEY_S)
        assert(g.state.end=="lost")
        press(KEY_U)
        assert(g.state.hp==6 and g.state.pos==15)
        press(KEY_R)
    var route = g.game.route
    for i in range(1,route.size()):
        var d = int(route[i]-route[i-1])
        press(KEY_LEFT if d==-1 else KEY_RIGHT if d==1 else KEY_UP if d<0 else KEY_DOWN)
        assert(g.state.pos==int(route[i]))
    assert(g.state.end=="won")
    var score = g.state.score
    press(KEY_P)
    assert(not g.replay.is_empty())
    while not g.replay.is_empty():
        g._process(0.12)
    assert(g.state.end=="won" and g.state.score==score)
    press(KEY_R)
    assert(g.state.score==0 and g.steps.is_empty())
    if g.w==7:
        for i in range(3):
            press(KEY_S)
            press(KEY_W)
        assert(g.state.end=="lost" and g.state.torch==0)
    print("ESCAPED ",score)
    quit()
"""


@pytest.mark.skipif(not shutil.which("godot"), reason="Godot 4 unavailable")
def test_delve_godot(campaign, tmp_path):
    files, proof = campaign
    for name in ("project.godot", "main.gd", "main.tscn"):
        (tmp_path / name).write_bytes(files[name])
    (tmp_path / "probe.gd").write_text(_PROBE)
    for game, score in [(files["game.json"], proof["score"]), (json.dumps(_room()).encode(), 324)]:
        (tmp_path / "game.json").write_bytes(game)
        result = subprocess.run(
            [shutil.which("godot"), "--headless", "--path", str(tmp_path), "--script", "probe.gd",
             "--fixed-fps", "60", "--quit-after", "30"],
            capture_output=True, text=True, timeout=30, env={**os.environ, "HOME": str(tmp_path)},
        )
        log = result.stdout + result.stderr
        assert result.returncode == 0 and "ERROR:" not in log and f"ESCAPED {score}" in log, log
