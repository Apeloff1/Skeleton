"""Exercise both Jeeves CLI entry points against offline declarations."""
import csv
import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from skeleton.jeeves import local_model_console_capability_cli as legacy
from skeleton.jeeves import local_model_console_capability_cli_v2 as cli
from skeleton.jeeves import local_model_console_capability_v2 as catalog


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.delenv(catalog.REGISTRY_ENV, raising=False)
    monkeypatch.setattr("subprocess.run", lambda *a, **kw: pytest.fail("external process"))
    monkeypatch.setattr("socket.create_connection", lambda *a, **kw: pytest.fail("network access"))


def invoke(capsys, *args, code=0):
    before = list(sys.path)
    assert legacy.main(list(args)) == code
    assert before == sys.path
    return json.loads(capsys.readouterr().out)


def test_entry_points_share_owner_and_cannot_claim_execution(capsys):
    assert legacy.main is cli.main
    data = invoke(capsys, "summary")
    assert data["total_declared_cores"] == 83
    assert data["installed_count"] == data["qualified_count"] == 0
    assert data["registry_checked"] is data["execution_checked"] is False
    assert len(invoke(capsys, "list")) == 83
    assert invoke(capsys, "validate")["scope"] == "static_catalog"
    assert invoke(capsys, "status", "--core", "mgba")["qualified"] is False
    assert invoke(capsys, "get", "mgba")["installed"] is False
    assert invoke(capsys, "get", "missing", code=1) == {"error": "not_found"}


def test_recommendations_preserve_hardware_scope(capsys):
    data = invoke(capsys, "plan", "--hardware", "NES", "--max-steps", "24", "--accuracy")
    assert data["max_steps"] == 24 and data["execution_authorized"] is False
    assert "mesen" in data["recommended_cores"]
    assert "bsnes" not in data["recommended_cores"]
    unavailable = invoke(capsys, "plan", "--hardware", "not-a-platform", code=1)
    assert not unavailable["recommended_cores"] and unavailable["status"] == "no_matching_hardware"
    assert invoke(capsys, "recommend", "--goal", "handheld", "--limit", "1") == ["mgba"]


def test_filters_exports_and_curriculum(capsys):
    result = invoke(capsys, "filter", "--category", "handheld", "--bios", "FALSE")
    assert result and all(r["category"] == "handheld" and not r["bios_required"] for r in result)
    assert invoke(capsys, "search", "snes")
    for name in ("choices", "matrix", "curriculum", "eras", "categories"):
        assert invoke(capsys, name)
    assert cli.main(["csv"]) == 0
    assert len(list(csv.DictReader(io.StringIO(capsys.readouterr().out)))) == 83
    assert cli.main(["markdown"]) == 0 and "| Core |" in capsys.readouterr().out
    assert cli.main(["card"]) == 0 and "83" in capsys.readouterr().out


@pytest.mark.parametrize("args", [
    ["filter", "--bios", "maybe"], ["plan", "--max-steps", "0"], ["plan", "--max-s", "1"],
    ["recommend", "--limit", "-1"], ["status"], ["search", ""], ["plan", "--run"],
])
def test_rejects_invalid_and_abbreviated_commands(args):
    with pytest.raises(SystemExit) as failure:
        cli.main(args)
    assert failure.value.code == 2


def test_v3_compatibility(capsys):
    db = Path(catalog.__file__).with_name("fleet_database_v3.json")
    assert invoke(capsys, "--db", str(db), "summary")["total_declared_cores"] == 215


@pytest.mark.parametrize("invalid", ["missing", "duplicate", "count", "bios", "forged", "formula"])
def test_invalid_databases_are_redacted_and_fail_closed(tmp_path, capsys, invalid):
    path = tmp_path / "private.json"
    data = json.loads(Path(catalog.__file__).with_name(catalog.FLEET_DB_NAME).read_text(encoding="utf-8"))
    if invalid == "duplicate":
        path.write_text('{"cores": {},' + json.dumps(data)[1:], encoding="utf-8")
    elif invalid != "missing":
        if invalid == "count":
            data["total_cores"] += 1
        elif invalid == "bios":
            data["cores"]["mgba"]["bios_required"] = "false"
        elif invalid == "forged":
            data["cores"]["mgba"]["qualified"] = True
        else:
            data["cores"]["mgba"]["notes"] = "=1+1"
        path.write_text(json.dumps(data), encoding="utf-8")
    assert cli.main(["--db", str(path), "summary"]) == 2
    output = capsys.readouterr()
    assert not output.out and "private.json" not in output.err


def test_only_verified_bindings_count_and_reload_revokes_old_status(tmp_path, monkeypatch):
    cap = catalog.make_capability_v2()
    digest = "f" * 64
    binding = catalog.ApprovedEmulatorCore(
        digest, "snes9x", str(tmp_path / "core.so"), "b" * 64, "x86_64", ("snes",),
        str(tmp_path), "{}", (), "a" * 64,
    )
    fake = SimpleNamespace(library_path="/fake", installed=True, qualified=True)
    registry = SimpleNamespace(
        registry_digest=digest, live_manifest_digest=digest,
        resolve_core=lambda name: binding if name == "snes9x" else fake,
    )
    monkeypatch.setattr(catalog, "GameEmulatorRegistry", lambda path: registry)
    cap.load_registry(tmp_path)
    assert cap.get("snes9x").installed
    assert cap.fleet_summary()["installed_count"] == 1
    assert cap.fleet_summary()["qualified_count"] == 0
    registry.live_manifest_digest = "e" * 64
    with pytest.raises(ValueError):
        cap.load_registry(tmp_path)
    assert not cap.get("snes9x").installed
    assert cap.fleet_summary()["registry_checked"] is False


def test_bad_registry_is_not_presented_as_success(tmp_path, capsys):
    assert cli.main(["--registry", str(tmp_path / "missing"), "summary"]) == 2
    output = capsys.readouterr()
    assert not output.out and str(tmp_path) not in output.err
