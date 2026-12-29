"""Exercise campaign generation, route replay and the two exported players."""
from __future__ import annotations

from io import BytesIO
import json
import os
import shutil
import subprocess
from zipfile import ZipFile

import pytest

from skeleton.app import frontier_workshop as workshop


def settings(**changes):
    return {**{name: default for name, _, _, default in workshop.options()}, **changes}


def test_campaign_boundaries_and_deterministic_archive():
    fields = settings()
    raw, summary = workshop.build(fields)
    assert "Moon Tide Survey" in summary
    assert raw == workshop.build(fields)[0] and raw != workshop.build(settings(seed="85"))[0]
    with ZipFile(BytesIO(raw)) as z:
        assert z.read("index.html") == workshop.standalone(raw)
        assert z.read("project.godot") and z.read("main.gd")
    for bad in (dict(fields, quest="<script>"), dict(fields, size=1), dict(fields, seed="-1"),
                dict(fields, seed="00084"), dict(fields, seed="100000"), dict(fields, extra=True), {}):
        with pytest.raises(ValueError):
            workshop.build(bad)
    with pytest.raises(ValueError):
        workshop.standalone(raw + b"extra")


@pytest.mark.parametrize("seed", ["0", "99999"])
def test_campaign_seed_round_trips_through_desktop_design(seed, tmp_path):
    from skeleton.app.creator_design import load
    from skeleton.app.creator_workshops import FRONTIER

    fields = settings(seed=seed)
    raw, _ = workshop.build(fields)
    with ZipFile(BytesIO(raw)) as z:
        z.extract("design.json", tmp_path)
    assert load(tmp_path / "design.json") == (FRONTIER, fields)


def test_campaign_routes_and_quest_edges_replay_across_catalog():
    from skeleton.forge.game_frontier_studio_document import load_authored_document
    from skeleton.forge.game_frontier_studio_route_assurance import verify_route_playthroughs

    quests, terrains, sizes = [row[2] for row in workshop.options()[:3]]
    assert len(quests) == len(terrains) == 50
    for i, (quest, terrain) in enumerate(zip(quests, terrains)):
        fields = settings(quest=quest, terrain=terrain, seed=str(i*91), size=sizes[i%3], difficulty="expert")
        raw, _ = workshop.build(fields)
        with ZipFile(BytesIO(raw)) as z:
            game = json.loads(z.read("campaign.json"))
            source = load_authored_document(z.read("studio.json").decode(), project_id="frontier_survey")
            audit = json.loads(z.read("routes.json"))
            cases = [{k: row[k] for k in ("scenario_id", "layer", "start", "goal", "require_alternate")}
                     for row in audit["scenarios"]]
            assert audit["passed_count"] == 12 and verify_route_playthroughs(source, cases, audit)
            assert len(game["chapters"]) == 6
            stages = source.native_quests[0].stages
            for index, level in enumerate(game["chapters"]):
                assert level["objective"] == stages[index].objective
                assert [stages[j].stage_id for j in level["exits"]] == list(stages[index].next_stage_ids)
                assert level["tiles"] == list(source.layers[index].data)
                route = level["route"]
                assert level["signal"] in route and len(route) - 1 <= level["fuel"]
                assert all(level["tiles"][i] != 2 for i in route)
                assert not set(route).intersection(level["storms"])
                assert len(set(level["coins"])) == 3
                for a, b in zip(route, route[1:]):
                    w = game["width"]
                    assert abs(a // w - b // w) + abs(a % w - b % w) == 1


@pytest.mark.skipif(not shutil.which("chromium"), reason="Chromium unavailable")
def test_browser_plays_both_branches_and_undo():
    api = pytest.importorskip("playwright.sync_api")
    raw, _ = workshop.build(settings())
    with api.sync_playwright() as p:
        browser = p.chromium.launch(executable_path=shutil.which("chromium"))
        try:
            page = browser.new_page(offline=True, viewport={"width": 350, "height": 680})
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("request", lambda r: errors.append(r.url))
            page.set_content(workshop.standalone(raw).decode())
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            results = page.evaluate("""()=>{
             function press(key){document.dispatchEvent(new KeyboardEvent('keydown',{key}))}
             function cross(last){
              press('n');let stages=[];
              while(true){
               stages.push(stage);const route=level.route;
               press('h');
               for(let n=1;n<route.length;n++){
                const dir=Object.keys(offsets).find(k=>offsets[k]===route[n]-route[n-1]);
                const button=document.querySelector('[data-dir='+dir+']');
                button.click();
                if(n===1){press('u');if(state.pos!==route[0])throw Error('undo');button.click()}
               }
               if(state.end==='won')return [stages,state.points];
               if(state.end!=='next'||stages.length>=6)throw Error('broken branch');
               press(last?String(level.exits.length):'1')
              }
             }
             return [cross(false),cross(true)]
            }""")
            assert results[0][0] != results[1][0]
            assert all(score >= len(route)*300 for route, score in results)
            assert "Campaign complete" in page.locator("#message").inner_text()
            assert not errors
        finally:
            browser.close()


@pytest.mark.skipif(not shutil.which("godot"), reason="Godot 4 unavailable")
def test_native_campaign_can_be_completed_with_keys(tmp_path):
    raw, _ = workshop.build(settings())
    with ZipFile(BytesIO(raw)) as z:
        z.extractall(tmp_path)
    (tmp_path / "probe.gd").write_text("""extends SceneTree
func _initialize():
    call_deferred("probe")
func key(game, code):
    var event = InputEventKey.new()
    event.keycode = code
    event.pressed = true
    game._input(event)
func probe():
    var game = load("res://main.tscn").instantiate()
    root.add_child(game)
    await process_frame
    for chapter in range(6):
        var route = game.level.route
        key(game, KEY_H)
        for i in range(1,route.size()):
            var dx = int(route[i]-route[i-1])
            var code = KEY_LEFT if dx==-1 else KEY_RIGHT if dx==1 else KEY_UP if dx<0 else KEY_DOWN
            key(game,code)
            if i==1:
                key(game,KEY_U)
                assert(game.state.pos==route[0])
                key(game,code)
        await process_frame
        if game.state.end=="won":
            assert(game.state.points>=300*(chapter+1))
            print("CAMPAIGN_WON ",game.state.points)
            quit()
            return
        assert(game.state.end=="next")
        key(game,KEY_1)
    quit(1)
""", encoding="utf-8")
    result = subprocess.run([shutil.which("godot"), "--headless", "--fixed-fps", "60",
                             "--path", str(tmp_path), "--script", "probe.gd", "--quit-after", "90"],
                            text=True, capture_output=True, timeout=30,
                            env={**os.environ, "HOME": str(tmp_path)})
    output = result.stdout + result.stderr
    assert result.returncode == 0 and "CAMPAIGN_WON" in output and "ERROR:" not in output, output
