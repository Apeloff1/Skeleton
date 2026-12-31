"""Replay only verified Signal Deep input across room boundaries and both players."""
import json
import os
import shutil
import subprocess
from zipfile import ZipFile

import pytest

from skeleton.app import creator_desktop, creator_design
from skeleton.app import jeeves_expedition_run as run
from skeleton.app import jeeves_studio_tools as tools
from skeleton.app.offline_cli import main as offline


@pytest.fixture
def voyage(tmp_path):
    game = tools._build(dict(kit="runner", difficulty="normal", size="compact",
                             seed=0, rooms=4, signal=80, era="crystal", contract="seeded"))
    paths = [room["route"] for room in game["rooms"]]
    path = "".join(paths)
    save = tmp_path / "complete.json"
    save.write_text(json.dumps(run.checkpoint(game, path)), encoding="utf-8")
    return game, paths, path, save


def test_room_markers_come_from_actual_moves_and_partial_progress(voyage):
    game, paths, path, save = voyage
    report = run.load(save)[2]
    assert report["rooms_cleared"] == len(game["rooms"]) == len(report["entrances"])
    cursor = 0
    for room, entry, moves in zip(game["rooms"], report["entrances"], paths, strict=True):
        state = run.verify(game, path[:cursor])
        assert entry == {"room": state["room"], "move": cursor,
                         "score": state["score"], "name": room["name"]}
        assert state["hp"] == 100 and state["cell"] == room["start"]
        assert state["rooms_cleared"] == state["room"] - 1
        cursor += len(moves)
    # A safe return to the entrance adds two genuine moves before the exit.
    first = path[0]
    reverse = {"U": "D", "D": "U", "R": "L"}[first]
    altered = run.verify(game, first + reverse + paths[0])
    assert altered["entrances"][1]["move"] == len(paths[0]) + 2
    assert altered["entrances"][1]["score"] == report["entrances"][1]["score"]


def test_branch_enters_desktop_and_native_archive_without_changing_original(voyage, tmp_path, capsys):
    game, paths, path, save = voyage
    branch = tmp_path / "branch.json"
    assert offline(["expedition", "--resume", str(save), "--at-room", "2", "--save-run", str(branch), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["run"] == run.verify(game, paths[0])
    assert report["created"] and report["bytes"] == branch.stat().st_size
    expected = creator_desktop.JEEVES, run.fields_for(game), paths[0]
    assert creator_design.load_project(branch) == expected
    target = tmp_path / "again.zip"
    assert offline(["expedition", "--resume", str(save), "--at-move", str(len(paths[0])),
                    "--out", str(target), "--godot"]) == 0
    assert creator_design.load_project(target) == expected
    with ZipFile(target) as archive:
        assert json.loads(archive.read("run.json")) == json.loads(branch.read_bytes())
    for selector in [["--at-room", "0"], ["--at-room", "5"], ["--at-move", "-1"],
                     ["--at-move", str(len(path) + 1)]]:
        other = tmp_path / "invalid.json"
        assert offline(["expedition", "--resume", str(save), *selector, "--save-run", str(other)]) == 2
        assert not other.exists()
    assert offline(["expedition", "--at-room", "2"]) == 2
    assert offline(["expedition", "--resume", str(save), "--godot", "--save-run", str(other)]) == 2
    assert not other.exists()
    assert offline(["expedition", "--resume", str(branch), "--save-run", str(save)]) == 2
    assert run.load(save)[1] == path
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(run.checkpoint(game, path + "U")), encoding="utf-8")
    assert offline(["expedition", "--resume", str(bad), "--at-move", "0", "--save-run", str(other)]) == 2
    assert not other.exists()


def test_offline_timeline_seek_undo_reject_and_branch(voyage, tmp_path):
    browser = shutil.which("chromium") or shutil.which("google-chrome")
    if not browser:
        pytest.skip("local Chromium required")
    playwright = pytest.importorskip("playwright.sync_api")
    game, paths, path, save = voyage
    project = tmp_path / "play.zip"
    project.write_bytes(tools._archive(game))
    with ZipFile(project) as z:
        html = z.read("index.html").decode()
    with playwright.sync_playwright() as api:
        b = api.chromium.launch(executable_path=browser)
        page = b.new_page(offline=True)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("request", lambda r: errors.append(r.url))
        page.set_default_timeout(6000)
        page.set_content(html)
        for width in (320, 390, 701, 1040):
            page.set_viewport_size({"width": width, "height": 900})
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        page.locator("#runFile").set_input_files(save)
        page.wait_for_function("state.end==='Extracted'")
        assert page.locator("#jumpRoom option").count() == 5
        checkpoint = len(paths[0])
        page.locator("#jumpRoom").select_option(str(checkpoint))
        assert page.evaluate("[moves,n,state.hp]") == [paths[0], 1, 100]
        page.locator("#undo").click()
        assert page.evaluate("[moves,n]") == [paths[0][:-1], 0]
        page.locator("#redo").click()
        assert page.evaluate("[moves,n,state.score]") == [paths[0], 1, run.verify(game, paths[0])["score"]]
        with page.expect_download() as result:
            page.locator("#saveRun").click()
        assert run.decode_run(result.value.path().read_bytes())[1] == paths[0]
        assert not page.evaluate("data=>restore(data)", run.checkpoint(game, path + "L"))
        page.locator("#latest").click()
        assert page.evaluate("[moves,n,state.end]") == [path, 3, "Extracted"]
        slider = page.locator("#seek")
        slider.press("Home")
        assert page.evaluate("moves") == ""
        slider.press("ArrowRight")
        assert page.evaluate("moves") == path[0]
        # Walking back from the very first step starts a new branch.
        reverse = {"U": "D", "D": "U", "R": "L"}[path[0]]
        page.locator(f'[data-move="{reverse}"]').click()
        assert page.evaluate("[moves,recording,entrances]") == [path[0] + reverse] * 2 + [[0]]
        assert page.locator("#latest").is_disabled() and page.locator("#redo").is_disabled()
        assert not errors
        b.close()


def test_godot_timeline_resumes_and_preserves_marks_on_failure(voyage, tmp_path):
    godot = shutil.which("godot") or shutil.which("godot4")
    if not godot:
        pytest.skip("local Godot 4 required")
    game, paths, path, _ = voyage
    project = tmp_path / "play.zip"
    project.write_bytes(tools._archive(game, native=True, moves=path))
    with ZipFile(project) as z:
        z.extractall(tmp_path)
    (tmp_path / "timeline.gd").write_text(_NATIVE_TEST, encoding="utf-8")
    player = subprocess.run([godot, "--headless", "--path", str(tmp_path), "--script", "timeline.gd",
                             "--quit-after", "60"], cwd=tmp_path, timeout=50,
                            env={**os.environ, "HOME": str(tmp_path)}, capture_output=True, text=True)
    assert player.returncode == 0 and "TIMELINE_OK" in player.stdout and "ERROR:" not in player.stderr, (
        player.stdout, player.stderr)
    assert run.load(tmp_path / "branch.json")[1] == paths[0]


_NATIVE_TEST = '''extends SceneTree
func _initialize():
    call_deferred("check")

func check():
    var g = load("res://main.tscn").instantiate()
    root.add_child(g)
    await process_frame
    var reference = g.initial.duplicate(true)
    assert(g.matches_project(g.game, reference, reference.project))
    reference.settings.seed = "987"
    assert(not g.matches_project(g.game, reference, reference.project))
    reference = g.initial.duplicate(true)
    reference.schema = "invalid"
    assert(not g.matches_project(g.game, reference, reference.project))
    var path = g.recording
    var first = g.game.rooms[0].route
    assert(g.state["end"] == "Extracted")
    assert(g.entrances.size() == 4)
    g.jump_room(-1)
    g.jump_room(-1)
    assert(g.index == 1 and g.moves == first)
    g.undo()
    assert(g.index == 0 and g.moves == first.left(-1))
    g.redo()
    assert(g.index == 1 and g.moves == first)
    var bad = g.snapshot()
    bad.moves = path + "L"
    assert(not g.restore(bad))
    assert(g.moves == first and g.recording == path and g.entrances.size() == 4)
    g.dialog.file_mode = FileDialog.FILE_MODE_SAVE_FILE
    g.file_selected(ProjectSettings.globalize_path("res://branch.json"))
    g.jump_room(1)
    assert(g.index == 2)
    g.latest()
    assert(g.state["end"] == "Extracted" and g.moves == path)
    g.seek_move(1, "Start")
    assert(g.advance({"U":"D","D":"U","R":"L"}[path[0]]))
    assert(g.moves == g.recording and g.entrances == [0])
    g.restart()
    assert(g.recording.is_empty() and g.entrances == [0])
    print("TIMELINE_OK")
    quit()
'''
