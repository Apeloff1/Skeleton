"""End-to-end CLI coverage with original local projects and no model."""
from __future__ import annotations

import hashlib
from io import BytesIO, TextIOWrapper
import json
import os
import sys
from types import SimpleNamespace
import zipfile

import pytest

from skeleton.app.build_inspection import _receipt
from skeleton.app.cli import run_app_cli
from skeleton.app.mechanic_build import publish_archive
from skeleton.app.source_contracts import inspect_contracts


def _sample(monkeypatch, data):
    monkeypatch.setattr(sys, "stdin", TextIOWrapper(BytesIO(data)))


def test_preview_to_project_uses_only_inputs_and_inspects_real_archive(tmp_path, capsys, monkeypatch):
    dest = tmp_path / "tides.zip"
    command = ["mechanic-game", "combat", "--json"]
    assert run_app_cli([*command, "--list"]) == 0
    family, = json.loads(capsys.readouterr().out)["families"]
    assert family["key"] == "combat" and family["count"] == 20
    assert run_app_cli([*command, "--variant", "2", "--set", "attack=40"]) == 0
    saved = json.loads(capsys.readouterr().out)
    assert saved["input"]["controls"] == {"attack": 40, "power": 90, "defense": 20}
    preview = saved["preview"]
    saved["preview"] = {"note": "stale or untrusted caption"}
    _sample(monkeypatch, json.dumps(saved).encode())
    assert run_app_cli(["mechanic-game", "--sample", "--out", str(dest), "--genre", "puzzle", "--json"]) == 0
    game = json.loads(capsys.readouterr().out)
    assert game["input"] == saved["input"] and game["preview"] == preview
    assert game["genre"] == "puzzle" and game["bytes"] == dest.stat().st_size
    assert game["archive_sha256"] == hashlib.sha256(dest.read_bytes()).hexdigest()
    result = _receipt(dest, contracts=True)
    assert result["contracts"] == {"checked": 45, "failed": [], "passed": True}
    with zipfile.ZipFile(dest) as archive:
        files = {name: archive.read(name).decode() for name in archive.namelist()}
    key = "data/field_challenge.json"
    record = json.loads(files[key])
    assert record["preview"] == preview
    record["correct"] = (record["correct"] + 1) % 3
    files[key] = json.dumps(record)
    assert "field_challenge" in inspect_contracts(files)["failed"]
    del files[key]
    assert "field_challenge" in inspect_contracts(files)["failed"]


def test_output_is_exclusive_and_never_leaves_a_partial_download(tmp_path, monkeypatch):
    dest = tmp_path / "my game.zip"
    dest.write_bytes(b"existing")
    with pytest.raises(FileExistsError):
        publish_archive(dest, b"new")
    def unavailable(*args):
        raise OSError("publication unavailable")
    monkeypatch.setattr(os, "rename" if os.name == "nt" else "link", unavailable)
    with pytest.raises(OSError):
        publish_archive(tmp_path / "other.zip", b"new")
    assert list(tmp_path.iterdir()) == [dest] and dest.read_bytes() == b"existing"


def test_windows_export_works_without_hard_links_and_preserves_existing_files(tmp_path, monkeypatch):
    from skeleton.app import mechanic_build

    def windows_rename(source, target):
        assert source.parent == target.parent
        if target.exists():
            raise FileExistsError(target)
        os.rename(source, target)

    # Exercise Windows semantics on POSIX without changing the host pathlib implementation.
    windows = SimpleNamespace(name="nt", fsync=os.fsync, rename=windows_rename)
    monkeypatch.setattr(mechanic_build, "os", windows)
    dest = tmp_path / "game.zip"
    publish_archive(dest, b"approved")
    with pytest.raises(FileExistsError):
        publish_archive(dest, b"changed")
    assert list(tmp_path.iterdir()) == [dest] and dest.read_bytes() == b"approved"


@pytest.mark.parametrize("fields", [
    ["--set", "attack=0", "--set", "attack=2"], ["--variant", "0"],
    ["--set", "attack=251"], ["--set", "private-canary=1"], ["--list"],
])
def test_invalid_selection_cannot_write(fields, tmp_path, capsys):
    assert run_app_cli(["mechanic-game", "combat", "--json", "--out", str(tmp_path / "no.zip"), *fields]) == 2
    out, err = capsys.readouterr()
    assert not out and json.loads(err)["error"] and "private-canary" not in err
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("raw", [
    b'{"family":"combat","variant":1,"variant":2,"controls":{"attack":5}}',
    b'{"family":"combat","variant":true,"controls":{"attack":1,"power":0,"defense":2}}',
    b'{"family":"combat","variant":2,"controls":{}}', b" " * 8193, b"\xff", b"[NaN]",
])
def test_bounded_operator_input(raw, monkeypatch, capsys):
    _sample(monkeypatch, raw)
    assert run_app_cli(["mechanic-game", "--sample", "--json"]) == 2
    assert json.loads(capsys.readouterr().err)["error"]


def test_original_tools_retain_operator_and_editor_boundaries(tmp_path, capsys):
    init = ["workspace", "init", "--root", str(tmp_path / "studio")]
    template = ["quest-director", "--mode", "template", "--output", str(tmp_path / "story.json")]
    assert run_app_cli(init) == run_app_cli(template) == 2
    with pytest.raises(SystemExit) as missing:
        run_app_cli(["dragon-almanac", "status", "--owner", "artist", "--database", str(tmp_path / "db")])
    assert missing.value.code == 2 and not list(tmp_path.iterdir())
    capsys.readouterr()
    assert run_app_cli([*init, "--trusted-local-operator"]) == 0
    assert json.loads(capsys.readouterr().out)["current"] == []
    assert run_app_cli(["workspace", "create", "--root", init[-1], "--project", "ridge",
                        "--genre", "platformer", "--trusted-local-operator"]) == 0
    assert json.loads(capsys.readouterr().out)["active"] == "ridge"
    assert run_app_cli([*template, "--trusted-local-operator"]) == 0
    assert json.loads(capsys.readouterr().out)["quest_count"] > 0
    assert run_app_cli(["jeeves-desktop", "private-canary"]) == 2
    assert "private-canary" not in capsys.readouterr().err
