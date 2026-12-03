from __future__ import annotations

import asyncio
import importlib
import json
from pathlib import Path
import sys
from types import SimpleNamespace

from starlette.requests import Request

from skeleton.app.assembly import find_repo_root


def _runtime_module():
    root = find_repo_root(Path(__file__))
    backend = str(root / "backend")
    if backend not in sys.path:
        sys.path.insert(0, backend)
    return importlib.import_module("routes.app_runtime")


def test_runtime_status_aggregates_backend_engine_and_mongo(monkeypatch):
    runtime = _runtime_module()

    class FakeDB:
        async def command(self, name: str):
            assert name == "ping"
            return {"ok": 1}

    async def fake_engine(timeout_s: float):
        assert timeout_s == 0.5
        return {
            "name": "skeleton",
            "ok": True,
            "status": 200,
            "latency_ms": 7,
            "detail": "healthy",
        }

    monkeypatch.setattr(runtime, "core_db", FakeDB())
    monkeypatch.setattr(runtime, "_probe_engine", fake_engine)
    async def healthy_backend(_probe, _timeout):
        return {"name": "backend", "ok": True, "status": 200, "latency_ms": 1, "detail": "healthy"}
    monkeypatch.setattr(runtime, "_probe_backend", healthy_backend)

    monkeypatch.setattr(
        runtime,
        "public_readiness",
        lambda: {
            "canonical_actions": 21,
            "ready_actions": 18,
            "ready_pct": 85.7,
            "governed_unbound": 3,
            "unsafe_actions": 0,
            "policy_gaps": 0,
            "attestation_sha256": "abc123",
        },
    )

    payload = asyncio.run(runtime._runtime_status(500))

    assert payload["ok"] is True
    assert payload["application"]["name"] == "Skeleton"
    assert payload["contract"]["ready"] == "/api/app/ready"
    assert [item["name"] for item in payload["services"]] == [
        "backend",
        "skeleton",
        "mongo",
    ]
    assert all(item["ok"] for item in payload["services"])
    assert payload["product"]["available"] is True
    assert payload["product"]["ready_actions"] == 18
    assert payload["product"]["canonical_actions"] == 21


def test_runtime_status_fails_closed_when_state_is_unavailable(monkeypatch):
    runtime = _runtime_module()

    class FailedDB:
        async def command(self, name: str):
            raise RuntimeError("database unavailable")

    monkeypatch.setattr(runtime, "core_db", FailedDB())
    monkeypatch.setattr(runtime, "public_readiness", lambda: (_ for _ in ()).throw(RuntimeError("readiness unavailable")))
    async def healthy_engine(_timeout):
        return {
            "name": "skeleton",
            "ok": True,
            "status": 200,
            "latency_ms": 1,
            "detail": "healthy",
        }

    monkeypatch.setattr(runtime, "_probe_engine", healthy_engine)

    payload = asyncio.run(runtime._runtime_status(250))

    assert payload["ok"] is False
    mongo = next(item for item in payload["services"] if item["name"] == "mongo")
    assert mongo["ok"] is False
    assert mongo["detail"] == "RuntimeError"
    assert "database unavailable" not in json.dumps(payload)
    assert payload["product"]["available"] is False
    assert payload["product"]["detail"] == "RuntimeError"
    assert "readiness unavailable" not in json.dumps(payload)



def test_product_readiness_unavailable_never_reports_healthy(monkeypatch):
    runtime = _runtime_module()

    class HealthyDB:
        async def command(self, name: str):
            assert name == "ping"
            return {"ok": 1}

    async def healthy_engine(_timeout: float):
        return {
            "name": "skeleton",
            "ok": True,
            "status": 200,
            "latency_ms": 1,
            "detail": "healthy",
        }

    def unavailable_readiness():
        raise RuntimeError("readiness provider unavailable")

    monkeypatch.setattr(runtime, "core_db", HealthyDB())
    monkeypatch.setattr(runtime, "_probe_engine", healthy_engine)
    async def healthy_backend(_probe, _timeout):
        return {"name": "backend", "ok": True, "status": 200, "latency_ms": 1, "detail": "healthy"}
    monkeypatch.setattr(runtime, "_probe_backend", healthy_backend)
    monkeypatch.setattr(runtime, "public_readiness", unavailable_readiness)

    payload = asyncio.run(runtime._runtime_status(500))
    assert all(service["ok"] for service in payload["services"])
    assert payload["product"]["available"] is False
    assert payload["product"]["detail"] == "RuntimeError"
    assert payload["ok"] is False
    assert "readiness provider unavailable" not in json.dumps(payload)


def test_runtime_status_refuses_missing_or_unready_backend_probe(monkeypatch):
    runtime = _runtime_module()
    async def healthy_engine(_timeout):
        return {"name": "skeleton", "ok": True, "status": 200, "latency_ms": 1, "detail": "healthy"}
    class HealthyDB:
        async def command(self, _name):
            return {"ok": 1}
    async def unavailable_backend():
        from fastapi.responses import JSONResponse
        return JSONResponse(status_code=503, content={"status": "not_ready"})
    async def healthy_backend():
        return {"status": "ready"}

    monkeypatch.setattr(runtime, "_probe_engine", healthy_engine)
    monkeypatch.setattr(runtime, "core_db", HealthyDB())
    monkeypatch.setattr(runtime, "public_readiness", lambda: {})
    missing = asyncio.run(runtime._collect_runtime_status(500))
    failed = asyncio.run(runtime._collect_runtime_status(500, readiness_probe=unavailable_backend))
    ready = asyncio.run(runtime._collect_runtime_status(500, readiness_probe=healthy_backend))
    assert missing["ok"] is False and missing["services"][0]["ok"] is False
    assert failed["ok"] is False and failed["services"][0]["ok"] is False
    assert ready["ok"] is True and ready["services"][0]["ok"] is True


def test_ready_endpoint_uses_http_status_for_whole_app_verdict(monkeypatch):
    runtime = _runtime_module()

    async def healthy(_timeout_ms: int, *, state):
        return {"ok": True, "services": []}

    async def degraded(_timeout_ms: int, *, state):
        return {"ok": False, "services": []}

    monkeypatch.setattr(runtime, "_runtime_status", healthy)
    request = Request({"type": "http", "app": SimpleNamespace(state=SimpleNamespace())})
    healthy_response = asyncio.run(runtime.app_ready(request, 500))
    assert healthy_response.status_code == 200

    monkeypatch.setattr(runtime, "_runtime_status", degraded)
    degraded_response = asyncio.run(runtime.app_ready(request, 500))
    assert degraded_response.status_code == 503


def test_runtime_routes_are_manifest_owned():
    runtime = _runtime_module()

    manifest = runtime._MANIFEST
    paths = {route.path for route in runtime.router.routes}

    assert manifest.contract_path("bootstrap") in paths
    assert manifest.contract_path("status") in paths
    assert manifest.contract_path("ready") in paths
    assert runtime.router.prefix == manifest.public_contract["prefix"]


def test_backend_probe_timeout_cancels_observation_and_hides_exception():
    runtime = _runtime_module()
    cancelled = []

    async def blocked():
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.append(True)

    result = asyncio.run(runtime._probe_backend(blocked, 0.01))
    assert result["ok"] is False and result["detail"] == "timeout"
    assert cancelled == [True]

    async def failed():
        raise RuntimeError("private database credential")

    result = asyncio.run(runtime._probe_backend(failed, 0.1))
    assert result["ok"] is False
    assert "private database credential" not in json.dumps(result)


def test_backend_probe_rejects_success_http_with_unready_or_invalid_body():
    from fastapi.responses import JSONResponse

    runtime = _runtime_module()

    async def unready():
        return JSONResponse(status_code=200, content={"status": "not_ready"})

    async def malformed():
        return JSONResponse(status_code=200, content=["ready"])

    for probe in (unready, malformed):
        assert asyncio.run(runtime._probe_backend(probe, 0.1))["ok"] is False


def test_engine_probe_requires_admission_after_identity_liveness(monkeypatch):
    import httpx

    runtime = _runtime_module()
    real_client = httpx.AsyncClient
    identity = {
        "name": runtime._MANIFEST.name,
        "version": runtime._MANIFEST.version,
        "component": "engine",
        "ingress_prefix": runtime._MANIFEST.service("skeleton").ingress_prefix,
    }
    cases = [
        (200, {"status": "up", "probes": []}, True),
        (503, {"ready": False}, False),
        (200, {"status": "down", "ready": True}, False),
        (200, {"status": "up", "ready": False}, False),
    ]
    for status, readiness, expected in cases:
        observed = []

        def respond(request):
            observed.append(request.url.path)
            if request.url.path.endswith("/health/live"):
                return httpx.Response(200, json={"alive": True, "application": identity})
            return httpx.Response(status, json=readiness)

        monkeypatch.setattr(runtime.httpx, "AsyncClient", lambda **kwargs: real_client(
            **kwargs, transport=httpx.MockTransport(respond),
        ))
        result = asyncio.run(runtime._probe_engine(0.5))
        assert result["ok"] is expected
        assert observed == ["/api/v1/health/live", "/api/v1/health/ready"]
