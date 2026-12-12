import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import game_frontier_authoring as gfa
from routes import game_frontier_authoring as r
from routes.gameforge_auth import get_current_user

EDITOR = {"email": "e@x", "tenant_id": "t1", "role": "editor"}
VIEWER = {"email": "e@x", "tenant_id": "t1", "role": "viewer"}
BASE = "/game-frontier-authoring/projects/p1"


@pytest.fixture
def client(monkeypatch, tmp_path):
    async def fake_source(scope, project_id):
        return {"version": 1}, {}
    monkeypatch.setattr(gfa, "_source", fake_source)
    monkeypatch.setenv(gfa.GAME_SAVE_DB_ENV, str(tmp_path / "gf.db"))
    gfa._reset_save_plane()
    app = FastAPI()
    app.include_router(r.router)
    user = {"u": EDITOR}
    app.dependency_overrides[get_current_user] = lambda: user["u"]
    c = TestClient(app)
    c.user = user
    yield c
    gfa._reset_save_plane()


def test_save_restore_paged(client):
    body = {"sequence": 1, "sections": {"weather": {"wind": 3}},
            "receipts": [{"chunk_id": f"c{i}", "body": {"i": i}} for i in range(5)]}
    res = client.post(f"{BASE}/saves/main", json=body)
    assert res.status_code == 200, res.text
    assert res.json()["receipt_root"]
    page = client.get(f"{BASE}/saves/main", params={"cursor": 2, "limit": 2}).json()
    assert page["sections"] == {"weather": {"wind": 3}}
    assert [x["body"]["i"] for x in page["receipts"]["items"]] == [2, 3]
    assert page["receipts"]["next_cursor"] == 4
    assert client.post(f"{BASE}/saves/main", json=body).status_code == 409
    assert client.get(f"{BASE}/saves/none").status_code == 409
    assert client.get(f"{BASE}/saves/main", params={"limit": 0}).status_code == 422


def test_viewer_cannot_write(client):
    client.user["u"] = VIEWER
    res = client.post(f"{BASE}/saves/main", json={"sequence": 1, "sections": {}})
    assert res.status_code == 403
    assert client.post(f"{BASE}/replays/r",
                       json={"frames": [{"frame": 0, "event": {}}]}).status_code == 403


def test_replay_routes(client):
    frames = [{"frame": f, "event": {"d": f}} for f in range(4)]
    assert client.post(f"{BASE}/replays/run", json={"frames": frames}).status_code == 200
    bad = client.post(f"{BASE}/replays/run",
                      json={"frames": [{"frame": 1, "event": {"d": 9}}]})
    assert bad.status_code == 409
    out = client.get(f"{BASE}/replays/run", params={"after": 0, "upto": 2}).json()
    assert [f["frame"] for f in out["frames"]] == [1, 2]
    assert client.post(f"{BASE}/replays/run", json={"extra": 1}).status_code == 422


def test_viewer_reads_only_owned_progress_and_cannot_change_scope(client):
    body = {"sequence": 7, "sections": {"weather": {"wind": 4}}}
    saved = client.post(f"{BASE}/saves/main", json=body).json()
    assert client.post(f"{BASE}/replays/run", json={"frames": [{"frame": 0, "event": {}}]}).status_code == 200
    client.user["u"] = VIEWER
    assert client.get(f"{BASE}/saves/main").json()["seal"] == saved["seal"]
    assert len(client.get(f"{BASE}/replays/run").json()["frames"]) == 1
    client.user["u"] = {**VIEWER, "email": "different@example.invalid"}
    assert client.get(f"{BASE}/saves/main").status_code == 409
    assert client.get(f"{BASE}/replays/run").json()["frames"] == []
    client.user["u"] = {**EDITOR, "dev_mode": True}
    assert client.get(f"{BASE}/saves/main").status_code == 401
    assert client.post(f"{BASE}/saves/main", json=body).status_code == 401


def test_closed_payloads_and_invalid_windows_never_commit(client):
    body = {"sequence": 0, "sections": {"quest": {}}}
    for bad in ({**body, "owner_id": "somebody"}, {**body, "sequence": True},
                {**body, "receipts": [{"chunk_id": "id", "owner_id": "other"}]}):
        assert client.post(f"{BASE}/saves/main", json=bad).status_code == 422
    huge = {**body, "sections": {"quest": {"name": "x" * 1048576}}}
    assert client.post(f"{BASE}/saves/main", json=huge).status_code == 413
    assert client.post(f"{BASE}/saves/main", json=body).status_code == 200
    for bad in ({"after": -2}, {"after": 4, "upto": 2}, {"context_upto": -2}, {"limit": 513}):
        assert client.get(f"{BASE}/replays/run", params=bad).status_code == 422
    assert client.get(f"{BASE}/saves/main", params={"sequence": -1}).status_code == 422


def test_sparse_replay_cursor_and_context_bound(client):
    frames = [{"frame": 2 * i, "event": {"score": i}} for i in range(72)]
    path = f"{BASE}/replays/run"
    write = client.post(path, json={"frames": frames}).json()
    first = client.get(path, params={"limit": 3, "upto": 10}).json()
    assert first["frames"] == frames[:3] and first["next_after"] == 4
    second = client.get(path, params={"limit": 3, "after": first["next_after"], "upto": 10}).json()
    assert second["frames"] == frames[3:6] and second["next_after"] is None
    assert second["ai_context"][-1] == frames[5]["event"]
    full = client.get(path).json()
    assert full["head_digest"] == write["head_digest"]
    assert full["ai_context"] == [f["event"] for f in frames[-64:]]


def test_restore_recomputes_real_simulation_receipt_on_unchanged_source(client, monkeypatch):
    from skeleton.forge.game_frontier_studio_document import create_authoring_project, authored_document

    project = create_authoring_project("p1", width=7, height=7)
    original = authored_document(project)

    async def source(scope, project_id):
        assert scope == {"tenant_id": "t1", "owner_id": "e@x"} and project_id == "p1"
        return {"version": 3}, project

    monkeypatch.setattr(gfa, "_source", source)
    probe = {"position_xyz_m": [2, 1, 4], "current_signals": {"altitude_m": 3},
             "flags": {}, "now_ms": 50000, "mass_kg": 75}
    simulate = f"{BASE}/gameplay/simulate"
    slot = f"{BASE}/saves/forge-simulation"
    first = client.post(simulate, json=probe)
    assert first.status_code == 200, first.text
    result = first.json()
    assert result["source_version"] == 3 and result["native_engine_executed"] is False
    simulation = {key: result[key] for key in ("project_id", "source_version", "source_sha256", "receipt_sha256")}
    simulation["input"] = probe
    saved = client.post(slot, json={"sequence": 1, "sections": {"simulation": simulation}})
    assert saved.status_code == 200, saved.text
    gfa._reset_save_plane()
    client.user["u"] = VIEWER
    restored = client.get(slot, params={"sequence": 1}).json()
    assert restored["seal"] == saved.json()["seal"]
    state = restored["sections"]["simulation"]
    replayed = client.post(simulate, json=state["input"]).json()
    assert replayed["receipt_sha256"] == state["receipt_sha256"] == result["receipt_sha256"]
    assert authored_document(project) == original
