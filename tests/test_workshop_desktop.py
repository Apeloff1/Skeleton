"""Operate the real Tk creator and worker queue with local file pickers."""
from __future__ import annotations

import hashlib
import json
import tempfile
import time
from zipfile import ZipFile

import pytest

from skeleton.app import creator_desktop as ui


@pytest.fixture
def app():
    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("local display required")
    errors = []
    root.report_callback_exception = lambda _, error, traceback: errors.append(error)
    try:
        creator = ui.Creator(root)
        root.geometry("835x615")
        root.update()
        yield creator
        assert not errors
    finally:
        root.destroy()


def _wait(app):
    deadline = time.monotonic() + 120
    while app.busy:
        assert time.monotonic() < deadline, app.status.get()
        app.root.update()
        time.sleep(.01)
    app.root.update()


def _select(app, mode):
    button = next(tab for tab in app.tabs if str(tab.cget("value")) == mode)
    assert button.winfo_ismapped()
    button.invoke()
    _wait(app)
    assert app.mode.get() == app.rendered == mode
    assert app.widgets and all(widget.winfo_ismapped() for widget in app.widgets.values()), app.status.get()


def _unreviewed(app):
    assert app.review is None and not app.accepted.get()
    assert not app.activity.get()
    assert all(button.instate(["disabled"]) for button in (app.confirm, app.play, app.save))


def test_all_tabs_round_trip_design_buttons(app, monkeypatch, tmp_path):
    from tkinter import filedialog

    changes = {
        ui.JEEVES: ("contract", "speedrun"),
        ui.DRAGON: ("genre", "exploration"),
        ui.STORY: ("maze", "Include"),
        ui.LAB: ("genre", "puzzle"),
        ui.SPRITE: ("actor", "beetle"),
        ui.MESH: ("shape", "drum"),
        ui.FRONTIER: ("seed", "997"),
        ui.DELVE: ("seed", "422"),
        ui.QUEST: ("seed", "912"),
        ui.ARCADE: ("seed", "912"),
        ui.SKY: ("islands", "8"),
        ui.TIDES: ("seed", "912"),
    }
    assert {str(tab.cget("value")) for tab in app.tabs} == set(changes)
    assert all(button.instate(["disabled"]) for button in (app.open_design, app.save_design, app.build))
    app.permission.invoke()
    designs = {}
    for mode, (name, replacement) in changes.items():
        _select(app, mode)
        widget = app.widgets[name]
        original = widget.get()
        widget.set(replacement)
        assert widget.get() != original
        settings = {key: value.get() for key, value in app.values.items()}
        path = tmp_path / (mode + ".json")
        monkeypatch.setattr(filedialog, "asksaveasfilename", lambda **kw: str(path))
        app.save_design.invoke()
        _wait(app)
        assert path.is_file(), app.status.get()
        assert json.loads(path.read_bytes())["settings"] == {
            key: value for key, value in settings.items() if key != "level_map"
        }
        designs[mode] = path, settings
        widget.set(original)  # Force Open design to replace a different draft.

    for mode, (path, expected) in designs.items():
        monkeypatch.setattr(filedialog, "askopenfilename", lambda **kw: str(path))
        app.open_design.invoke()
        _wait(app)
        assert app.mode.get() == app.rendered == mode, app.status.get()
        assert {key: widget.get() for key, widget in app.widgets.items()} == expected
        _unreviewed(app)


@pytest.mark.parametrize("mode, field, value, activity", [
    (ui.MESH, "layout", "ring", "Inspect model"),
    (ui.SPRITE, "gear", "lantern", "Animate character"),
    (ui.FRONTIER, "seed", "539", "Play campaign"),
    (ui.DELVE, "seed", "375", "Enter dungeon"),
    (ui.QUEST, "seed", "375", "Play adventure"),
    (ui.ARCADE, "seed", "375", "Play stages"),
    (ui.SKY, "seed", "375", "Navigate the atlas"),
    (ui.TIDES, "seed", "375", "Sail the course"),
])
def test_review_edit_play_and_save_exact_workshop(app, mode, field, value, activity,
                                                  tmp_path, monkeypatch):
    from tkinter import filedialog

    opened = []
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr("webbrowser.open_new_tab", lambda url: opened.append(url) or True)
    target = tmp_path / "workshop.zip"
    monkeypatch.setattr(filedialog, "asksaveasfilename", lambda **kw: str(target))
    _select(app, mode)
    app.permission.invoke()
    _unreviewed(app)
    app.build.invoke()
    _wait(app)
    assert app.review and app.review.mode == mode, app.status.get()
    initial = app.review.digest
    assert app.activity.get() == activity and app.chooser.instate(["disabled"])
    app.save.invoke()
    app.play.invoke()
    assert not target.exists() and not opened and not app.busy
    app.confirm.invoke()
    assert all(button.instate(["!disabled"]) for button in (app.play, app.save))
    app.widgets[field].set(value)
    _unreviewed(app)

    app.build.invoke()
    _wait(app)
    assert app.review and app.review.digest != initial, app.status.get()
    digest = app.review.digest
    assert digest in app.text.get("1.0", "end")
    app.confirm.invoke()
    app.play.invoke()
    _wait(app)
    page, = tmp_path.glob("skeleton-play-*/index.html")
    assert opened == [page.as_uri()]
    app.save.invoke()
    _wait(app)
    assert target.is_file(), app.status.get()
    assert hashlib.sha256(target.read_bytes()).hexdigest() == digest
    with ZipFile(target) as bundle:
        assert bundle.read("project.godot")
        assert bundle.read("index.html") == page.read_bytes()
        assert json.loads(bundle.read("design.json"))["settings"][field] == value
    app.permission.invoke()
    _unreviewed(app)


def test_edit_while_working_discards_stale_mesh_preview(app):
    _select(app, ui.MESH)
    app.permission.invoke()
    app.build.invoke()
    assert app.busy and all(tab.instate(["disabled"]) for tab in app.tabs)
    app.widgets["size"].set("102")
    _wait(app)
    _unreviewed(app)
    assert app.widgets["size"].get() == "102" and app.build.instate(["!disabled"])
    assert "Settings changed" in app.status.get()


def test_editor_uses_sprite_draft_and_publishes_only_reviewed_html(app, monkeypatch, tmp_path):
    from tkinter import filedialog

    _select(app, ui.SPRITE)
    app.widgets["actor"].set("owl")
    app.widgets["gear"].set("wings")
    app.widgets["scale"].set("1")
    _select(app, ui.FRONTIER)
    assert app.remix_button.instate(["disabled"])
    app.permission.invoke()
    assert app.remix_button.instate(["!disabled"])
    app.remix_button.invoke()
    _wait(app)
    editor = app.review
    assert editor and editor.remix and "Owl" in editor.summary, app.status.get()
    assert "wings" in editor.summary.lower()
    assert app.activity.get() == "Campaign editor"
    assert app.save.instate(["disabled"])
    app.confirm.invoke()
    target = tmp_path / "campaign.html"
    monkeypatch.setattr(filedialog, "asksaveasfilename", lambda **kw: str(target))
    app.save.invoke()
    _wait(app)
    assert target.read_bytes() == editor.payload
    assert hashlib.sha256(target.read_bytes()).hexdigest() == editor.digest
    app.widgets["seed"].set("856")
    _unreviewed(app)
    assert app.save.cget("text") == "Save ZIP..."
    assert all(tab.winfo_rootx() + tab.winfo_width() <= app.root.winfo_rootx() + app.root.winfo_width()
               for tab in app.tabs)
