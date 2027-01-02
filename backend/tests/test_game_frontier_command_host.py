"""The authenticated command host exposes and enforces its actual owner contracts."""
from unittest.mock import AsyncMock

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from core import game_frontier_authoring as forge
from core import game_studio_tools as host
from routes import game_studio_tools as api
from routes.gameforge_auth import get_current_user
from skeleton.forge.game_frontier_studio_document import create_authoring_project
from skeleton.jeeves.game_studio_tools import OPERATIONS, WRITE_OPERATIONS


@pytest.fixture
def session(monkeypatch):
    user = {"tenant_id": "local", "email": "creator@example.test", "role": "viewer"}
    fixture = FastAPI()
    fixture.include_router(api.router)
    fixture.dependency_overrides[get_current_user] = lambda: user or None
    project = AsyncMock(return_value={"id": "islands"})
    monkeypatch.setattr(host.workspace, "_project", project)
    monkeypatch.setattr(host.workspace, "_input", AsyncMock(return_value={}))
    monkeypatch.setattr(host.workspace, "_authority", AsyncMock(return_value=True))
    source = AsyncMock(return_value=({"version": 7, "files": []}, create_authoring_project("islands")))
    monkeypatch.setattr(forge, "_source", source)
    with TestClient(fixture) as client:
        def send(operation, **payload):
            return client.post("/game-studio-tools/execute", json={
                "operation": operation, "project_id": "islands", "payload": payload,
            })
        yield user, client, send, project, source


def test_discovery_matches_owner_forms_and_current_permissions(session):
    user, client, send, project, _ = session
    path = "/game-studio-tools/catalog"
    reader = client.get(path).json()
    assert reader["write_operations"] == []
    assert send("catalog", limit=1).json()["result"]["write_operations"] == []
    for name in ("expedition.action", "game.quality.audit", "game.studio.expanded.review"):
        assert name not in reader["read_operations"]
    user["role"] = "editor"
    catalog = client.get(path).json()
    assert catalog["read_operations"] == reader["read_operations"]
    forms = host.studio_application_schemas()
    assert set(catalog["write_operations"]) == set(forms).intersection(WRITE_OPERATIONS)
    assert set(forms) == host.application_operations() == set(catalog["read_operations"] + catalog["write_operations"])
    assert OPERATIONS - forms.keys() == {
        op for op in OPERATIONS if op.startswith((
            "expedition.", "game.quality.", "game.studio.quality.", "game.studio.advanced.", "game.studio.expanded.",
        ))
    }
    assert "expected_revision" in forms["game.studio.author.export"]["required"]
    assert "expected_version" not in forms["game.studio.author.edit"]["properties"]
    assert "idempotency_key" not in forms["game.studio.author.preview"]["required"]
    assert "include_godot" not in forms["game.studio.author.game"]["properties"]
    assert "campaign_id" in forms["campaign.pulse"]["required"]
    for name in ("play.input", "play.inspect", "play.control"):
        assert "play_id" in forms[name]["required"]
    project.reset_mock()
    assert send("game.quality.audit").json()["detail"]["code"] == "studio_host_required"
    project.assert_not_awaited()
    user.clear()
    assert client.get(path).status_code == send("game.studio.author.edit").status_code == 401


def test_every_write_requires_editor_before_dispatch(session):
    user, _, send, project, source = session
    for operation in WRITE_OPERATIONS:
        assert send(operation).status_code == 403, operation
    user["disabled"] = True
    assert send("game.studio.author.export").status_code == 401
    project.assert_not_awaited()
    source.assert_not_awaited()


def test_real_compile_and_preview_on_owned_source(session):
    user, _, send, _, source = session
    document = send("game.studio.author.inspect").json()["result"]
    compiled = send("game.studio.author.compile").json()["result"]
    assert compiled["content_sha256"] == document["source_sha256"]
    assert compiled["compiled"] and compiled["map_layer_count"] == 1
    assert compiled["generation"] == 7 and compiled["native_executed"] is False
    fields = {"expected_revision": 7, "expected_sha256": compiled["content_sha256"], "steps": [
        {"action": "tile_set", "parameters": {"layer": "ground", "x": 0, "y": 0, "tile": 2}}
    ]}
    result = send("game.studio.author.preview", **fields).json()["result"]
    assert result["persisted"] is False and result["candidate_sha256"] != compiled["content_sha256"]
    source.assert_awaited_with({"tenant_id": "local", "owner_id": user["email"]}, "islands")
    assert send("game.studio.author.preview", **dict(fields, expected_revision=8)).status_code == 409
    user["role"] = "editor"
    source.reset_mock()
    assert send("game.studio.author.edit", **fields).status_code == 422
    assert send("game.studio.author.edit", **fields, idempotency_key=" key ").status_code == 422
    assert send("game.studio.author.preview", **fields, expected_version=7).status_code == 422
    assert send("game.studio.author.export", expected_revision=True, expected_sha256="a"*64,
                idempotency_key="export").status_code == 422
    assert send("game.studio.author.game", seed=False).status_code == 422
    assert send("game.studio.author.game", include_godot=True).status_code == 422
    assert send("game.studio.author.gameplay", position_xyz_m=[0]).status_code == 422
    assert send("game.studio.author.copy", layer="ground", x=0, y=0, width=True, height=1).status_code == 422
    source.assert_not_awaited()
