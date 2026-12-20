"""Inspector checks real exports without running any user scripts."""
import json
import runpy
import zipfile
from pathlib import Path

import pytest

from skeleton.app import build_inspection as inspector
from skeleton.app.capability_index import load_capability
from skeleton.app.cli import run_app_cli
from skeleton.app.source_contracts import _CHECKS
from skeleton.forge.source_manifest import source_manifest


def write(tmp_path, name, **additional):
    path = tmp_path / name
    files = {"project.godot": "config_version=5",
             "scripts/runtime/playable_game.gd": "Never execute this",
             "data/content_bundle.json": json.dumps({"schema_version": "skeleton.game_content_bundle.v1"}),
             **additional}
    with zipfile.ZipFile(path, "w") as z:
        for member, body in files.items():
            z.writestr(member, body)
    return path, files


def test_inspect_export_diff_and_source_digest(tmp_path):
    a, _ = write(tmp_path, "a.zip", **{"old.txt": "sample", "main.gd": "first"})
    b, files = write(tmp_path, "b.zip", **{"new.txt": "sample", "main.gd": "second"})
    report = inspector.inspect_build(b, against=a, expected=source_manifest(files)["sha256"])
    assert report["changes"] == {"added": ["new.txt"], "removed": ["old.txt"], "modified": ["main.gd"]}
    assert report["checked"] == 34
    assert all(row["checked"] == row["admitted"] == row["reversed"] == 1 for row in report["checks"])
    assert inspector.inspect_build(b)["checks"] == report["checks"]
    with pytest.raises(ValueError, match="expected"):
        inspector.inspect_build(b, expected="0" * 64)


@pytest.mark.parametrize("member", ["../a", "scripts/../escape", "PROJECT.GODOT", "/unsafe", "project.godot/b"])
def test_invalid_archive_never_extracted(tmp_path, member):
    path, _ = write(tmp_path, "bad.zip", **{member: "unsafe"})
    with pytest.raises(ValueError):
        inspector.inspect_build(path)


@pytest.mark.parametrize("selector", [0, -1, True, "1", 5121, None])
def test_only_valid_trusted_selectors(selector):
    with pytest.raises(ValueError):
        load_capability("skeleton.audio.eras.caps", selector)
    with pytest.raises(ValueError):
        load_capability("not.an.import.target", 1)


def test_legacy_confirmations_hold_without_specific_source_evidence():
    outcomes = [check().confirm() for check in _CHECKS]
    assert len({row["check"] for row in outcomes}) == len(outcomes) == 44
    assert all(row["passed"] is False and row["stored_prose"] == 0 for row in outcomes)


def test_failed_source_contracts_are_actionable_and_never_print_game_content(tmp_path, capsys):
    inputs = {f"data/{key}.json": "{}" for key in (
        "design_spec", "interactive_runtime", "forge_sounds", "build_plan", "rooms")}
    path, _ = write(tmp_path, "bad.zip", **inputs)
    assert run_app_cli(["inspect-build", str(path), "--contracts", "--json"]) == 1
    text = capsys.readouterr().out
    assert "Never execute this" not in text
    assert "goal" in json.loads(text)["contracts"]["failed"]


def test_frozen_policy_hook_includes_all_paired_scenarios():
    hook = Path(__file__).parents[1] / "packaging/windows/hooks/hook-skeleton.forge.expedition_profiles.py"
    modules = runpy.run_path(str(hook))["hiddenimports"]
    assert len(set(modules)) == 500
    assert len({name.split(".")[2] for name in modules}) == 10
