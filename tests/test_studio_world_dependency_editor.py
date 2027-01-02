"""Source-bound dependency editor publication, import and CLI replay."""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json
import os

import pytest

from skeleton.ai.agents.jeeves.studio_walk_tool import faction_reputation_tool_schema
from skeleton.ai.agents.jeeves.studio_world_tool_router import world_tool_catalog
from skeleton.ai.game_builder import studio_world_dependency as dag
from skeleton.ai.game_builder import studio_world_dependency_editor as editor
from skeleton.ai.game_builder.studio_ecosystem_canon_proof import audit_canon_source
from skeleton.ai.game_builder.studio_ecosystem_catalog import read_blueprint
from skeleton.ai.game_builder.studio_ecosystem_quest import StudioQuestError

pytestmark = pytest.mark.skipif(os.name != "posix", reason="descriptor-relative private file operations")


@pytest.fixture(scope="module")
def baseline():
    project = "studio_arena_fighting_glacial_fjord"
    source = audit_canon_source(read_blueprint(project), authorized=True)
    descriptor = faction_reputation_tool_schema()
    request = {
        "tool": descriptor["name"],
        "arguments": {"schema": descriptor["parameters"]["properties"]["schema"]["const"],
                      "project_id": project, "expected_source_digest": source["source_digest"],
                      "decisions": []},
    }
    graph = {"schema": dag.SCHEMA, "prompt": dag.PROMPT, "steps": [
        {"id": "first", "depends_on": [], "request": request},
    ]}
    return dag.compile_dependency_world_batch(
        graph, authorized=True, expected_catalog_digest=world_tool_catalog()["catalog_digest"])


@pytest.fixture
def exported(tmp_path, baseline):
    path = tmp_path / "editor.json"
    graph = deepcopy(baseline["graph"])
    graph["steps"][0]["id"] = "edited"
    path.write_text(json.dumps({
        "schema": editor.EXPORT_SCHEMA, "graph": graph,
        "catalog_digest": baseline["catalog_digest"],
        "baseline_graph_digest": baseline["graph_digest"],
        "baseline_proof_digest": baseline["proof_digest"],
    }), encoding="utf-8")
    path.chmod(0o600)
    return path


def load(path, baseline, authorized=True):
    return editor.load_dependency_editor_export(
        path, authorized=authorized, baseline_proof=baseline,
        expected_catalog_digest=baseline["catalog_digest"])


def test_cli_editor_round_trip(tmp_path, capsys, baseline, exported):
    from scripts.studio_world_dependency_cli import main

    common = ["--expected-catalog", baseline["catalog_digest"]]
    assert main(common + ["--graph", json.dumps(baseline["graph"]), "--editor-directory", str(tmp_path)]) == 0
    receipt = json.loads(capsys.readouterr().out)
    html = tmp_path / editor.FILENAME
    assert receipt["editor"]["html_sha256"] == sha256(html.read_bytes()).hexdigest()
    assert html.stat().st_mode & 0o077 == 0 and html.stat().st_nlink == 1
    with pytest.raises(FileExistsError):
        editor.publish_dependency_editor(baseline, tmp_path, authorized=True)
    assert set(tmp_path.iterdir()) == {exported, html}
    assert main(common + ["--import-graph", str(exported),
                          "--baseline-proof", json.dumps(receipt["dependency_proof"])]) == 0
    verified = json.loads(capsys.readouterr().out)
    assert verified["dependency_proof"]["execution_order"] == ["edited"]
    assert verified["execution"]["completed_count"] == 1
    assert not verified["file_write_performed"]


def test_import_permissions_and_paths(exported, baseline):
    with pytest.raises(PermissionError):
        load(exported, baseline, False)
    with pytest.raises(StudioQuestError, match="path required"):
        load(str(exported), baseline)
    link = exported.with_name("link")
    link.symlink_to(exported)
    with pytest.raises(OSError):
        load(link, baseline)
    link.unlink()
    os.link(exported, link)
    with pytest.raises(StudioQuestError, match="private"):
        load(exported, baseline)
    link.unlink()
    exported.chmod(0o644)
    with pytest.raises(StudioQuestError, match="private"):
        load(exported, baseline)


@pytest.mark.parametrize("case", ["short", "early_eof", "replace", "grow", "permission"])
def test_bounded_snapshot(exported, baseline, monkeypatch, case):
    real_read = os.read
    file_id = exported.stat().st_ino
    changed = False

    def read(handle, count):
        nonlocal changed
        if os.fstat(handle).st_ino != file_id:
            return real_read(handle, count)
        if case == "short":
            return real_read(handle, min(17, count))
        if case == "early_eof":
            return b""
        data = real_read(handle, count)
        if not changed:
            changed = True
            if case == "grow":
                with exported.open("ab") as stream:
                    stream.write(b" ")
            elif case == "permission":
                exported.chmod(0o644)
            elif case == "replace":
                twin = exported.with_name("replacement")
                twin.write_bytes(exported.read_bytes())
                twin.chmod(0o600)
                twin.replace(exported)
        return data

    monkeypatch.setattr(os, "read", read)
    if case == "short":
        assert load(exported, baseline)["steps"][0]["id"] == "edited"
    else:
        with pytest.raises(StudioQuestError, match="truncated|changed during read"):
            load(exported, baseline)


@pytest.mark.parametrize("fault", ["oversize", "duplicate", "stale"])
def test_invalid_editor_document(exported, baseline, fault):
    text = exported.read_text(encoding="utf-8")
    if fault == "oversize":
        text += " " * editor.MAX_EXPORT_BYTES
    elif fault == "duplicate":
        text = '{"graph": {},' + text[1:]
    else:
        text = text.replace(baseline["proof_digest"], "0" * 64)
    exported.write_text(text, encoding="utf-8")
    with pytest.raises(StudioQuestError):
        load(exported, baseline)


def test_installed_app_preview_execute_restore_and_authority(tmp_path, capsys):
    from skeleton.app.cli import run_app_cli

    app = ["world-tools", "--trusted-local-operator"]
    with pytest.raises(SystemExit):
        run_app_cli(["world-tools", "--catalog"])
    with pytest.raises(SystemExit):
        run_app_cli(["scene-schedule", "--project", "x", "--schedule", "{}", "--expected-source", "x"])
    with pytest.raises(SystemExit):
        run_app_cli(app + ["--catalog", "--publish", str(tmp_path)])
    assert not list(tmp_path.iterdir())
    assert run_app_cli(app + ["--catalog"]) == 0
    catalog = json.loads(capsys.readouterr().out)
    assert all(t["explicit_authoring_permission_required"] is False for t in catalog["tools"])
    assert run_app_cli(app + ["--example", "studio_arena_fighting_glacial_fjord"]) == 0
    example = json.loads(capsys.readouterr().out)
    assert example["catalog_digest"] == catalog["catalog_digest"]
    assert not example["file_write_performed"]
    graph = json.dumps(example["graph"])
    with pytest.raises(SystemExit):
        run_app_cli(app + ["--expected-catalog", "0"*64, "--graph", graph, "--publish", str(tmp_path)])
    assert not list(tmp_path.iterdir())
    args = app + ["--expected-catalog", example["catalog_digest"]]
    assert run_app_cli(args + ["--graph", graph, "--publish", str(tmp_path)]) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["dependency_proof"]["proof_digest"] == example["proof_digest"]
    assert run_app_cli(args + ["--restore", str(tmp_path)]) == 0
    restored = json.loads(capsys.readouterr().out)
    assert restored["execution"] == receipt["execution"]
    assert not restored["file_write_performed"]


def test_inner_and_outer_request_identities_cannot_be_interchanged(baseline):
    from skeleton.jeeves.studio_world_tool_router import route_world_tool
    from skeleton.ai.game_builder.studio_world_batch_provenance import (
        compile_world_batch_provenance, verify_world_batch_step,
    )
    from skeleton.ai.game_builder.studio_ecosystem_scene_schedule import _digest

    req = baseline["graph"]["steps"][0]["request"]
    binding = compile_world_batch_provenance([req], authorized=True)["step_bindings"][0]
    receipt = route_world_tool(req, authorized=True)
    assert receipt["request_digest"] != receipt["result"]["request_digest"]
    verify_world_batch_step(req, receipt, binding, authorized=True)
    modified = deepcopy(receipt)
    modified["result"]["request_digest"] = receipt["request_digest"]
    for obj, key in ((modified["result"], "result_digest"), (modified, "receipt_digest")):
        if obj is modified:
            obj["result_digest"] = _digest(modified["result"])
        obj[key] = _digest({k:v for k,v in obj.items() if k != key})
    with pytest.raises(StudioQuestError, match="tool source"):
        verify_world_batch_step(req, modified, binding, authorized=True)
    modified = deepcopy(receipt)
    modified["request_digest"] = receipt["result"]["request_digest"]
    modified["receipt_digest"] = _digest({k:v for k,v in modified.items() if k != "receipt_digest"})
    with pytest.raises(StudioQuestError, match="router custody"):
        verify_world_batch_step(req, modified, binding, authorized=True)
