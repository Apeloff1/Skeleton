"""The Quest player's two runtimes agree on every decision sequence."""
from __future__ import annotations

from base64 import b64encode
from hashlib import sha256
from io import BytesIO
from itertools import product
import json
import os
import shutil
import subprocess
from zipfile import ZipFile

import pytest

from skeleton.ai.game_builder.studio_ecosystem_quest import quest_progress, replay_quest
from skeleton.ai.game_builder.studio_quest_branch_review import compile_quest_branch_handoff
from skeleton.app import quest_workshop as workshop


def settings(**custom):
    return {k: custom.get(k, d) for k, _, _, d in workshop.options()}


def files(raw):
    with ZipFile(BytesIO(raw)) as archive:
        assert not archive.testzip()
        return {name: archive.read(name) for name in archive.namelist()}


@pytest.fixture(scope="module")
def story():
    payload, _ = workshop.build(settings(objective="beacon", difficulty="storm", seed="919"))
    return files(payload)


@pytest.mark.parametrize("change", [
    {"seed": "09"}, {"seed": "100000"}, {"seed": False}, {"cargo": None}, {"difficulty": "0"},
    {"length": []}, {"role": "constructor"}, {"objective": "free "}, {"realm": "internet"},
])
def test_invalid_inputs(change):
    with pytest.raises(ValueError):
        workshop.build(settings(**change))


def test_no_extra_settings():
    with pytest.raises(ValueError):
        workshop.build(dict(settings(), reviewed="yes"))


@pytest.mark.parametrize("length,chapters,realm,cargo,role,target,seed", [
    ("short", 4, "glacier", "tools", "engineer", "harbor", "0"),
    ("full", 6, "dunes", "seeds", "botanist", "gardens", "38"),
    ("saga", 8, "volcano", "oil", "pilot", "fleet", "99999"),
])
def test_bound_projects_and_review_drafts(length, chapters, realm, cargo, role, target, seed):
    design = settings(length=length, realm=realm, cargo=cargo, role=role, objective=target, seed=seed)
    payload, summary = workshop.build(design)
    assert str(2**chapters) + " routes" in summary and len(payload) < 524288
    project = files(payload)
    assert max(map(len, project.values())) <= 1048576
    assert len([key for key in project if key.startswith("review/")]) == 5
    assert json.loads(project["design.json"])["settings"] == design
    docs = json.loads(project["quest.json"])
    proof = json.loads(project["proof.json"])
    assert proof["coverage"]["coverage_complete"] is True
    assert proof["softlocks"]["expanded_states"] == 2**(chapters+1)-1
    assert proof["softlocks"]["terminal_softlock_witness"] is None
    assert proof["softlocks"]["search_exhaustive"]
    assert proof["comparison"]["left_only_endings"] == [target]
    for group in ("comparison", "dialogue", "crew"):
        assert proof[group]["playable_handoff_allowed"] is False
        assert proof[group]["release_certified"] is False
    assert proof["causes"]["reviewed"] is False
    assert not any(x["reviewed"] for x in proof["chronology"]["rows"])
    assert not any(x["reviewed"] for x in proof["dialogue"]["authoring"]["lines"])
    with pytest.raises(ValueError):
        compile_quest_branch_handoff(docs, proof["comparison"], authorized=True)
    for witness in proof["coverage"]["witnesses"]:
        session = replay_quest(docs, witness["actions"], authorized=True)
        assert session.digest == witness["session_digest"]
        assert quest_progress(session, docs)["sandbox_endings_eligible"] == [witness["ending_id"]]


def test_project_rebuild_exactly_matches_story_and_pin(story):
    design = json.loads(story["design.json"])
    payload, _ = workshop.build(dict(reversed(list(design["settings"].items()))))
    assert story == files(payload)
    html = workshop.standalone(payload)
    assert html == story["index.html"]
    script = html.split(b"<script>")[1].split(b"</script>")[0]
    assert b"script-src 'sha256-" + b64encode(sha256(script).digest()) + b"'" in html
    with pytest.raises(ValueError):
        workshop.standalone(payload + b"tamper")


def outcomes(story):
    game = json.loads(story["game.json"])
    docs = json.loads(story["quest.json"])
    stats = []
    for path in product(range(2), repeat=len(game["chapters"])):
        counts = game["start"].copy()
        actions = []
        loss = 0
        for chapter, j in zip(game["chapters"], path, strict=True):
            option = chapter["answers"][j]
            actions.append([chapter["id"], option["id"]])
            actor = option["ally"]
            old = counts[actor]
            counts[actor] += option["trust"]
            counts["fuel"] += option["fuel"] + int(old < 16 <= counts[actor])
            loss -= min(0, counts["fuel"])
            counts["fuel"] = max(counts["fuel"], 0)
        session = replay_quest(docs, actions, authorized=True)
        end, = quest_progress(session, docs)["sandbox_endings_eligible"]
        score = (40 + counts["rue"] + counts["ivo"] + 3 * counts["fuel"] - 10*loss
                 + 25 * int(end == game["settings"]["objective"]))
        stats.append([end, max(score, 0), counts["rue"], counts["ivo"], counts["fuel"], loss])
    return stats


@pytest.mark.skipif(not shutil.which("chromium"), reason="local Chromium required")
def test_editor_progress_recovery_and_browser_routes(story):
    api = pytest.importorskip("playwright.sync_api")
    errors = []
    with api.sync_playwright() as p:
        b = p.chromium.launch(executable_path=shutil.which("chromium"))
        try:
            c = b.new_context(offline=True, accept_downloads=True)
            page = c.new_page()
            page.set_default_timeout(9000)
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
            sources = {"http://127.0.0.1/": story["index.html"]}

            def offline(route):
                if route.request.url in sources:
                    route.fulfill(body=sources[route.request.url], content_type="text/html; charset=utf-8")
                else:
                    errors.append(route.request.url)
                    route.abort()

            def download(selector):
                with page.expect_download() as file:
                    page.click(selector)
                return file.value.path().read_bytes()

            page.route("**/*", offline)
            page.goto("http://127.0.0.1/")
            played = page.evaluate("""()=>{
              const paths = [], total=game.chapters.length;
              for(let n=0;n<2**total;n++){
                document.getElementById('reset').click();
                for(let j=total-1;j>=0;j--)
                  document.querySelectorAll('#answers button')[(n>>j)&1].click();
                const s=summarize();
                paths.push([s.ending,s.score,s.rue,s.ivo,s.fuel,s.rescues])
              }
              return paths;
            }""")
            assert played == outcomes(story)
            page.keyboard.press("r")
            page.keyboard.press("2")
            page.keyboard.press("1")
            page.keyboard.press("u")
            assert page.evaluate("path") == [1]
            page.click("#write")
            page.fill("#book", "")
            page.click("#apply")
            assert page.is_visible("#editor")
            title = "Light </script><script>window.bad=1</script> $&"
            page.fill("#book", title)
            page.select_option("#page", "0")
            page.fill('[data-field="tether-line"]', "A new opening & a choice.")
            page.click("#apply")
            saved = download("#save")
            sources["http://127.0.0.1/edited"] = download("#export")
            page.click("#reset")
            for invalid in (dict(path=[2]), dict(path=[False]), dict(source="other"), dict(score=2500)):
                data = json.dumps({**json.loads(saved), **invalid}).encode()
                page.set_input_files("#file", dict(name="bad.json", mimeType="application/json", buffer=data))
                page.wait_for_function("()=>document.querySelector('#notice').textContent.includes('unchanged')")
                assert not page.evaluate("path")
                page.click("#reset")
            page.set_input_files("#file", dict(name="mine.json", mimeType="application/json", buffer=saved))
            page.wait_for_function("()=>document.querySelector('#notice').textContent.includes('restored')")
            assert page.evaluate("path") == [1]
            page.goto("http://127.0.0.1/edited")
            assert page.inner_text("#title") == title and not page.evaluate("window.bad")
            assert page.inner_text("#question") == "A new opening & a choice."
            for width in [320, 480, 740, 1100]:
                page.set_viewport_size(dict(width=width, height=800))
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.click('[data-answer="0"]')
            page.click("#log summary")
            page.click("#history button")
            assert not page.evaluate("path") and not errors
        finally:
            b.close()


_NATIVE_TEST = """extends SceneTree
func _initialize():
    call_deferred("run")

func run():
    var ui = load("res://main.tscn").instantiate()
    root.add_child(ui)
    await process_frame
    var rows := []
    var n = ui.game.chapters.size()
    for i in range(1 << n):
        ui.reset()
        for j in range(n-1, -1, -1):
            var k = (i >> j) & 1
            if j % 2 == 0:
                var evt = InputEventKey.new()
                evt.keycode = KEY_1 if k == 0 else KEY_2
                evt.pressed = true
                ui._input(evt)
            else:
                var pad = InputEventJoypadButton.new()
                pad.button_index = JOY_BUTTON_A if k == 0 else JOY_BUTTON_B
                pad.pressed = true
                ui._input(pad)
        var s = ui.state
        rows.append([s.ending, s.score, s.rue, s.ivo, s.fuel, s.rescues])
        ui.rewind()
        if ui.choices.size() != n-1 or ui.state.ending != "":
            quit(1)
            return
    print("RESULTS ",JSON.stringify(rows))
    quit()
"""


@pytest.mark.skipif(not shutil.which("godot"), reason="local Godot 4 required")
def test_native_all_routes(story, tmp_path):
    for name in ("project.godot", "main.gd", "main.tscn", "game.json"):
        (tmp_path / name).write_bytes(story[name])
    (tmp_path / "probe.gd").write_text(_NATIVE_TEST, encoding="utf-8")
    result = subprocess.run(["godot", "--headless", "--path", str(tmp_path), "--script", "probe.gd",
                             "--quit-after", "25"], env={**os.environ, "HOME": str(tmp_path)},
                            capture_output=True, text=True, timeout=50)
    assert result.returncode == 0 and "ERROR:" not in result.stdout + result.stderr, result.stderr
    row, = [s for s in result.stdout.splitlines() if s.startswith("RESULTS ")]
    assert json.loads(row[8:]) == outcomes(story)
