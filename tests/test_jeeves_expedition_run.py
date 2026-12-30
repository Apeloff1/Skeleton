"""Replay Signal Deep runs through every supported reader and both players."""
import io
import json
import os
import shutil
import subprocess
from zipfile import ZipFile

import pytest

from skeleton.app import creator_design, creator_desktop as ui
from skeleton.app import jeeves_expedition_run as run, jeeves_studio_tools as tools
from skeleton.app.offline_cli import main as offline


def sample(contract="seeded", **overrides):
    fields = {k: v for k, _, _, v in ui._fields(ui.JEEVES, ())}
    return run.from_fields({**fields, "contract": contract, **overrides})


def route(game):
    return "".join(room["route"] for room in game["rooms"])


@pytest.mark.parametrize("contract", tools.CONTRACTS)
def test_resume_and_reopen(contract, tmp_path, capsys):
    game = sample(contract, seed="2147483647", signal="100", rooms="10", size="wide")
    moves = route(game)
    ending = run.verify(game, moves)
    assert ending["score"] == game["replay"]["salvage"] and ending["ending"] == "Extracted"
    assert ending["counts"]["extracts"] == 1 and ending["epilogue"]
    assert [r["score"] for r in ending["cleared"]] == [r["salvage"] for r in game["replay"]["checkpoints"]]
    cut = moves[:len(game["rooms"][0]["route"])]
    save = tmp_path / "checkpoint.json"
    save.write_text(json.dumps(run.checkpoint(game, cut)))
    g, log, receipt = run.load(save)
    assert g == game and log == cut and receipt["room"] == 2 and receipt["hp"] == 100
    assert receipt["cell"] == game["rooms"][1]["start"]
    mode, fields, saved = creator_design.load_project(save)
    review = ui.preview(mode, fields, authorized=True, moves=saved)
    assert f"Replayed {len(cut)} moves" in review.summary
    assert offline(["expedition", "--resume", str(save), "--godot", "--json",
                    "--out", str(tmp_path / "game.zip")]) == 0
    assert json.loads(capsys.readouterr().out)["run"] == receipt
    assert (tmp_path / "game.zip").read_bytes() == review.payload
    assert creator_design.load_project(tmp_path / "game.zip") == (mode, fields, saved)
    with ZipFile(io.BytesIO(review.payload)) as z:
        assert z.testzip() is None and "project.godot" in z.namelist()
        assert json.loads(z.read("run.json")) == run.checkpoint(game, cut)
        assert creator_design.replay(review.payload, expected=mode)[2] == z.read("index.html")
        assert json.loads(z.read("design.json")) == creator_design.document(mode, fields)


def test_import_is_bounded_and_independent_of_claimed_score(tmp_path):
    game = sample("no_damage", seed="0", signal="80", size="compact", rooms="1")
    failed = run.verify(game, "UURUUU")
    assert failed["ending"] == "Contract failed"
    good = run.checkpoint(game, route(game))
    target = tmp_path / "rejected.zip"
    save = tmp_path / "run.json"
    for bad in [dict(score=123456), dict(accepted=True), dict(moves=good["moves"] + "U"),
                dict(moves="L"), dict(moves=[]), dict(moves="LR" * 5000), dict(moves="UURUUUD"),
                dict(schema="other"), dict(project="a" * 64), dict(settings=dict(good["settings"], rooms="2"))]:
        save.write_text(json.dumps({**good, **bad}))
        with pytest.raises(ValueError):
            creator_design.load_project(save)
        assert offline(["expedition", "--resume", str(save), "--out", str(target)]) == 2
        assert not target.exists()
    save.write_text(json.dumps(good))
    assert offline(["expedition", "--resume", str(save), "--seed", "0", "--out", str(target)]) == 2
    assert not target.exists()


def test_both_players_round_trip_real_checkpoint(tmp_path):
    executable = shutil.which("chromium") or shutil.which("google-chrome")
    godot = shutil.which("godot") or shutil.which("godot4")
    if not executable or not godot:
        pytest.skip("requires local Chromium and Godot 4")
    playwright = pytest.importorskip("playwright.sync_api")
    game = sample("seeded", rooms="8", size="compact")
    moves = route(game)
    split = len(game["rooms"][0]["route"]) + 2
    with ZipFile(io.BytesIO(tools._archive(game, native=True))) as z:
        z.extractall(tmp_path)
    errors = []
    with playwright.sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=executable)
        page = browser.new_page(offline=True, viewport={"width": 340, "height": 860})
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("request", lambda req: errors.append(req.url))
        page.set_content((tmp_path / "index.html").read_text(encoding="utf-8"))
        page.evaluate("path=>{for(const d of path)step(d)}", moves[:split])
        with page.expect_download(timeout=5000) as result:
            page.locator("#saveRun").click()
        data = result.value.path().read_bytes()
        assert json.loads(data) == run.checkpoint(game, moves[:split])
        (tmp_path / "browser.json").write_bytes(data)
        before = page.evaluate("JSON.stringify([state,n,bank,moves])")
        assert not page.evaluate("d=>restore(d)", run.checkpoint(game, moves + "U"))
        assert page.evaluate("JSON.stringify([state,n,bank,moves])") == before
        page.keyboard.press("u")
        assert page.evaluate("moves") == moves[:split-1]
        page.keyboard.press("r")
        assert page.evaluate("moves") == game["rooms"][0]["route"]
        page.locator("#restart").click()
        assert page.evaluate("moves") == ""
        (tmp_path / "probe.gd").write_text(_PROBE, encoding="utf-8")
        native = subprocess.run([godot, "--headless", "--path", str(tmp_path), "--script", "probe.gd",
                                 "--quit-after", "60"], cwd=tmp_path, timeout=50,
                                env={**os.environ, "HOME": str(tmp_path)}, capture_output=True, text=True)
        assert native.returncode == 0 and "NATIVE_OK" in native.stdout and "ERROR:" not in native.stderr, (
            native.stdout, native.stderr)
        assert run.load(tmp_path / "native.json")[2]["score"] == game["replay"]["salvage"]
        page.locator("#runFile").set_input_files(tmp_path / "native.json")
        page.wait_for_function("state.end==='Extracted'", timeout=5000)
        assert page.evaluate("state.score") == game["replay"]["salvage"]
        assert not errors and page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        browser.close()


_PROBE = """extends SceneTree
func _initialize():
    call_deferred("run")
func run():
    var g = load("res://main.tscn").instantiate()
    root.add_child(g)
    await process_frame
    var path := ""
    for chamber in g.game.rooms:
        path += chamber.route
    var before = JSON.parse_string(FileAccess.get_file_as_string("res://browser.json"))
    assert(g.restore(before))
    var cut = g.moves.length()
    g.undo()
    assert(g.moves == path.left(cut-1))
    g.retry()
    assert(g.moves == g.game.rooms[0].route)
    assert(g.restore(before))
    for step in path.substr(cut):
        var key = InputEventKey.new()
        key.pressed = true
        key.keycode = {"L":KEY_LEFT, "U":KEY_W, "R":KEY_D, "D":KEY_DOWN}[step]
        g._input(key)
    assert(g.state["end"] == "Extracted")
    assert(g.state.score == g.game.replay.salvage)
    var broken = g.snapshot()
    broken.moves += "U"
    assert(not g.restore(broken))
    assert(g.moves == path and g.state["end"] == "Extracted")
    g.dialog.file_mode = FileDialog.FILE_MODE_SAVE_FILE
    g.file_selected(ProjectSettings.globalize_path("res://native.json"))
    g.restart()
    assert(g.moves.is_empty() and g.state.score == 0)
    print("NATIVE_OK")
    quit()
"""
