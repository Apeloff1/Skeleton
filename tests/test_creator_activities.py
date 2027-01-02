"""Desktop activities must use only a reviewed project and installed rules."""
from __future__ import annotations

import json
from io import BytesIO
from pathlib import Path
import runpy
import shutil
import tempfile
import time
from zipfile import ZipFile

import pytest

from skeleton.app import creator_desktop as ui
from skeleton.app import creator_mechanics as lab


def defaults(mode, rows=()):
    return {key: default for key, _, _, default in ui._fields(mode, rows)}


def test_every_family_has_typed_controls_and_frozen_modules():
    rows = lab.catalog()
    hook = Path(__file__).resolve().parents[1] / "packaging/windows/hooks/hook-skeleton.jeeves.ecosystem.mechanics.py"
    frozen = runpy.run_path(str(hook))["hiddenimports"]
    assert len(rows) == 144 and len(set(frozen)) == sum(r["count"] for r in rows) == 7248
    for rule in rows:
        fields = {name: item for name, _, _, item in lab.options(rule, "platformer")}
        fields.update(family=rule["key"], variant=str(rule["count"]))
        request, reading, initial = lab.selection(fields)
        assert request["variant"] == rule["count"] and initial == reading
        assert reading["family"] == rule["key"]


def test_lab_challenge_is_checked_against_godot_zip(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    fields = {**defaults(ui.LAB, lab.catalog()), "variant": "2", "control_attack": "42"}
    for change in ({"control_attack": "251"}, {"variant": "0"}, {"family": "../x"},
                   {"control_invalid": "2"}, {"genre": "unknown"}):
        with pytest.raises(ValueError):
            lab.selection({**fields, **change})
    with pytest.raises(PermissionError):
        ui.preview(ui.LAB, fields, authorized=False)
    plan = ui.preview(ui.LAB, fields, authorized=True)
    assert "At default settings" in plan.summary and plan.activities == ("Field challenge",)
    with pytest.raises(PermissionError):
        ui.deliver(plan, None, authorized=True, accepted=False)
    with ZipFile(BytesIO(plan.payload)) as archive:
        challenge = json.loads(archive.read("data/field_challenge.json"))
        assert "project.godot" in archive.namelist()
    assert challenge["input"]["controls"]["attack"] == 42
    with pytest.raises(ValueError):
        lab.challenge_page(json.dumps({**challenge, "correct": (challenge["correct"] + 1) % 3}).encode())
    page = ui.deliver(plan, None, authorized=True, accepted=True, activity="Field challenge")
    assert b"script-src 'sha256-" in page.read_bytes()


def test_field_challenge_browser_one_attempt_and_reset():
    sync = pytest.importorskip("playwright.sync_api")
    binary = shutil.which("chromium") or shutil.which("google-chrome")
    if not binary:
        pytest.skip("local Chromium required")
    from skeleton.forge.mechanic_game import field_challenge

    request, _, _ = lab.selection(defaults(ui.LAB, lab.catalog()))
    data = field_challenge(**request, genre="puzzle")
    with sync.sync_playwright() as api:
        browser = api.chromium.launch(executable_path=binary)
        try:
            page = browser.new_page(offline=True, viewport={"width": 375, "height": 740})
            page.set_content(lab.challenge_page(json.dumps(data).encode()).decode())
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.locator(".answer").nth((data["correct"] + 1) % 3).click()
            assert page.inner_text("#score") == "0 pts"
            page.keyboard.press(str(data["correct"] + 1))
            assert page.inner_text("#score") == "0 pts"
            page.locator("#retry").click()
            page.keyboard.press(str(data["correct"] + 1))
            assert page.inner_text("#score") == "250 pts"
            assert data["explanation"] in page.text_content("#result")
        finally:
            browser.close()


def test_story_activities_and_rejected_paths(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    fields = dict(project="studio_puzzle_expedition_copper_mesa", campaign="Include", maze="Skip")
    plan = ui.preview(ui.STORY, fields, authorized=True)
    assert set(plan.activities) == set(ui._STORY_PAGES) - {"Maze"}
    for name in ("Maze", "../../secret", "Level editor"):
        with pytest.raises(ValueError):
            ui.deliver(plan, None, activity=name, authorized=True, accepted=True)
    with ZipFile(BytesIO(plan.payload)) as archive:
        for name in plan.activities:
            content = ui.deliver(plan, None, activity=name, authorized=True, accepted=True).read_bytes()
            if name == "Rehearse scenes":
                assert b"Save timing JSON" in content and b'href="index.html"' not in content
            else:
                assert content == archive.read(ui._STORY_PAGES[name])


def test_dragon_editor_and_template_bound_file(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    fields = defaults(ui.DRAGON)
    plan = ui.preview(ui.DRAGON, fields, authorized=True)
    assert "Level editor" in plan.activities
    data = ui.deliver(plan, None, activity="Level editor", authorized=True, accepted=True)
    source = tmp_path / "Map.json"
    with ZipFile(BytesIO(ui._approved(plan, True, True))) as z:
        assert data.read_bytes() == z.read("studio.html")
        assert "godot/project.godot" in z.namelist()
        source.write_bytes(z.read("game-level.json"))
    revised = ui.preview(ui.DRAGON, dict(fields, level_map=str(source)), authorized=True)
    assert "Edited map verified" in revised.summary
    source.write_text("{}")
    with pytest.raises(ValueError):
        ui.deliver(revised, tmp_path / "Invalid.zip", authorized=True, accepted=True)
    assert not (tmp_path / "Invalid.zip").exists()


def test_native_tabs_preserve_drafts_but_clear_approval():
    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("local display required")

    def wait():
        deadline = time.monotonic() + 120
        while app.busy:
            assert time.monotonic() < deadline
            root.update()
            time.sleep(.02)
        root.update()

    try:
        app = ui.Creator(root)
        root.geometry("835x615")
        app.permission.invoke()
        app.values["contract"].set("speedrun")
        app.tabs[3].invoke()
        wait()
        assert app.mode.get() == ui.LAB and len(app.rules) == 144
        app.values["family"].set("diplomacy")
        app.widgets["family"].event_generate("<<ComboboxSelected>>")
        wait()
        assert set(app.values) == {"family", "variant", "genre", *(
            "control_" + c["key"] for c in next(r for r in app.rules if r["key"] == "diplomacy")["controls"])}
        app.values["genre"].set("puzzle")
        app.build.invoke()
        wait()
        assert app.review and app.activity.get() == "Field challenge"
        app.confirm.invoke()
        assert not app.play.instate(["disabled"])
        app.tabs[0].invoke()
        wait()
        assert app.values["contract"].get() == "speedrun"
        assert app.review is None and app.play.instate(["disabled"]) and not app.accepted.get()
        app.tabs[3].invoke()
        wait()
        assert app.values["family"].get() == "diplomacy" and app.values["genre"].get() == "puzzle"
    finally:
        root.destroy()
