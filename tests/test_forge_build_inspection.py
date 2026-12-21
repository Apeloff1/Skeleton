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


def test_layer_diagnostics_are_opt_in_and_bound_to_the_export(tmp_path, capsys):
    path, _ = write(tmp_path, "demo.zip", **{"a.txt": "first"})
    changed, _ = write(tmp_path, "other.zip", **{"a.txt": "second"})
    assert "layers" not in inspector.inspect_build(path)
    assert run_app_cli(["inspect-build", str(path), "--check-layers", "--json"]) == 0
    layers = json.loads(capsys.readouterr().out)["layers"]
    assert layers["passed"] and layers["checked"] == 300 and not layers["failed"]
    assert layers["release_certified"] is False
    assert inspector.inspect_build(path, layers=True)["layers"] == layers
    assert inspector.inspect_build(changed, layers=True)["layers"]["receipt_sha256"] != layers["receipt_sha256"]


def test_check_layers_with_broken_rejection_holds_without_leaking_card(tmp_path, capsys, monkeypatch):
    from skeleton.cs300.layers import l005

    original = l005.build
    monkeypatch.setattr(l005, "build", lambda card: original({**card, "authority_expansion": False}))
    path, _ = write(tmp_path, "demo.zip")
    assert run_app_cli(["inspect-build", str(path), "--check-layers", "--json"]) == 1
    text = capsys.readouterr().out
    assert "Never execute this" not in text
    result = json.loads(text)
    assert result["checked"] == 0 and not result["layers"]["passed"]
    assert result["layers"]["receipt_sha256"] is None
    assert result["layers"]["failed"] == ["CS300-005"]


def test_layer_diagnostics_hold_on_stratum_registry_drift(monkeypatch):
    from skeleton.app.layer_diagnostics import check_layers
    from skeleton.cs300.strata import s30

    monkeypatch.setitem(s30.LAYERS, "CS300-300", "wrong")
    result = check_layers("a" * 64, 256, 256)
    assert result["failed"] == ["CS300-300"] and not result["passed"]


def test_convoy_can_use_the_direct_route_and_rejects_a_forged_stop():
    from skeleton.app.source_contracts import Convoy, _replay_expedition
    from skeleton.forge.game_design_spec import compile_brief

    spec = compile_brief("A puzzle game. Fantasy: Moonwake Observatory. Relight a chart of drowned stars. "
                         "Core loop: read the glyphs, step on each matching pad in order, then walk through the lit gate.")
    offer = _replay_expedition(spec)
    assert offer["convoy"]["via"] == ["start", "goal"]
    exported = json.loads(json.dumps(offer))
    evidence = {"planned_offer": offer, "content": {"expedition": exported}}
    assert Convoy().confirm(evidence)["passed"]
    exported["convoy"]["via"].insert(1, "safehouse")
    assert not Convoy().confirm(evidence)["passed"]
    assert _replay_expedition(dict(spec, brief=["bad"])) == {}
