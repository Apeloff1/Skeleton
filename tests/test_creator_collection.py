"""Exercise the installed library through preview, approval and offline play."""
from dataclasses import replace
from hashlib import sha256
import json
import shutil

import pytest

from skeleton.app import creator_collection as library, creator_design, creator_desktop as ui
from skeleton.app.offline_cli import main as console


def design(folder, mode, **changes):
    fields = {k: default for k, _, _, default in ui._fields(mode, ())}
    path = folder / (mode + ".json")
    creator_design.save(path, mode, dict(fields, **changes))
    return path


def test_review_replay_and_publication(tmp_path, capsys):
    paths = (design(tmp_path, ui.JEEVES), design(tmp_path, ui.DELVE))
    target = tmp_path / "Library.html"
    with pytest.raises(PermissionError):
        library.preview(paths, authorized=False)
    for bad in ((), (paths[0], paths[0]), paths * 17):
        with pytest.raises(ValueError):
            library.preview(bad, authorized=True)
    plan = library.preview(paths, authorized=True)
    assert plan.html and len(plan.collection) == 2
    with pytest.raises(PermissionError):
        ui.deliver(plan, target, authorized=True, accepted=False)
    with pytest.raises(ValueError):
        ui.deliver(replace(plan, collection=plan.collection[::-1]), target, authorized=True, accepted=True)
    assert not target.exists()
    args = ["collection", *map(str, paths), "--json", "--trusted-local-operator"]
    assert console(args) == 0
    assert json.loads(capsys.readouterr().out)["plan_sha256"] == plan.digest
    assert console(args + ["--out", str(target)]) == 2
    assert not target.exists()
    accepted = [*args, "--out", str(target), "--accept-plan", plan.digest]
    assert console(accepted) == 0
    expected = target.read_bytes()
    assert json.loads(capsys.readouterr().out)["file_sha256"] == sha256(expected).hexdigest()
    assert console(accepted) == 2
    assert target.read_bytes() == expected
    paths[0].unlink()
    design(tmp_path, ui.JEEVES, seed="188")
    target.unlink()
    assert console(accepted) == 2
    assert not target.exists()
    # An existing desktop preview uses its reviewed input snapshot.
    ui.deliver(plan, target, authorized=True, accepted=True)
    assert target.read_bytes() == expected


def test_offline_browser_play_pin_export_and_reopen(tmp_path):
    engine = pytest.importorskip("playwright.sync_api")
    exe = shutil.which("chromium") or shutil.which("google-chrome")
    if not exe:
        pytest.skip("requires Chromium")
    paths = [design(tmp_path, ui.JEEVES), design(tmp_path, ui.DRAGON),
             design(tmp_path, ui.SKY), design(tmp_path, ui.TIDES)]
    plan = library.preview(tuple(paths), authorized=True)
    html = library.render(plan, authorized=True, accepted=True)
    assert b"@SHELL@" not in html and b"<script>" in html
    errors = []
    with engine.sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=exe)
        context = browser.new_context(offline=True, accept_downloads=True)
        page = context.new_page()
        page.set_default_timeout(12000)
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("request", lambda req: errors.append(req.url) if req.url.startswith(("http:", "https:")) else None)
        page.set_content(html.decode())
        page.locator("#stage iframe").wait_for()
        engine.expect(page.locator("#tabs button")).to_have_count(4)
        page.frame_locator("#stage iframe").locator("#hint").click()
        page.locator("#star").click()
        page.locator("#timing summary").click()
        page.locator("#targetTime").fill("9.25")
        page.locator("#timeRun").click()
        page.locator("#cancelTime").click()
        engine.expect(page.locator("#saveTimes")).to_be_disabled()
        for _ in range(5):
            page.locator("#timeRun").click()
            page.locator("#timeRun").click()
        page.locator("#undoTime").click()
        with page.expect_download() as times:
            page.locator("#saveTimes").click()
        source = tmp_path / "times.json"
        times.value.save_as(source)
        from skeleton.app.playtest_report import read_times
        result = read_times(source, authorized=True)
        assert result["runs"] == 4 and result["target_seconds"] == 9.25
        assert result["project_sha256"] == plan.collection[0][0].digest
        assert result["forecast_seconds"] is not None
        page.locator("#timeRun").click()
        page.locator("#restart").click()
        engine.expect(page.locator("#timeRun")).to_have_text("Start timer")
        engine.expect(page.locator("#timeStats")).to_contain_text("4 / 256")
        for tab in ["Sky Atlas", "Dragon", "Sky Atlas", "Tides"]:
            page.locator(f'[data-group="{tab}"]').click()
            engine.expect(page.locator("#zip")).to_be_enabled()
            engine.expect(page.locator("#saveTimes")).to_be_disabled()
            if tab == "Sky Atlas":
                frame = page.frame_locator("#stage iframe")
                engine.expect(frame.locator("#title")).to_have_text("Make a promise")
                frame.locator("#actions button").first.click()
                engine.expect(frame.locator("#title")).not_to_have_text("Make a promise")
                engine.expect(page.locator("#status")).to_contain_text("North")
            if tab == "Dragon":
                page.get_by_role("button", name="Level editor").click()
                engine.expect(page.locator("#save")).to_be_enabled()
        with page.expect_download() as zipped:
            page.locator("#zip").click()
        assert sha256(zipped.value.path().read_bytes()).hexdigest() == plan.collection[-1][0].digest
        page.locator("#organize").click()
        name = "A </script><script>window.unsafe=true</script>"
        page.locator("#packTitle").fill(name)
        with page.expect_download() as selection:
            page.locator("#buildPack").click()
        smaller = selection.value.path().read_text(encoding="utf-8")
        assert len(smaller) < len(html)
        new = context.new_page()
        new.on("pageerror", lambda e: errors.append(str(e)))
        new.set_content(smaller)
        engine.expect(new.locator("#tabs button")).to_have_count(1)
        new.frame_locator("#stage iframe").locator("#saveRun").wait_for(timeout=6000)
        assert new.evaluate("roomName") == name and not new.evaluate("window.unsafe")
        assert not errors
        browser.close()
