"""Review, export and desktop integration. No external browser or network required."""
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
import tempfile
import time
from zipfile import ZipFile, ZIP_DEFLATED

import pytest

from skeleton.app import creator_desktop as ui


def fields(mode):
    catalog = ui._catalog() if mode == ui.STORY else ()
    values = {key: default for key, _, _, default in ui._fields(mode, catalog)}
    if catalog:
        values["project"] = catalog[0]["id"]
    return values


@pytest.mark.parametrize("mode", [ui.JEEVES, ui.DRAGON, ui.STORY])
def test_review_then_export_or_play(mode, tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    values = fields(mode)
    with pytest.raises(PermissionError):
        ui.preview(mode, values, authorized=False)
    plan = ui.preview(mode, values, authorized=True)
    assert plan.summary and len(plan.digest) == 64
    target = tmp_path / "game.zip"
    for authorized, accepted in [(True, False), (False, True)]:
        with pytest.raises(PermissionError):
            ui.deliver(plan, target, authorized=authorized, accepted=accepted)
    with pytest.raises(ValueError):
        ui.deliver(replace(plan, digest="a"*64), target, authorized=True, accepted=True)
    assert not target.exists()
    assert ui.deliver(plan, target, authorized=True, accepted=True) == target
    before = target.read_bytes()
    assert sha256(before).hexdigest() == plan.digest
    with pytest.raises(FileExistsError):
        ui.deliver(plan, target, authorized=True, accepted=True)
    assert target.read_bytes() == before

    play = ui.deliver(plan, None, authorized=True, accepted=True)
    assert play.parent.parent == tmp_path and play.name == "index.html"
    assert list(play.parent.iterdir()) == [play]
    html = play.read_bytes()
    with ZipFile(target) as archive:
        if mode == ui.DRAGON:
            assert "studio.html" in archive.namelist()
            assert b"studio.html" not in html
            assert b"data:audio/wav;base64," in html and b"data:image/svg+xml;base64," in html
        else:
            assert html == archive.read("story.html" if mode == ui.STORY else "index.html")
    assert ui.deliver(plan, None, authorized=True, accepted=True) != play


def test_dragon_exploration_digest_is_checked(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    options = dict(fields(ui.DRAGON), genre="exploration", rooms="4", theme="ice")
    plan = ui.preview(ui.DRAGON, options, authorized=True)
    assert "4 rooms" in plan.summary and len(plan.plan) == 64
    target = tmp_path / "game.zip"
    with pytest.raises(ValueError):
        ui.deliver(replace(plan, plan="1"*64), target, authorized=True, accepted=True)
    assert not target.exists()


@pytest.mark.parametrize("mode,key,value", [
    (ui.JEEVES, "seed", "2147483648"), (ui.JEEVES, "rooms", "0"),
    (ui.JEEVES, "signal", "nan"), (ui.JEEVES, "difficulty", "broken"),
    (ui.DRAGON, "title", "<script>"), (ui.DRAGON, "genre", "external"),
    (ui.DRAGON, "pickups", "-1"), (ui.DRAGON, "enemies", "13"),
    (ui.STORY, "project", "../other"),
])
def test_bad_options(mode, key, value):
    with pytest.raises(ValueError):
        ui.preview(mode, {**fields(mode), key: value}, authorized=True)


def test_no_arbitrary_extraction_and_bounded_member_size(tmp_path):
    stream = BytesIO()
    with ZipFile(stream, "w", ZIP_DEFLATED) as bundle:
        bundle.writestr("../extra", "do not extract")
        bundle.writestr("index.html", b"b" * (ui.MAX_MEMBER + 1))
    with pytest.raises(ValueError):
        ui._standalone(ui.JEEVES, stream.getvalue())
    assert not list(tmp_path.iterdir())


def test_desktop_controls_and_invalidation(tmp_path, monkeypatch):
    tk = pytest.importorskip("tkinter")
    import webbrowser
    from tkinter import filedialog
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no local display")
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    opened = []
    monkeypatch.setattr(webbrowser, "open_new_tab", lambda uri: opened.append(uri) or True)
    target = tmp_path / "test.zip"
    monkeypatch.setattr(filedialog, "asksaveasfilename", lambda **kw: str(target))

    def wait():
        deadline = time.monotonic() + 90
        while app.busy:
            assert time.monotonic() < deadline
            root.update()
            time.sleep(.02)
        root.update_idletasks()

    try:
        root.withdraw()
        app = ui.Creator(root)
        assert app.build.instate(["disabled"]) and app.play.instate(["disabled"])
        app.permission.invoke()
        app.build.invoke()
        wait()
        assert app.review and app.play.instate(["disabled"])
        app.confirm.invoke()
        app.play.invoke()
        wait()
        assert len(opened) == 1 and opened[0].startswith("file:") and opened[0].endswith("/index.html")
        app.save.invoke()
        wait()
        assert target.is_file() and len(opened) == 1
        app.values["rooms"].set("2")
        assert app.review is None and app.save.instate(["disabled"]) and not app.accepted.get()
        app.build.invoke()
        app.values["era"].set("ash")
        wait()
        assert app.review is None
        app.tabs[1].invoke()
        assert app.widgets["rooms"].instate(["disabled"])
        app.values["genre"].set("exploration")
        assert not app.widgets["rooms"].instate(["disabled"])
        app.tabs[2].invoke()
        wait()
        assert len(app.catalog) and "biome" in app.values
    finally:
        root.destroy()
    assert ui.smoke() == 0
