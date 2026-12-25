"""JSON/YAML materialise verification — files + CodeVerifier gate (+ repair)."""
from __future__ import annotations

import json

import pytest

# Import Forge first so forge↔intelligence circular imports resolve.
from skeleton.forge.universal import Forge
from skeleton.kernel.errors import MaterialisationError
from skeleton.organism.quality_state import load_quality


def _bp(tmp_path, name: str = "JsonYamlGate"):
    forge = Forge(root=tmp_path)
    bp = forge.new_blueprint(name)
    forge.instantiate(bp, "player", "player")
    return forge, bp


def test_materialise_json_emits_file_and_accepts(tmp_path):
    forge, bp = _bp(tmp_path, "JsonAccept")
    out = forge.materialise(bp, target="json", repair=False)
    assert out["file_count"] == 1
    assert "JsonAccept.json" in out["files"]
    raw = out["files"]["JsonAccept.json"]
    parsed = json.loads(raw)
    assert parsed["name"] == "JsonAccept"
    assert parsed["blueprint_id"] == bp.blueprint_id
    assert out["verification"]["accepted"] is True
    assert out["verification"]["score"] >= 0.7
    assert out["verification"]["reason"] == "accepted"
    assert out["verification"]["quality"]["metadata"]["target"] == "json"
    assert "verify_loop" not in out
    rows = load_quality(root=tmp_path)
    assert rows and rows[-1]["surface"] == "forge"
    assert rows[-1]["accepted"] is True


def test_materialise_json_accepts_short_data_identifier(tmp_path):
    forge, bp = _bp(tmp_path, "etl")
    out = forge.materialise(bp, target="json", repair=False)

    assert out["verification"]["accepted"] is True
    assert out["verification"]["score"] == 1.0
    assert json.loads(out["files"]["etl.json"])["name"] == "etl"
    assert out["verification"]["code_verdict"] is not None


def test_materialise_yaml_emits_file_and_accepts(tmp_path):
    forge, bp = _bp(tmp_path, "YamlAccept")
    out = forge.materialise(bp, target="yaml", repair=False)
    assert out["file_count"] == 1
    assert "YamlAccept.yaml" in out["files"]
    text = out["files"]["YamlAccept.yaml"]
    import yaml

    parsed = yaml.safe_load(text)
    assert parsed["name"] == "YamlAccept"
    assert out["verification"]["accepted"] is True
    assert out["verification"]["score"] >= 0.7
    assert out["verification"]["quality"]["metadata"]["target"] == "yaml"
    rows = load_quality(root=tmp_path)
    assert rows and rows[-1]["accepted"] is True


def test_materialise_json_rejects_broken_encode(tmp_path, monkeypatch):
    forge, bp = _bp(tmp_path, "JsonFail")

    def bad_encode(artefact, *, target, name):
        return {f"{name}.json": "{not-valid-json"}

    monkeypatch.setattr(
        "skeleton.forge.structured_verify.encode_structured_files",
        bad_encode,
    )
    # Also patch the import site used inside materialise's else branch.
    monkeypatch.setattr(
        "skeleton.forge.universal.encode_structured_files",
        bad_encode,
        raising=False,
    )
    with pytest.raises(MaterialisationError) as exc:
        forge.materialise(bp, target="json", repair=False)
    assert "json" in str(exc.value).lower() or "failed verification" in str(exc.value)
    assert "verification" in exc.value.context
    assert exc.value.context["verification"]["accepted"] is False
    assert exc.value.context["verification"]["reason"] == "parse_error"
    rows = load_quality(root=tmp_path)
    assert rows and rows[-1]["accepted"] is False


def test_materialise_json_repair_reencodes_until_green(tmp_path, monkeypatch):
    forge, bp = _bp(tmp_path, "JsonRepair")
    calls = {"n": 0}
    real_encode = None

    from skeleton.forge import structured_verify as sv

    real_encode = sv.encode_structured_files

    def flaky_encode(artefact, *, target, name):
        calls["n"] += 1
        if calls["n"] == 1:
            return {f"{name}.json": "{broken"}
        return real_encode(artefact, target=target, name=name)

    monkeypatch.setattr(sv, "encode_structured_files", flaky_encode)
    out = forge.materialise(bp, target="json", repair=True, max_rounds=3)
    assert out["verification"]["accepted"] is True
    assert "verify_loop" in out
    assert out["verify_loop"]["trace"]["rounds"] >= 1
    assert out["files"]["JsonRepair.json"]
    json.loads(out["files"]["JsonRepair.json"])
    assert calls["n"] >= 2
    assert out.get("repairs") or out.get("repair")


@pytest.mark.parametrize("target", ["json", "yaml"])
@pytest.mark.parametrize("archetype", ["auto", "extraction"])
def test_operator_seals_one_data_only_blueprint(target, archetype):
    from hashlib import sha256

    import yaml

    from skeleton.context.pipeline import GameForgeRun

    runner = GameForgeRun()
    result = runner.execute("A quiet platformer with a guide", target=target, archetype=archetype)
    assert result["succeeded"] is True, result["run"]
    assert [stage["status"] for stage in result["run"]["stages"]] == ["SUCCEEDED"] * 10
    assert result["source_manifest"] is None and result["project"] is None and result["playtest"] is None
    path = f"blueprint.{target}"
    assert list(result["files"]) == [path]
    text = result["files"][path]
    parsed = json.loads(text) if target == "json" else yaml.safe_load(text)
    assert parsed["blueprint_id"] == result["forge"]["blueprint_id"]
    assert result["forge"]["verification"]["accepted"] is True
    assert result["structured_export"] == {
        "target": target, "path": path,
        "bytes": len(text.encode()), "sha256": sha256(text.encode()).hexdigest(),
    }
    assert runner.cockpit.ledger.chain[-2].payload == result["structured_export"]
    assert runner.cockpit.ledger.verify() == []


@pytest.mark.parametrize("change", ["substitute", "extra", "verdict", "seal"])
def test_structured_emit_rejects_changed_output_and_withholds_failed_builds(monkeypatch, change):
    from skeleton.context import pipeline

    original = pipeline._stage_emit

    def corrupt(ctx):
        if change == "substitute":
            path, text = next(iter(ctx["files"].items()))
            ctx["files"][path] = json.dumps({**json.loads(text), "blueprint_id": "foreign"})
        if change == "extra":
            ctx["files"]["../surprise.json"] = "{}"
        if change == "verdict":
            ctx["verification"]["accepted"] = False
        return original(ctx)

    def fail_seal(ctx):
        raise RuntimeError("unsealed")

    monkeypatch.setattr(pipeline, "_stage_emit", corrupt)
    if change == "seal":
        monkeypatch.setattr(pipeline, "_stage_seal", fail_seal)
    result = pipeline.GameForgeRun().execute("A platformer", target="json")
    assert result["succeeded"] is False
    assert result["run"]["stages"][-1]["name"] == ("seal" if change == "seal" else "emit")
    assert not result["files"] and "structured_export" not in result
    assert result["source_manifest"] is None


def test_structured_build_cannot_publish_a_godot_directory(tmp_path):
    from skeleton.context.pipeline import GameForgeRun

    with pytest.raises(ValueError, match="Godot"):
        GameForgeRun().execute("Board game", target="json", project_root=str(tmp_path / "blocked"))
    assert not (tmp_path / "blocked").exists()
