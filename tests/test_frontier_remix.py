"""Offline remix editing, project replay and portable browser/Godot exports."""
from base64 import b64encode
from hashlib import sha256
from io import BytesIO
import json
import shutil
from zipfile import ZIP_STORED, ZipFile

import pytest

from skeleton.app import frontier_remix, frontier_workshop, sprite_workshop


def defaults(module):
    return {name: value for name, _, _, value in module.options()}


@pytest.fixture(scope="module")
def projects():
    campaign = frontier_workshop.build(defaults(frontier_workshop))[0]
    sprite = sprite_workshop.build(dict(defaults(sprite_workshop), actor="owl", gear="lantern"))[0]
    return campaign, sprite, frontier_remix.editor(campaign, sprite)


def test_replay_is_exact_and_deterministic(projects):
    campaign, sprite, html = projects
    assert frontier_remix.editor(campaign, sprite) == html
    assert html.count(b"<script>") == 1
    script = html.split(b"<script>", 1)[1].split(b"</script>", 1)[0]
    assert b"sha256-" + b64encode(sha256(script).digest()) in html
    assert b"unsafe-eval" not in html
    for pair in ((sprite, campaign), (campaign + b"changed", sprite), (campaign, sprite + b"changed")):
        with pytest.raises(ValueError):
            frontier_remix.editor(*pair)


@pytest.mark.skipif(not shutil.which("chromium"), reason="Chromium unavailable")
def test_editor_and_downloads(projects):
    api = pytest.importorskip("playwright.sync_api")
    campaign, sprite, html = projects
    with api.sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=shutil.which("chromium"))
        try:
            page = browser.new_page(offline=True, viewport={"width": 360, "height": 700})
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("console", lambda e: errors.append(e.text) if e.type == "error" else None)
            # A secure context for Web Crypto, with no server or network.
            page.route("http://localhost/editor", lambda r: r.fulfill(content_type="text/html", body=html))
            page.goto("http://localhost/editor")

            def download(button):
                with page.expect_download() as received:
                    page.locator(button).click()
                return received.value.path().read_bytes()

            def load(doc):
                page.locator("#rmInput").set_input_files(
                    dict(name="remix.json", mimeType="application/json", buffer=json.dumps(doc).encode())
                )

            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            doc = json.loads(download("#rmSave"))
            assert doc["template"] == sha256(campaign).hexdigest()
            assert doc["schema"] == "skeleton.room.remix.v1"
            assert len(doc["charts"]) == 6
            assert doc["hero"]["actor"] == "owl"
            title = '</script><b>@SCRIPT@ & $&</b> 🦉'
            doc["title"] = title
            doc["charts"][0]["objective"] = title
            load(doc)
            api.expect(page.locator("#rmTitle")).to_have_value(title)
            load(dict(doc, template="0"*64))
            api.expect(page.locator("#rmStatus")).to_contain_text("original Frontier")
            load(dict(doc, code="alert(1)"))
            api.expect(page.locator("#rmStatus")).to_contain_text("Choose a remix")
            load(dict(doc, hero=dict(doc["hero"], gear="scarf")))
            api.expect(page.locator("#rmStatus")).to_contain_text("Choose a remix")
            assert page.locator("#rmTitle").input_value() == title

            page.locator("#rmChapter").select_option("0")
            assert page.locator('#rmBoard [tabindex="0"]').count() == 1
            page.locator("#rmBoard button").first.press("ArrowRight")
            assert page.locator("#rmBoard button").nth(1).evaluate("b=>document.activeElement===b")
            tile = page.locator('#rmBoard [data-feature="Land"]').first
            location = tile.get_attribute("aria-label").split(" at ")[1]
            page.get_by_role("button", name="Storm", exact=True).click()
            tile.click()
            assert page.locator(f'[aria-label="Storm at {location}"]').count() == 1
            page.locator("#rmStory").fill("Keep this mission")
            page.locator("#rmUndo").click()
            assert page.locator("#rmStory").input_value() == "Keep this mission"
            page.locator("#rmStory").fill(title)
            assert page.locator(f'[aria-label="Land at {location}"]').count() == 1
            page.locator("#rmSkin").select_option(index=1)
            page.locator("#rmFuel").select_option("30")
            page.locator("#rmPlay").click()
            frame = page.frame_locator("#rmPreview iframe")
            api.expect(frame.locator("h1")).to_have_text(title)
            assert frame.locator("b").count() == 0
            page.locator("#rmColors").select_option("amber")
            assert not page.locator("iframe").count()
            design = json.loads(download("#rmSave"))
            assert design["hero"]["palette"] != doc["hero"]["palette"]
            standalone = download("#rmPage")
            with ZipFile(BytesIO(download("#rmZip"))) as z:
                assert z.testzip() is None and len(z.infolist()) == 10
                assert all(entry.compress_type == ZIP_STORED for entry in z.infolist())
                assert z.read("index.html") == standalone
                assert json.loads(z.read("remix.json")) == design
                assert z.read("main.gd") == frontier_remix._asset("remix.gd").encode()
                with ZipFile(BytesIO(sprite)) as original:
                    assert z.read("hero.png") == original.read("sprites/alternate.png")
                game = json.loads(z.read("campaign.json"))
                assert game["title"] == game["chapters"][0]["objective"] == title
                for chart in game["chapters"]:
                    assert chart["signal"] in chart["route"]
                    cost = sum(3 if i in chart["storms"] else 1 for i in chart["route"][1:])
                    assert chart["fuel"] == cost + 30

            # A disconnected chart may be saved, but not played or exported.
            chart = design["charts"][-1]
            size = len(chart["tiles"])
            chart.update(tiles=[0, 0, 0, 0, 0] + [2]*(size-6) + [0],
                         storms=[], coins=[2, 3, 4], start=0, signal=1, gate=size-1)
            load(design)
            api.expect(page.locator("#rmStatus")).to_contain_text("Remix opened")
            page.locator("#rmPlay").click()
            api.expect(page.locator("#rmStatus")).to_contain_text("chart 6")
            assert not page.locator("iframe").count()
            assert json.loads(download("#rmSave")) == design
            page.route("http://localhost/game", lambda r: r.fulfill(content_type="text/html", body=standalone))
            page.goto("http://localhost/game")
            api.expect(page.locator("h1")).to_have_text(title)
            page.wait_for_function("document.querySelector('#hero').getContext('2d')"
                                   ".getImageData(0,0,64,64).data.some(n=>n)")
            assert not errors
        finally:
            browser.close()
