"""Cross-check every legal first-clear order and drive the offline route planner."""
from hashlib import sha256
from io import BytesIO
from itertools import permutations
import json
import shutil
from zipfile import ZipFile

import pytest

from skeleton.app import arcade_workshop as arcade


def project(**changes):
    fields = {k: default for k, _, _, default in arcade.options()}
    raw, _ = arcade.build(dict(fields, **changes))
    with ZipFile(BytesIO(raw)) as archive:
        return {f: archive.read(f) for f in archive.namelist()}


@pytest.mark.parametrize("path,total", [("linear", 1), ("fork", 20), ("open", 5040)])
def test_planner_matches_all_legal_permutations_and_stage_rewards(path, total):
    files = project(path=path, chapters="7")
    proof = json.loads(files["review.json"])
    assert proof["source_sha256"] == sha256(files["campaign.json"]).hexdigest()
    assert {g["name"] for g in proof["checks"] if g["passed"]} == {"world", "assets", "economy_integrity"}
    assert {a["path"] for a in proof["manifest"]} == set(files) - {"index.html", "README.txt", "review.json"}
    for entry in proof["manifest"]:
        data = files[entry["path"]]
        assert len(data) == entry["bytes"] and sha256(data).hexdigest() == entry["sha256"]
    stages = json.loads(files["campaign.json"])["stages"]
    states = proof["planner"]["states"]
    assert states["0"]["orders"] == total
    assert sum(len(row["choices"]) for row in states.values()) == proof["planner"]["transitions"]
    reached = set()
    count = 0
    for order in permutations(range(7)):
        mask = xp = 0
        for j, i in enumerate(order):
            state = states[str(mask)]
            reached.add(str(mask))
            if not set(stages[i]["needs"]).issubset(order[:j]):
                assert i not in state["choices"]
                break
            assert i in state["choices"]
            mask |= 1 << i
            xp += stages[i]["reward"]
            reached.add(str(mask))
            after = states[str(mask)]
            assert after["xp"] == xp
            assert after["rank"] == after["points"] + 1
            assert 100 * after["points"] ** 2 <= xp < 100 * after["rank"] ** 2
        else:
            count += 1
    assert reached == states.keys()
    assert count == total


def test_reject_ledger_and_grid_drift(monkeypatch):
    from dataclasses import replace
    from skeleton.app import arcade_review

    play = arcade_review.complete_campaign_chapter

    def overpay(*args):
        hero = play(*args)
        return replace(hero, experience=hero.experience + 1)

    with monkeypatch.context() as patch:
        patch.setattr(arcade_review, "complete_campaign_chapter", overpay)
        with pytest.raises(ValueError, match="reward"):
            project(path="linear", chapters="3")

    check = arcade_review.review

    def swap(campaign, files):
        files["maps/01.json"] = files["maps/02.json"]
        return check(campaign, files)

    monkeypatch.setattr(arcade_review, "review", swap)
    with pytest.raises(ValueError, match="stage export"):
        project()


def test_browser_planner_tracks_edits_and_never_unlocks_a_stage():
    engine = pytest.importorskip("playwright.sync_api")
    exe = shutil.which("chromium") or shutil.which("google-chrome")
    if not exe:
        pytest.skip("Chromium required")
    html = project(path="fork", chapters="5", enemies="0", pickups="4")["index.html"]
    errors = []
    with engine.sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=exe)
        context = browser.new_context(offline=True, accept_downloads=True, viewport={"width": 350, "height": 820})

        def open_game(data):
            page = context.new_page()
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("request", lambda req: errors.append(req.url) if req.url.startswith(("http:", "https:")) else None)
            page.set_content(data.decode())
            page.set_default_timeout(15000)
            return page

        def download(name):
            with page.expect_download() as target:
                page.locator(name).click()
            return target.value.path().read_bytes()

        try:
            page = open_game(html)
            page.click("#plan")
            assert page.locator("#orders").inner_text().startswith("6 ")
            assert page.locator("#planner").evaluate("el=>el.scrollWidth<=el.clientWidth")
            assert page.evaluate("[clock,progress.done.length]")[1] == 0
            before = page.evaluate("clock")
            page.keyboard.press("r")
            page.click("#sortRoute")
            assert page.evaluate("route") == [1, 3, 0, 2, 4]
            assert page.evaluate("clock") == before
            assert "200 XP" in page.locator("#planRows span").first.inner_text()
            assert "Portal needs 4 pickups and 0 defeats" in page.locator("#objectives").inner_text()
            first = page.locator("#planRows select").first
            first.select_option("0")
            assert page.evaluate("route") == [0, 1, 3, 2, 4]
            first.select_option("1")
            doc = json.loads(download("#savePlan"))
            assert doc["order"] == ["02", "01", "04", "03", "05"] and not doc["cleared"]
            page.click("#follow")
            assert page.evaluate("active===0 && nextStage()===1 && !progress.done.length")
            assert page.locator("#stageList button").last.is_disabled()
            page.click("#plan")
            page.select_option("#analysisStage", "2")
            page.click("#reviewEdit")
            assert page.locator("#editStage").input_value() == "2"
            page.click("#mirror")
            page.click("#apply")
            page.click("#plan")
            assert "Edited" in page.locator("#layout").inner_text()
            saved = json.loads(download("#savePlan"))
            assert saved["grids"][2] == [row[::-1] for row in doc["grids"][2]]
            assert saved["stages"][2]["edited"]
            page.keyboard.press("Escape")
            restored = open_game(download("#share"))
            restored.click("#plan")
            restored.select_option("#analysisStage", "2")
            assert "Edited" in restored.locator("#layout").inner_text()
            assert not errors
        finally:
            browser.close()
