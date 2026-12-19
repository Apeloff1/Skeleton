"""The application registry and old stage names share one implementation."""
import asyncio
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import routes_registry
from core.core_v1_webhooks import set_runtime
from routes.gameforge_auth import get_current_user


def test_delivery_routes_mounted_by_registry_and_fail_closed(monkeypatch, tmp_path):
    only_core = [entry for entry in routes_registry.KNOWN_ROUTES if entry[0].startswith("routes.core_v1_")]
    monkeypatch.setattr(routes_registry, "KNOWN_ROUTES", only_core)
    monkeypatch.setattr(routes_registry, "KNOWN_ROUTES_WITH_PREFIX", [])
    monkeypatch.delenv("SKELETON_BACKEND_CORE_KEKS", raising=False)
    db = tmp_path / "core.sqlite"
    monkeypatch.setenv("SKELETON_BACKEND_CORE_DB", str(db))
    set_runtime(None)
    app = FastAPI()
    report = routes_registry.register_known_routes(app)
    assert report["skipped_names"] == []
    assert "/api/v1/core/deliveries" in report["mounted_paths"]["routes.core_v1_delivery_ops"]
    app.dependency_overrides[get_current_user] = lambda: None
    with TestClient(app) as client:
        for endpoint in ("webhooks", "deliveries", "dlq", "attempts", "admin/secrets/status"):
            response = client.get("/api/v1/core/" + endpoint)
            assert response.status_code == 401
        app.dependency_overrides[get_current_user] = lambda: {
            "email": "a@example.com", "tenant_id": "t1", "role": "viewer",
        }
        for endpoint in ("webhooks", "deliveries", "dlq", "attempts"):
            response = client.get("/api/v1/core/" + endpoint)
            assert response.status_code == 503
            assert response.json()["error"]["code"] == "CORE.STORE.UNAVAILABLE"
            assert "KEK" not in response.text
        assert not db.exists()


def test_snowball_has_one_forge_per_stage():
    from routes import game_kb as kb, game_kb_ext_a as a, game_kb_ext_b as b, game_kb_extended as shared
    assert len(shared.EXTENDED_STAGES) == 8
    assert not set(a.EXTENDED_STAGES_A).intersection(b.EXTENDED_STAGES_B)
    assert a._A_FORGES | b._B_FORGES == shared._NEW_FORGES
    for stage, forge in shared._NEW_FORGES.items():
        assert kb._FORGES[stage] is forge
        assert stage in kb._APPROVABLE
        assert kb._STAGE_ART[stage] in kb._DOWNSTREAM
    assert "city_layout" in kb._DOWNSTREAM["nature_config"]


@pytest.mark.parametrize("stage", ["quality", "tuning", "critters", "nature", "realism", "fine_mechanics", "movement", "city"])
def test_extended_forges_use_the_active_policy_and_stop_on_denial(stage, monkeypatch):
    from routes import game_kb as kb, game_kb_extended as shared

    async def brief(pid):
        return {"title": "Ridge", "genre": "platformer", "brief": "reach the gate"}

    async def context(pid, keys):
        if stage == "tuning":
            assert "balance_params" in keys
        return "{}"

    async def denied(*args, **kwargs):
        assert kwargs["pid"] == "ridge"
        raise PermissionError("quality policy denied")

    async def never_store(*args, **kwargs):
        pytest.fail("denial must not publish artifacts")

    monkeypatch.setattr(shared, "_game_brief", brief)
    monkeypatch.setattr(shared, "_kb_context", context)
    monkeypatch.setattr(kb, "_llm_json", denied)
    monkeypatch.setattr(shared, "_store", never_store)
    with pytest.raises(PermissionError, match="quality policy denied"):
        asyncio.run(kb._FORGES[stage]("ridge"))
