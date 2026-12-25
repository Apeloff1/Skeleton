"""Real Forge quality records on read-only application source and role-owned data."""
from __future__ import annotations

import os
from pathlib import Path

import pytest
import yaml

from skeleton.organism import paths
from skeleton.organism.quality_state import append_quality, load_quality

ROOT = Path(__file__).resolve().parents[2]
SETTING = "SKL_ORGANISM_STATE_ROOT"


@pytest.mark.parametrize("filename,engine_volume", [
    ("docker-compose.yml", "skeleton_data"),
    ("docker-compose.guarded.yml", "engine_data"),
])
def test_read_only_roles_keep_their_separate_state_volumes(filename, engine_volume):
    services = yaml.safe_load((ROOT / filename).read_text(encoding="utf-8"))["services"]
    for name, volume in (("skeleton", engine_volume), ("backend", "backend_data")):
        service = services[name]
        environment = service["environment"]
        if isinstance(environment, list):
            environment = dict(entry.split("=", 1) for entry in environment)
        assert service["read_only"] is True
        assert service["cap_drop"] == ["ALL"]
        assert environment[SETTING] == "/app/data"
        assert f"{volume}:/app/data" in service["volumes"]
    if filename == "docker-compose.guarded.yml":
        assert services["skeleton"]["user"] == "21028:21028"
        assert services["backend"]["user"] == "21029:21029"


def test_unconfigured_and_explicit_state_roots_keep_their_paths(tmp_path, monkeypatch):
    monkeypatch.delenv(SETTING, raising=False)
    assert paths.quality_path() == Path(".skeleton/organism/quality.jsonl")
    monkeypatch.setenv(SETTING, str(tmp_path / "missing"))
    assert paths.galaxy_path(tmp_path) == tmp_path / "organism" / "galaxy.json"
    with pytest.raises(ValueError):
        paths.galaxy_path()


@pytest.mark.parametrize("invalid", ["", "relative", "data/../other"])
def test_configured_invalid_volume_never_falls_back(invalid, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(SETTING, invalid)
    with pytest.raises(ValueError):
        append_quality({"surface": "forge"})
    assert not list(tmp_path.iterdir())


@pytest.mark.skipif(os.name != "posix", reason="requires POSIX ownership and links")
@pytest.mark.parametrize("kind", ["root", "directory", "file", "hardlink", "public"])
def test_reject_linked_or_foreign_writable_state(kind, tmp_path, monkeypatch):
    data = tmp_path / "data"
    other = tmp_path / "outside"
    other.mkdir()
    target = other / "record"
    target.write_bytes(b"preserve")
    monkeypatch.setenv(SETTING, str(data))
    if kind == "root":
        data.symlink_to(other, target_is_directory=True)
    else:
        data.mkdir(mode=0o700)
        destination = data / "organism"
        if kind == "directory":
            destination.symlink_to(other, target_is_directory=True)
        elif kind == "public":
            data.chmod(0o777)
        else:
            destination.mkdir(mode=0o700)
            ledger = destination / "quality.jsonl"
            if kind == "file":
                ledger.symlink_to(target)
            else:
                ledger.hardlink_to(target)
    with pytest.raises(ValueError):
        append_quality({"surface": "forge"})
    assert target.read_bytes() == b"preserve"
    assert list(other.iterdir()) == [target]


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="requires a non-root POSIX user")
def test_gameforge_writes_only_into_the_role_volume_with_read_only_source(tmp_path, monkeypatch):
    from skeleton.context.pipeline import GameForgeRun

    source, data = tmp_path / "source", tmp_path / "data"
    source.mkdir(mode=0o555)
    data.mkdir(mode=0o700)
    monkeypatch.chdir(source)
    monkeypatch.setenv(SETTING, str(data))
    try:
        assert not os.access(source, os.W_OK)
        result = GameForgeRun().execute(
            "A tense original extraction game with scarce fuel and safe exits",
            era="extraction_now", target="godot", playable_archetype="extraction",
            playable_content=True, playable_main_scene=True,
        )
        assert result["succeeded"] is True and "project.godot" in result["files"]
        assert load_quality(surface="forge")
        assert list(source.iterdir()) == []
        assert list(data.iterdir()) == [data / "organism"]
        for path in (paths.quality_path(), paths.galaxy_path()):
            assert path.parent == data / "organism"
            assert path.stat().st_uid == os.geteuid() and path.stat().st_size > 0
    finally:
        source.chmod(0o755)
