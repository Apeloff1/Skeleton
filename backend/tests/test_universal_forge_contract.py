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


class _Gamefiles:
    def __init__(self, rows=(), *, error=None):
        self.rows = rows
        self.error = error

    def find(self, query, projection):
        assert query == {"build_id": "game-a"}
        assert projection == {"_id": 0}
        if self.error:
            raise self.error
        return iter(self.rows)


def _extraction_storage(monkeypatch, collection):
    from core import databases
    monkeypatch.setattr(databases, "get_sync_db", lambda: {"galaxy_construct_gamefiles": collection})


def test_extract_legitimate_empty_read_is_successful_zero(client, monkeypatch):
    _extraction_storage(monkeypatch, _Gamefiles())
    response = client.get("/api/galaxy-studio/forge/extract/game-a")
    assert response.status_code == 200
    assert response.json() == {"build_id": "game-a", "extracted": 0, "assets": []}


def test_extract_storage_read_failure_is_not_successful_zero(client, monkeypatch):
    _extraction_storage(monkeypatch, _Gamefiles(error=RuntimeError("private-storage-address-and-password")))
    response = client.get("/api/galaxy-studio/forge/extract/game-a")
    assert response.status_code == 503
    assert response.json() == {"detail": "Asset extraction could not be confirmed. Refresh the library before retrying."}
    assert "private-storage" not in response.text
    assert "extracted" not in response.json()


def test_extract_partial_library_write_failure_has_no_success_ack(client, monkeypatch):
    specs = [{"construct_id": "con_a"}, {"construct_id": "con_b"}]
    _extraction_storage(monkeypatch, _Gamefiles([{"spec": item} for item in specs]))
    saved = []

    def save(spec, construct_id):
        if saved:
            raise RuntimeError("private-write-failure")
        saved.append((spec, construct_id))

    monkeypatch.setattr(forge.cf, "save_construct", save)
    response = client.get("/api/galaxy-studio/forge/extract/game-a")
    assert saved == [({"construct_id": "con_a", "build_id": None, "mounted": False}, "con_a")]
    assert response.status_code == 503
    assert "extracted" not in response.json()
    assert "private-write-failure" not in response.text


def test_extract_read_only_option_never_writes_the_library(client, monkeypatch):
    asset = {"construct_id": "con_a", "build_id": "game-a", "mounted": True}
    _extraction_storage(monkeypatch, _Gamefiles([{"spec": asset}]))
    monkeypatch.setattr(forge.cf, "save_construct", lambda *_args, **_kwargs: pytest.fail("read-only extraction wrote the library"))
    response = client.get("/api/galaxy-studio/forge/extract/game-a?into_library=false")
    assert response.status_code == 200
    assert response.json() == {"build_id": "game-a", "extracted": 1, "assets": [asset]}
