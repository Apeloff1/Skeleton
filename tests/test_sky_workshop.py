"""Exercise the same Sky Atlas campaign in the creator, browser and Godot."""
from __future__ import annotations

from base64 import b64encode
from hashlib import sha256
from io import BytesIO
import json
import math
import shutil
import subprocess
from zipfile import ZipFile

import pytest

from skeleton.app import creator_design, creator_workshops, sky_workshop as sky


def settings(**changes):
    return {**{key: default for key, _, _, default in sky.options()}, **changes}


@pytest.fixture(scope="module", params=[
    settings(),
    settings(seed="0", islands="5", detail="0", foliage="0", shadow="0",
             controller="accessible", navigation="guided"),
    settings(seed="99999", islands="9", detail="100", foliage="100", shadow="100",
             controller="handheld", navigation="expert"),
], ids=("compass", "guided-minimum", "expert-maximum"))
def project(request):
    fields = request.param
    payload, _ = sky.build(fields)
    with ZipFile(BytesIO(payload)) as archive:
        assert archive.testzip() is None
        files = {name: archive.read(name) for name in archive.namelist()}
    return fields, payload, files


@pytest.mark.parametrize("change", [
    {"seed": "01"}, {"seed": "100000"}, {"islands": "4"}, {"islands": "10"},
    {"shadow": "101"}, {"controller": "automatic"}, {"detail": "1.5"},
    {"navigation": "</script>"}, {"foliage": False}, {"trusted_local_operator": "true"},
])
def test_invalid_controls_rejected_before_export(change):
    with pytest.raises(ValueError):
        sky.build(settings(**change))


def test_creator_rebuild_and_replay_evidence(project):
    fields, payload, files = project
    mode = creator_workshops.SKY
    assert creator_workshops.workshop(mode) is sky
    page = files["index.html"]
    script = page.split(b"<script>")[1].split(b"</script>")[0]
    assert b"script-src 'sha256-" + b64encode(sha256(script).digest()) + b"'" in page
    assert json.loads(files["design.json"]) == creator_design.document(mode, fields)
    assert creator_design.replay(payload, expected=mode) == (mode, fields, files["index.html"])
    if fields["navigation"] == "compass":
        with pytest.raises(ValueError, match="export has changed"):
            sky.standalone(payload + b"altered")

    def load(name):
        return json.loads(files[f"game/frontier/{name}.json"])

    assert load("controller")["profile_id"] == fields["controller"]
    visuals = load("visuals_manifest")["design"]
    for setting, key in (("detail", "detail_scale"), ("foliage", "foliage_density"),
                         ("shadow", "shadow_strength")):
        assert visuals[key] == int(fields[setting]) / 100
    world = load("expedition")
    assert sum(p["waypoint_id"].startswith("island_") for p in world["waypoints"]) == int(fields["islands"])
    report = json.loads(files["replay-check.json"])
    journals = json.loads(files["voyages.json"])
    assert len(journals) == 3
    assert report["authored_endings"] == report["earned_endings"]
    assert {s["ending_id"] for s in report["verified_sessions"]} == {"cartographer", "rescuer", "wanderer"}
    assert not report["production_release_certified"] and not report["real_native_run_observed"]
    for journal, session in zip(journals, report["verified_sessions"], strict=True):
        assert journal["world_digest"] == report["world_digest"] == world["world_digest"]
        assert journal["completed"] and journal["head"] == session["session_head"]
        assert journal["events"][-1]["position"] in world["destinations"]


@pytest.mark.skipif(not shutil.which("chromium"), reason="Chromium unavailable")
def test_browser_play_all_endings_by_keyboard_offline(project):
    api = pytest.importorskip("playwright.sync_api")
    fields, _, files = project
    aid = fields["navigation"]
    issues = []
    with api.sync_playwright() as p:
        browser = p.chromium.launch(executable_path=shutil.which("chromium"))
        try:
            page = browser.new_page(offline=True, viewport={"width": 375, "height": 667})
            page.set_default_timeout(3000)
            page.on("request", lambda request: issues.append(request.url))
            page.on("pageerror", lambda error: issues.append(str(error)))
            page.set_content(files["index.html"].decode())
            chart = page.evaluate("map")
            assert chart["aid"] == aid and chart["seed"] == int(fields["seed"])
            buttons = page.locator("#actions button")
            buttons.first.press("Enter")
            page.locator("#restart").press("Enter")
            assert buttons.count() == 3
            journals = json.loads(files["voyages.json"])
            for branch, (voyage, journal) in enumerate(zip(chart["voyages"], journals, strict=True)):
                assert voyage["receipt"] == journal["head"]
                buttons.nth(branch).press("Enter")
                events = journal["events"] if branch == 2 else journal["events"][1:]
                for index, (step, event) in enumerate(zip(voyage["steps"], events, strict=True)):
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                    assert page.evaluate("position") == step["start"]
                    if event["input"]["kind"] == "dialogue":
                        assert buttons.count() == 1 and buttons.first.inner_text() == step["reply"]
                        buttons.first.press("Enter")
                        continue
                    assert step["target"] == event["position"]
                    x, y = chart["points"][step["start"]]
                    u, v = chart["points"][step["target"]]
                    angle = math.atan2(u - x, v - y)
                    heading = "N NE E SE S SW W NW".split()[math.floor(angle * 4 / math.pi + 0.5) % 8]
                    labels = buttons.all_text_contents()
                    assert len(labels) == (5 if aid == "expert" else 3)
                    correct = [label.split()[0] for label in labels].index(heading)
                    assert ("planned route" in labels[correct]) == (aid == "guided")
                    highlights = page.locator("#actions .planned").all_text_contents()
                    assert highlights == ([labels[correct]] if aid == "guided" else [])
                    assert ("bearing" in page.locator("#story").inner_text()) == (aid != "expert")
                    if branch and index == 0:
                        buttons.nth((correct + 1) % len(labels)).press("Enter")
                        assert "Off course" in page.locator("#message").inner_text()
                        assert "1 correction" in page.locator("#log").inner_text()
                        assert page.evaluate("position") == step["start"]
                    buttons.nth(correct).press("Enter")
                assert page.locator("#title").inner_text() == voyage["ending"]
                assert ("Perfect" in page.locator("#story").inner_text()) == (branch == 0)
                assert f"{branch + 1} / 3" in page.locator("#log").inner_text()
                buttons.first.press("Enter")
            assert all(label.startswith("✓") for label in buttons.all_text_contents())
            assert not issues
        finally:
            browser.close()


def test_godot_autoplay_completes_the_exported_route(project, tmp_path):
    godot = shutil.which("godot4") or shutil.which("godot")
    if not godot or not subprocess.check_output([godot, "--version"], timeout=15).startswith(b"4."):
        pytest.skip("Godot 4 unavailable")
    _, _, files = project
    for name, data in files.items():
        if name == "project.godot" or name.startswith("game/"):
            path = tmp_path / name
            assert path.resolve().is_relative_to(tmp_path.resolve())
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
    result = subprocess.run(
        [godot, "--headless", "--path", str(tmp_path), "--quit-after", "500", "--", "--expedition-autoplay"],
        capture_output=True, text=True, timeout=45, check=True,
    )
    assert "ERROR:" not in result.stderr
    recipe = json.loads(files["game/frontier/autoplay.json"])
    markers = [line for line in result.stdout.splitlines() if line.startswith("EXPEDITION_COMPLETE ")]
    assert len(markers) == 1, result.stderr
    completion = json.loads(markers[0].split(" ", 1)[1])
    assert completion["completed"] and completion["steps"] == len(recipe["steps"])
    for key in ("world_digest", "route_digest"):
        assert completion[key] == recipe[key]
