"""Round trips across creator inputs, browser selections, ZIPs and the desktop."""
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
import json
import shutil
import time
from zipfile import ZipFile

import pytest

from skeleton.app import creator_bundle as bundle, creator_collection as rooms
from skeleton.app import creator_design, creator_desktop as ui, jeeves_expedition_run as run
from skeleton.app.offline_cli import main


def project(folder, mode):
    fields = {k: value for k, _, _, value in ui._fields(mode, ())}
    path = folder / (mode + ".json")
    if mode == ui.JEEVES:
        game = run.from_fields(fields)
        moves = "".join(game["rooms"][0]["route"])[:3]
        path.write_text(json.dumps(run.checkpoint(game, moves)))
    else:
        creator_design.save(path, mode, fields)
    return path


@pytest.fixture
def reviewed(tmp_path):
    paths = tuple(project(tmp_path, mode) for mode in (ui.JEEVES, ui.SPRITE))
    return rooms.preview(paths, authorized=True, title="My reef: <script> · 1")


def test_bundle_is_rebuildable_and_does_not_carry_approvals(reviewed, tmp_path):
    outputs = {}
    for suffix in rooms.FORMATS.values():
        path = tmp_path / ("reef" + suffix)
        for authorized, accepted in ((False, True), (True, False)):
            with pytest.raises(PermissionError):
                ui.deliver(reviewed, path, authorized=authorized, accepted=accepted)
            assert not path.exists()
        ui.deliver(reviewed, path, authorized=True, accepted=True)
        outputs[suffix] = path.read_bytes()
        with pytest.raises(FileExistsError):
            ui.deliver(reviewed, path, authorized=True, accepted=True)
        if suffix != ".html":
            again = rooms.preview((path,), authorized=True)
            assert again.digest == reviewed.digest and again.collection_title == reviewed.collection_title
            assert rooms.render(again, authorized=True, accepted=True, suffix=suffix) == outputs[suffix]
    assert b"My reef: <script>" not in outputs[".html"]
    assert str(tmp_path).encode() not in outputs[".json"]
    doc = json.loads(outputs[".json"])
    assert set(doc) == {"schema", "title", "projects"}
    assert doc["projects"][0] == json.loads((tmp_path / (ui.JEEVES + ".json")).read_bytes())
    with ZipFile(BytesIO(outputs[".zip"])) as z:
        assert z.testzip() is None and z.read("index.html") == outputs[".html"]
        assert z.read("collection.json") == outputs[".json"]
        manifest = json.loads(z.read("manifest.json"))
        assert manifest["unsigned"] and manifest["address"].startswith("ca://game-room/sha256/")
        for entry in manifest["files"]:
            raw = z.read(entry["path"])
            assert len(raw) == entry["bytes"] and sha256(raw).hexdigest() == entry["sha256"]
        for i, (item, _) in enumerate(reviewed.collection, 1):
            assert sha256(z.read(f"projects/{i:02}.zip")).hexdigest() == item.digest
            assert json.loads(z.read(f"inputs/{i:02}.json")) == doc["projects"][i-1]
    for changed in (replace(reviewed, collection_title="another"),
                    replace(reviewed, collection=reviewed.collection[::-1])):
        with pytest.raises(ValueError):
            rooms.render(changed, authorized=True, accepted=True, suffix=".zip")


def test_invalid_lists_never_produce_a_review(tmp_path):
    design = json.loads(project(tmp_path, ui.SPRITE).read_text())
    doc = dict(schema=rooms.SCHEMA, title="One", projects=[design])
    file = tmp_path / "list.json"
    for invalid in [dict(doc, approved=True), dict(doc, title=""), dict(doc, title="A\nB"),
                    dict(doc, title="Z"*55), dict(doc, projects=[]), dict(doc, projects=[doc]),
                    dict(doc, projects=[design]*33), dict(doc, projects=[design]*2),
                    dict(doc, projects=[dict(design, settings={"level_map": "/private"})])]:
        file.write_text(json.dumps(invalid))
        with pytest.raises(ValueError):
            rooms.preview((file,), authorized=True)
    file.write_text('{"schema":"skeleton.creator.collection.v1","title":"A","title":"B","projects":[]}')
    with pytest.raises(ValueError):
        rooms.preview((file,), authorized=True)


def test_bundle_rejects_corruption_and_inconsistent_inputs(tmp_path):
    first, second = b'{"one":1}', b'{"two":2}'
    raw = bundle.build(b"html", first, [(second, b"game")])
    for data in (raw+b"x", raw[:-1], raw.replace(b"game", b"evil", 1), raw.replace(b"inputs/01", b"../../bad")):
        with pytest.raises(ValueError):
            bundle.read_list(data)
    design = json.loads(project(tmp_path, ui.SPRITE).read_text())
    doc = dict(schema=rooms.SCHEMA, title="One", projects=[design])
    path = tmp_path / "invalid.zip"
    path.write_bytes(bundle.build(b"html", json.dumps(doc).encode(), [(second, b"game")]))
    with pytest.raises(ValueError, match="differs"):
        rooms.preview((path,), authorized=True)


def test_cli_title_requires_fresh_review_and_trip_through_list(tmp_path, capsys):
    source = project(tmp_path, ui.SPRITE)
    args = ["collection", str(source), "--json", "--trusted-local-operator", "--title", "Night"]
    assert main(args) == 0
    digest = json.loads(capsys.readouterr().out)["plan_sha256"]
    target = tmp_path / "list.json"
    export = ["--accept-plan", digest, "--out", str(target)]
    assert main(args[:-1]+["Dawn"]+export) == 2 and not target.exists()
    assert main(args+export) == 0 and json.loads(target.read_bytes())["title"] == "Night"
    assert rooms.preview((target,), authorized=True).digest == digest


def test_browser_pins_export_order_and_checkpoint(reviewed, tmp_path):
    engine = pytest.importorskip("playwright.sync_api")
    browser_path = shutil.which("chromium") or shutil.which("google-chrome")
    if not browser_path:
        pytest.skip("requires Chromium")
    html = rooms.render(reviewed, authorized=True, accepted=True)
    with engine.sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=browser_path)
        page = browser.new_page(offline=True, accept_downloads=True)
        page.set_content(html.decode())
        engine.expect(page.locator("#zip")).to_be_enabled()
        page.locator("#star").click()
        page.locator('[data-group="Sprites"]').click()
        engine.expect(page.locator("#zip")).to_be_enabled()
        page.locator("#star").click()
        page.locator("#organize").click()
        page.locator('#packRows [title="Move down"]').first.click()
        page.locator("#packTitle").fill("Two friends")
        with page.expect_download() as export:
            page.locator("#projectList").click()
        out = tmp_path / "pins.json"
        export.value.save_as(out)
        browser.close()
    new = rooms.preview((out,), authorized=True)
    assert new.collection_title == "Two friends"
    assert [v.digest for v, _ in new.collection] == [v.digest for v, _ in reviewed.collection[::-1]]


def test_desktop_exports_selected_format_and_reopens_bundle(tmp_path, monkeypatch):
    tk = pytest.importorskip("tkinter")
    from tkinter import filedialog
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("display needed")
    def wait():
        deadline = time.monotonic()+90
        while app.busy:
            assert time.monotonic() < deadline
            root.update()
            time.sleep(.01)
        root.update()
    try:
        app = ui.Creator(root)
        root.update()
        app.permission.invoke()
        inputs = [str(project(tmp_path, ui.SPRITE))]
        monkeypatch.setattr(filedialog, "askopenfilenames", lambda **kw: inputs)
        app.collection_button.invoke()
        wait()
        assert app.review and app.review.collection
        digest = app.review.digest
        app.confirm.invoke()
        for label, suffix in rooms.FORMATS.items():
            selected = []
            target = tmp_path / ("test"+suffix)
            monkeypatch.setattr(filedialog, "asksaveasfilename",
                                lambda **kw: selected.append(kw["initialfile"]) or str(target))
            app.chooser.set(label)
            app.save.invoke()
            wait()
            assert selected[0].endswith(suffix) and target.exists(), app.status.get()
        inputs[:] = [str(tmp_path/"test.zip")]
        app.collection_button.invoke()
        wait()
        assert app.review.digest == digest and not app.accepted.get()
    finally:
        root.destroy()
