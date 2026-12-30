"""Cross-player course, weather, steering, replay and shipwreck recovery checks."""
from __future__ import annotations

from base64 import b64encode
from hashlib import sha256
from io import BytesIO
import json
import os
import shutil
import subprocess
from zipfile import ZipFile

import pytest

from skeleton.app import tides_workshop as tides


def fields(**changes):
    return {**{k: v for k, _, _, v in tides.options()}, **changes}


@pytest.fixture(scope="module")
def project():
    payload, _ = tides.build(fields())
    with ZipFile(BytesIO(payload)) as z:
        assert not z.testzip()
        return {name: z.read(name) for name in z.namelist()}


def test_repeatable_zip_and_guarded_rebuild(project):
    from skeleton.app.creator_design import document

    fields_reversed = dict(reversed(list(fields().items())))
    payload, _ = tides.build(fields_reversed)
    assert payload == tides.build(fields())[0]
    assert len(payload) < 512 * 1024 and max(map(len, project.values())) < 1024 * 1024
    assert json.loads(project["design.json"]) == document("Tides", fields())
    assert tides.standalone(payload) == project["index.html"]
    with pytest.raises(ValueError):
        tides.standalone(payload + b"new data")
    script = project["index.html"].split(b"<script>")[1].split(b"</script>")[0]
    assert b"script-src 'sha256-" + b64encode(sha256(script).digest()) + b"'" in project["index.html"]


@pytest.mark.parametrize("change", [
    {"seed": 21}, {"seed": "00042"}, {"seed": "100000"}, {"seed": "-1"}, {"sail": "blue"},
    {"weather": True}, {"length": "long"}, {"trust": "true"}, {"hull": "</script>"},
])
def test_reject_unknown_or_ill_typed_controls(change):
    with pytest.raises(ValueError):
        tides.build(fields(**change))


@pytest.mark.parametrize("coast,sky,weather,hull,length,difficulty,sail,seed", [
    ("fjord", "daybreak", "squall", "cutter", "passage", "gale", "indigo", "0"),
    ("atoll", "noon", "breeze", "skiff", "voyage", "patrol", "mint", "99999"),
    ("volcanic", "midnight", "gusts", "catamaran", "sprint", "training", "amber", "574"),
])
def test_wind_water_and_gate_reachability(coast, sky, weather, hull, length, difficulty, sail, seed):
    request = fields(coast=coast, sky=sky, weather=weather, hull=hull, length=length,
                     difficulty=difficulty, sail=sail, seed=seed)
    payload, _ = tides.build(request)
    with ZipFile(BytesIO(payload)) as z:
        game = json.loads(z.read("course.json"))
        proof = json.loads(z.read("route.json"))
        ocean = json.loads(z.read("ocean.json"))
        assert proof["course_sha256"] == sha256(z.read("course.json")).hexdigest()
    assert game["settings"] == request
    assert ocean["scene"]["realism_audit"]["reference_checks_passed"]
    assert not ocean["scene"]["governance"]["runtime_admitted"]
    assert abs(ocean["volume_error_m3"]) <= ocean["max_error_m3"]
    assert ocean["displacement_m3"] > 0 and len(ocean["wind"]) == len(game["gates"])
    assert game["tide"] == round(ocean["scene"]["tides"]["water_height_m"], 2)
    assert len(proof["steps"]) == proof["ticks"] == proof["crossings"][-1]["tick"]
    assert set(proof["steps"]) <= set("L.R")
    for gate, sail_wind, record in zip(game["gates"], ocean["wind"], proof["crossings"], strict=True):
        assert abs(record["x"] - gate["x"]) == record["distance"] <= gate["width"]
        assert gate["drift"] == sail_wind["drift"]
        assert game["speed"] + gate["drive"] > 100


@pytest.mark.skipif(not shutil.which("chromium"), reason="Chromium unavailable")
def test_browser_helm_and_recovery(project):
    api = pytest.importorskip("playwright.sync_api")
    proof = json.loads(project["route.json"])
    with api.sync_playwright() as p:
        b = p.chromium.launch(executable_path=shutil.which("chromium"))
        try:
            page = b.new_page(offline=True, viewport={"width": 320, "height": 720})
            issues = []
            page.on("request", lambda r: issues.append(r.url))
            page.on("pageerror", lambda e: issues.append(str(e)))
            # Advance frames explicitly to keep input tests independent of CPU load.
            page.evaluate("window.requestAnimationFrame = cb => {window.pump = cb}")
            page.set_content(project["index.html"].decode())
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            page.keyboard.down("ArrowLeft")
            page.evaluate("pump(10);pump(130)")
            assert page.evaluate("state.x < 0 && state.ticks === 3")
            page.keyboard.up("ArrowLeft")
            page.keyboard.press("Space")
            assert page.evaluate("state.phase==='paused'")
            page.keyboard.press("h")
            assert page.locator("#meter").is_hidden()
            page.keyboard.press("r")
            assert page.evaluate("state.ticks===0 && state.phase==='ready'")
            lost = page.evaluate("""()=>{
                toggle();for(let i=0;i<5000&&state.phase==='running';i++)tick(1,1);
                return [state.phase,state.i,state.lives]
            }""")
            assert lost == ["lost", 0, 0]
            result = page.evaluate("""steps=>{
                toggle();const hits=[];
                for(const ch of steps){
                    const i=state.i;tick('L.R'.indexOf(ch)-1,0);
                    if(i!==state.i)hits.push([state.ticks,state.x,state.score]);
                }
                return [state.phase,hits]
            }""", proof["steps"])
            assert result == ["won", [[r["tick"], r["x"], r["score"]] for r in proof["crossings"]]]
            page.evaluate("document.getElementById('replay').click()")
            page.evaluate("for(let i=0;i<tape.length;i++)tick(1,1)")
            assert page.evaluate("[state.phase,state.score]") == ["won", proof["score"]]
            assert not issues
        finally:
            b.close()


_PROBE = """extends SceneTree
func _initialize():
    call_deferred("run")
func run():
    var g = load("res://main.tscn").instantiate()
    root.add_child(g)
    await process_frame
    var proof = JSON.parse_string(FileAccess.get_file_as_string("res://route.json"))
    assert(g.boat.mesh.get_surface_count() == 1 and g.buoys.size()==proof.crossings.size())
    g.action.pressed.emit()
    g.toggle()
    g.step(1,1)
    assert(g.ticks==0 and g.phase=="paused")
    g.toggle()
    for i in range(5000):
        if g.phase!="running":break
        g.step(1,1)
    assert(g.phase=="lost" and not g.lives and not g.gate)
    g.toggle()
    for ch in proof.steps:
        var old = g.gate
        g.step("L.R".find(ch)-1,0)
        if g.gate>old:
            var crossing = proof.crossings[old]
            assert(g.x==crossing.x and g.score==crossing.score and g.ticks==crossing.tick)
    assert(g.phase=="won" and g.score==proof.score)
    g.draw_hud()
    g.watch.pressed.emit()
    assert(g.replaying)
    for i in range(g.tape.size()):
        g.step(1,1)
    assert(g.phase=="won" and g.score==proof.score)
    g.reset()
    assert(g.score==0 and g.tape.is_empty() and g.buoys[0].visible)
    print("RESCUE_OK ",int(proof.score))
    quit()
"""


@pytest.mark.skipif(not shutil.which("godot"), reason="Godot 4 unavailable")
def test_native_crossings_and_replay(project, tmp_path):
    for key in ["main.gd", "main.tscn", "project.godot", "models.json", "course.json", "route.json"]:
        (tmp_path/key).write_bytes(project[key])
    (tmp_path/"probe.gd").write_text(_PROBE)
    run = subprocess.run([shutil.which("godot"), "--headless", "--path", str(tmp_path), "--script",
                          "probe.gd", "--fixed-fps", "30", "--quit-after", "20"],
                         timeout=45, capture_output=True, text=True, env={**os.environ, "HOME": str(tmp_path)})
    score = json.loads(project["route.json"])["score"]
    log = run.stdout + run.stderr
    assert run.returncode == 0 and "ERROR:" not in log and f"RESCUE_OK {score}" in log, log
