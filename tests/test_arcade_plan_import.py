"""Reopen offline itineraries without granting campaign progress or changing stage maps."""
from io import BytesIO
import json
import shutil
from zipfile import ZipFile

import pytest

from skeleton.app import arcade_workshop


@pytest.fixture(scope="module")
def game():
    api = pytest.importorskip("playwright.sync_api")
    exe = shutil.which("chromium") or shutil.which("google-chrome")
    if not exe:
        pytest.skip("local Chromium required")
    fields = {key: default for key, _, _, default in arcade_workshop.options()}
    raw, _ = arcade_workshop.build(dict(fields, path="fork", chapters="5", style="platformer", enemies="0"))
    with ZipFile(BytesIO(raw)) as archive:
        html = archive.read("index.html").decode()
    with api.sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=exe)
        try:
            yield api, browser, html
        finally:
            browser.close()


@pytest.fixture
def session(game):
    api, browser, html = game
    context = browser.new_context(offline=True, accept_downloads=True, viewport={"width": 320, "height": 800})
    errors = []

    def open_page(content=html):
        page = context.new_page()
        page.set_default_timeout(15000)
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("request", lambda req: errors.append(req.url) if req.url.startswith(("http:", "https:")) else None)
        page.set_content(content)
        return page

    try:
        yield api.expect, open_page
        assert not errors
    finally:
        context.close()


def download(page, selector="#savePlan"):
    with page.expect_download() as event:
        page.click(selector)
    return event.value.path().read_bytes()


def plan_file(doc):
    raw = doc if isinstance(doc, bytes) else json.dumps(doc, sort_keys=True).encode()
    return dict(name="prism-plan.json", mimeType="application/json", buffer=raw)


def test_plan_preview_reorder_and_reopen_edited_campaign(session):
    expect, open_page = session
    page = open_page()
    page.click("#edit")
    page.click("#mirror")
    page.click("#apply")
    exported = download(page, "#share")
    page.click("#plan")
    page.click("#sortRoute")
    plan = json.loads(download(page))
    assert plan["order"] == ["02", "04", "01", "03", "05"]
    page.close()

    page = open_page()
    page.click("#plan")
    page.set_input_files("#planFile", plan_file(plan))
    expect(page.locator("#planStatus")).to_contain_text("maps differ")
    assert page.evaluate("!following.length && !progress.done.length && nextStage()===0")
    page.close()

    page = open_page(exported.decode())
    page.click("#plan")
    with page.expect_file_chooser() as dialog:
        page.click("#loadPlan")
    dialog.value.set_files(plan_file(plan))
    expect(page.locator("#planStatus")).to_contain_text("loaded for review")
    assert page.evaluate("!following.length && !progress.done.length && nextStage()===0")
    assert page.evaluate("route") == [1, 3, 0, 2, 4]
    assert page.locator("#planner").evaluate("node=>node.scrollWidth<=node.clientWidth")
    assert page.locator("#planRows span").first.inner_text().endswith("1 pt")
    assert json.loads(download(page)) == plan
    page.locator("#planRows select").nth(1).select_option("0")
    edited = json.loads(download(page))
    assert edited["order"] == ["02", "01", "04", "03", "05"]
    page.click("#follow")
    assert page.evaluate("following") == [1, 0, 3, 2, 4]
    assert page.evaluate("nextStage()===1 && active===0 && !progress.done.length")
    assert page.locator("#stageList button").last.is_disabled()


def test_bad_file_is_atomic_and_never_supplies_a_map_or_reward(session):
    expect, open_page = session
    page = open_page()
    page.click("#plan")
    page.click("#sortRoute")
    plan = json.loads(download(page))
    old = page.evaluate("[route,following,progress,grids]")
    for doc, message in (
        (b"{}", "Choose a JSON file"),
        (b"{", "Cannot read"),
        (b"", "64 KiB"),
        (b"x" * 65537, "64 KiB"),
        (dict(plan, campaign="other"), "different campaign"),
        (dict(plan, schema="skeleton.arcade.progress.v1"), "Choose a JSON file"),
        (dict(plan, order=["05", "01", "02", "03", "04"]), "Invalid plan"),
        (dict(plan, order=["01", "01", "02", "03", "04"]), "Invalid plan"),
        (dict(plan, order=plan["order"][:-1]), "Invalid plan"),
        (dict(plan, order=[2, *plan["order"][1:]]), "Invalid plan"),
        (dict(plan, grids=[["<script>"]]), "maps differ"),
        (dict(plan, stages=[dict(plan["stages"][0], tokens=700), *plan["stages"][1:]]), "Invalid plan"),
        (dict(plan, skills=dict(plan["skills"], health=5)), "Invalid plan"),
        (dict(plan, remainingOrders=1), "Invalid plan"),
        (dict(plan, __proto__={"granted": True}), "Invalid plan"),
    ):
        page.set_input_files("#planFile", plan_file(doc))
        expect(page.locator("#planStatus")).to_contain_text(message)
        assert page.evaluate("[route,following,progress,grids]") == old
        assert not page.evaluate("Object.hasOwn(Object.prototype,'granted')")
        assert json.loads(download(page)) == plan


def test_earlier_plan_tracks_real_clears_and_keeps_upgrades(session):
    expect, open_page = session
    page = open_page()
    page.click("#plan")
    page.click("#sortRoute")
    original = download(page)
    page.click("#planClose")
    # Run the first map with the existing game controls and fixed-step physics.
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
    assert page.locator("#points").inner_text() == "1 pt"
    page.locator("#skills button").first.click()
    checkpoint = download(page, "#save")
    page.click("#plan")
    page.set_input_files("#planFile", plan_file(original))
    expect(page.locator("#planStatus")).to_contain_text("Already cleared")
    expect(page.locator("#planStatus")).to_contain_text("upgrades were kept")
    assert page.evaluate("route") == [1, 3, 2, 4]
    assert page.evaluate("progress.skills.health===1 && progress.done.length===1 && state.won")
    later = download(page)
    page.close()

    page = open_page()
    page.click("#plan")
    page.set_input_files("#planFile", plan_file(later))
    expect(page.locator("#planStatus")).to_contain_text("matching progress file")
    assert page.evaluate("!progress.done.length && !progress.skills.health && nextStage()===0")
    page.click("#planClose")
    page.set_input_files("#saveFile", plan_file(checkpoint))
    expect(page.locator("#status")).to_contain_text("Progress restored")
    page.click("#plan")
    page.set_input_files("#planFile", plan_file(later))
    expect(page.locator("#planStatus")).to_contain_text("loaded for review")
    assert json.loads(download(page)) == json.loads(later)


def defer_read(page):
    page.evaluate("""()=>{
        const read = File.prototype.text;
        File.prototype.text = function(){
            return new Promise(resolve=>{window.resumePlan=async()=>resolve(await read.call(this))});
        };
    }""")


def test_late_file_read_does_not_overwrite_new_route(session):
    _, open_page = session
    page = open_page()
    page.click("#plan")
    plan = download(page)
    defer_read(page)
    page.set_input_files("#planFile", plan_file(plan))
    page.wait_for_function("typeof window.resumePlan==='function'")
    page.click("#sortRoute")
    page.evaluate("window.resumePlan()")
    assert json.loads(download(page))["order"] == ["02", "04", "01", "03", "05"]


def test_checkpoint_cannot_change_while_planner_is_open(session):
    expect, open_page = session
    page = open_page()
    checkpoint = download(page, "#save")
    defer_read(page)
    page.set_input_files("#saveFile", plan_file(checkpoint))
    page.wait_for_function("typeof window.resumePlan==='function'")
    page.click("#plan")
    page.click("#sortRoute")
    page.evaluate("window.resumePlan()")
    expect(page.locator("#planStatus")).to_contain_text("Progress load cancelled")
    assert page.evaluate("route") == [1, 3, 0, 2, 4]
