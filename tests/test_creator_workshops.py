"""Cross-entry point coverage for the downloadable workshop designs."""
from hashlib import sha256
import json
from zipfile import ZipFile, ZIP_DEFLATED

import pytest

from skeleton.app import creator_design as design, creator_desktop as ui, creator_mechanics
from skeleton.app.cli import run_app_cli
from skeleton.app.creator_workshops import MODES
from skeleton.app.offline_cli import main as offline


def defaults(mode):
    catalog = creator_mechanics.catalog() if mode == ui.LAB else ui._catalog() if mode == ui.STORY else ()
    return {k: value for k, _, _, value in ui._fields(mode, catalog)}


@pytest.mark.parametrize("mode", tuple(ui._HELP))
def test_portable_settings_round_trip(mode, tmp_path):
    path = tmp_path / "design.json"
    fields = defaults(mode)
    design.save(path, mode, fields)
    original = path.read_bytes()
    assert "level_map" not in json.loads(original)["settings"]
    assert design.load(path) == (mode, {k: v for k, v in fields.items() if k != "level_map"})
    with pytest.raises(FileExistsError):
        design.save(path, mode, fields)
    assert path.read_bytes() == original


@pytest.mark.parametrize("kind,change", [("mesh", "shape=tile"), ("frontier", "seed=99999"), ("sprite", "actor=owl")])
def test_console_and_application_reproduce_same_review(kind, change, tmp_path, capsys):
    args = ["workshop", kind, "--json"]
    assert run_app_cli(args + ["--list"]) == 0
    controls = json.loads(capsys.readouterr().out)["controls"]
    assert {row["name"]: row["default"] for row in controls} == defaults(MODES[kind])
    assert offline(args) == 2 and "trusted-local-operator" in capsys.readouterr().err
    args.append("--trusted-local-operator")
    src = tmp_path / "settings.json"
    design.save(src, MODES[kind], defaults(MODES[kind]))
    selected = [*args, "--design", str(src), "--set", change]
    assert run_app_cli(selected) == 0
    preview = json.loads(capsys.readouterr().out)
    key, value = change.split("=")
    assert not preview["saved"] and preview["settings"][key] == value
    target = tmp_path / "result.zip"
    export = ["--accept-sha256", preview["archive_sha256"], "--out", str(target)]
    assert offline(args + export) == 2 and "differs" in capsys.readouterr().err
    assert not target.exists()
    assert offline(selected + export) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt == {**preview, "saved": True}
    assert sha256(target.read_bytes()).hexdigest() == receipt["archive_sha256"]
    with ZipFile(target) as archive:
        assert archive.testzip() is None and "project.godot" in archive.namelist()
        assert json.loads(archive.read("design.json")) == design.document(MODES[kind], preview["settings"])
    assert design.load(target) == (MODES[kind], preview["settings"])
    assert offline(args + ["--design", str(target)]) == 0
    assert json.loads(capsys.readouterr().out) == preview
    assert offline(selected + export) == 2 and "exists" in capsys.readouterr().err
    assert sha256(target.read_bytes()).hexdigest() == receipt["archive_sha256"]


@pytest.mark.parametrize("args", [
    ["--list", "--set", "size=80"], ["--set", "bounce"], ["--set", "bounce=-1"],
    ["--set", "shape=tile", "--set", "shape=cube"], ["--set", "path=../local"],
    ["--accept-sha256", "a" * 64], ["--set", "size=0080"],
])
def test_refuse_ambiguous_cli_input(args, capsys):
    assert offline(["workshop", "mesh", "--trusted-local-operator", *args]) == 2
    assert "Invalid workshop input" in capsys.readouterr().err


def test_reopen_lab_inputs_without_authority(tmp_path):
    fields = defaults(ui.LAB)
    request = creator_mechanics.selection(fields)[0]
    path = tmp_path / "inputs.json"
    path.write_text(json.dumps(request))
    assert design.load(path, lab_genre="puzzle") == (ui.LAB, dict(fields, genre="puzzle"))
    for extra in [dict(variant=True), dict(controls=[]), dict(family=[]),
                  dict(controls=dict.fromkeys(request["controls"], False)), dict(accepted=True)]:
        path.write_text(json.dumps({**request, **extra}))
        with pytest.raises(ValueError):
            design.load(path)


def test_design_schema_and_paths(tmp_path):
    path = tmp_path / "test.json"
    fields = defaults(ui.DRAGON)
    with pytest.raises(ValueError):
        design.save(path, ui.DRAGON, dict(fields, level_map="/private/map.json"))
    assert not path.exists()
    fields.pop("level_map")
    doc = design.document(ui.DRAGON, fields)
    for invalid in [dict(accepted=True), dict(schema="unknown"), dict(mode="missing"),
                    dict(settings={}), dict(settings=dict(fields, seed=1)),
                    dict(settings=dict(fields, level_map="/private/map.json")),
                    dict(settings=dict(fields, title="a/b")), dict(settings=dict(fields, approved="yes"))]:
        path.write_text(json.dumps({**doc, **invalid}))
        with pytest.raises(ValueError):
            design.load(path)
    for raw in [b" " * (design.LIMIT + 1), b'{"mode":"Sprites","mode":"Sprites"}', b'\xff', b'[]']:
        path.write_bytes(raw)
        with pytest.raises(ValueError):
            design.load(path)
    with pytest.raises(ValueError):
        design.load(tmp_path / "sub" / ".." / "test.json")
    path.write_text(json.dumps(doc))
    other = tmp_path / "alias.json"
    try:
        other.symlink_to(path)
    except OSError:
        pytest.skip("symlinks unavailable")
    with pytest.raises(ValueError):
        design.load(other)


def test_reopen_zip_refuses_other_modes_and_tampering(tmp_path, capsys):
    path = tmp_path / "original.zip"
    review = ui.preview(ui.MESH, defaults(ui.MESH), authorized=True)
    path.write_bytes(review.payload)
    assert offline(["workshop", "frontier", "--trusted-local-operator", "--design", str(path)]) == 2
    assert "Invalid workshop input" in capsys.readouterr().err
    with pytest.raises(ValueError):
        design.replay(review.payload, expected=ui.SPRITE)
    with ZipFile(path, "a", compression=ZIP_DEFLATED) as z:
        z.writestr("../unexpected.gd", "unexpected")
    with pytest.raises(ValueError):
        design.load(path)
    assert not (tmp_path / "unexpected.gd").exists()
    for raw in (b"corrupt", b"x" * (ui.MAX_ZIP + 1), review.payload + b"x"):
        with pytest.raises(ValueError):
            design.replay(raw)
