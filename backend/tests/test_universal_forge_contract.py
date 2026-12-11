"""Real FastAPI request contracts for global and per-build style packs."""
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from routes import universal_forge as forge


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(forge.router)
    with TestClient(app) as client:
        yield client


def test_global_style_pack_does_not_require_build_and_preserves_all_options(client, monkeypatch):
    observed = []
    monkeypatch.setattr(forge.uf, "save_custom_pack", lambda *args: observed.append(args) or {"key": "custom_1", "custom": True})
    response = client.post("/api/galaxy-studio/forge/style-packs", json={
        "label": "Oak", "icon": "tree", "skin_style": "clay", "axes": {"season": "winter"},
        "treatment": "worn", "intricacy": "ornate",
    })
    assert response.status_code == 200
    assert response.json() == {"key": "custom_1", "custom": True}
    assert observed == [("Oak", "clay", {"season": "winter"}, "worn", "ornate", "tree")]


def test_global_style_pack_keeps_label_bound(client):
    assert client.post("/api/galaxy-studio/forge/style-packs", json={"label": "x" * 41}).status_code == 422


def test_per_build_style_pack_still_requires_build_and_uses_existing_owner(client, monkeypatch):
    observed = []
    monkeypatch.setattr(forge.uf, "save_build_style_pack", lambda *args: observed.append(args) or {"id": "sp_1", "build_id": args[0]})
    assert client.post("/api/galaxy-studio/forge/style-pack", json={"label": "Oak"}).status_code == 422
    response = client.post("/api/galaxy-studio/forge/style-pack", json={"build_id": "game-a", "label": "Oak", "axes": {"season": "winter"}, "skin_style": "clay"})
    assert response.status_code == 200
    assert observed == [("game-a", "Oak", {"season": "winter"}, "clay")]
