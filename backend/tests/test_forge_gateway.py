"""Forge gateway BFF: app users reach sealed engine routes without ever holding the seal."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Dict, List

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from routes import forge_gateway as gw

SECRET = "0123456789abcdef" * 4
ALICE = {"email": "alice@example.com", "role": "editor", "tenant_id": "default"}
BOB = {"email": "bob@example.com", "role": "editor", "tenant_id": "default"}


class _Recorder(httpx.AsyncBaseTransport):
    """Wrap a transport and keep every outbound request for assertions."""

    def __init__(self, inner: httpx.AsyncBaseTransport) -> None:
        self.inner = inner
        self.requests: List[httpx.Request] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return await self.inner.handle_async_request(request)


class _LifespanBridge(httpx.AsyncBaseTransport):
    """Forward to a started engine (TestClient keeps its lifespan running)."""

    def __init__(self, client: TestClient) -> None:
        self.client = client

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        body = await request.aread()
        response = await asyncio.to_thread(
            self.client.request, request.method, request.url.raw_path.decode(), content=body, headers=dict(request.headers),
        )
        return httpx.Response(response.status_code, headers=response.headers, content=response.content)


def _app(user: Dict[str, Any] | None) -> FastAPI:
    app = FastAPI()
    app.include_router(gw.router)

    def current() -> Dict[str, Any]:
        if user is None:
            from fastapi import HTTPException

            raise HTTPException(status_code=401, detail="Authentication required")
        return user

    app.dependency_overrides[gw.require_builder] = current
    app.dependency_overrides[gw.require_reader] = current
    return app


@pytest.fixture()
def engine(monkeypatch: pytest.MonkeyPatch):
    """The real Skeleton engine app as the upstream (sealed, charter-gated)."""
    from skeleton.api.server import create_app

    monkeypatch.setenv("GF_SEAL_SECRET", SECRET)
    with TestClient(create_app(), base_url="http://engine.internal") as engine_client:  # runs the lifespan
        recorder = _Recorder(_LifespanBridge(engine_client))
        gw.configure_for_tests(config=gw.GatewayConfig(engine_url="http://engine.internal", builds_per_minute=50), transport=recorder)
        yield recorder
    gw.configure_for_tests(config=None, transport=None)


def _poll(client: TestClient, ref: str, timeout_s: float = 90.0) -> Dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        response = client.get(ref)
        assert response.status_code == 200, response.text
        view = response.json()
        if view.get("status") in {"succeeded", "failed", "cancelled", "dead_letter"}:
            return view
        time.sleep(0.2)
    raise AssertionError("build did not finish")


def test_build_through_gateway_against_real_engine(engine: _Recorder) -> None:
    client = TestClient(_app(ALICE))
    started = client.post("/api/forge-gateway/game/build", json={"brief": "A small platformer. Core loop: jump to the gate.", "playtest": "off"},
                          headers={"Idempotency-Key": "alice-build-0001", "x-request-id": "rid-1"})
    assert started.status_code == 202, started.text
    ack = started.json()
    assert ack["status_ref"] == f"/api/forge-gateway/game/build/{ack['execution_id']}"
    assert ack["gateway"]["schema"] == gw.SCHEMA
    assert int(started.headers["content-length"]) == len(started.content)  # rewritten body, fresh length
    assert started.headers["x-request-id"] == "rid-1"
    view = _poll(client, ack["status_ref"])
    assert view["status"] == "succeeded", view

    outbound = engine.requests[0]
    seal = outbound.headers["x-gf-seal"]
    principal, actor, expiry, mac = seal.split(".")
    assert principal == "forge-gateway" and actor.startswith("app-") and len(mac) == 64
    assert 0 < int(expiry) - time.time() <= gw.SEAL_TTL_S
    assert outbound.headers["idempotency-key"] == "alice-build-0001"
    assert outbound.headers["x-request-id"] == "rid-1"
    assert "authorization" not in outbound.headers
    assert SECRET not in json.dumps(ack) and SECRET not in started.text
    # Nothing the client sent is forwarded beyond the allow-listed headers.
    assert set(outbound.headers) <= {"x-gf-seal", "x-skeleton-tenant", "x-request-id", "accept", "idempotency-key", "content-type", "content-length", "host", "accept-encoding", "connection", "user-agent"}


def test_builds_are_isolated_per_user(engine: _Recorder) -> None:
    alice = TestClient(_app(ALICE))
    bob = TestClient(_app(BOB))
    ack = alice.post("/api/forge-gateway/game/build", json={"brief": "A tiny top-down shooter.", "playtest": "off"}).json()
    assert bob.get(ack["status_ref"]).status_code == 404
    assert alice.get(ack["status_ref"]).status_code == 200


def test_unauthenticated_and_validation(engine: _Recorder) -> None:
    anon = TestClient(_app(None))
    assert anon.post("/api/forge-gateway/game/build", json={"brief": "x"}).status_code == 401
    client = TestClient(_app(ALICE))
    for body in ({"brief": "   "}, {"brief": "x" * (gw.MAX_BRIEF_CHARS + 1)}, {"brief": "ok", "playtest": "maybe"},
                 {"brief": "ok", "project_root": "/etc"}, {"brief": "ok", "actor_id": "someone-else"}):
        assert client.post("/api/forge-gateway/game/build", json=body).status_code == 422, body
    assert client.post("/api/forge-gateway/game/build", json={"brief": "ok"}, headers={"Idempotency-Key": "bad key!"}).status_code == 422
    assert client.get("/api/forge-gateway/game/build/..%2Fadmin").status_code == 404
    assert client.post("/api/forge-gateway/gameforge/run", json={"vision": "v", "out": "/tmp/x"}).status_code == 422
    assert engine.requests == []  # nothing invalid reached the engine


def test_rate_limit_per_user(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: List[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(202, json={"execution_id": f"exec-{len(calls)}", "status": "queued"})

    monkeypatch.setenv("GF_SEAL_SECRET", SECRET)
    now = [1000.0]
    gw.configure_for_tests(config=gw.GatewayConfig(engine_url="http://engine.internal", builds_per_minute=2),
                           transport=httpx.MockTransport(handler), clock=lambda: now[0])
    try:
        alice = TestClient(_app(ALICE))
        bob = TestClient(_app(BOB))
        for _ in range(2):
            assert alice.post("/api/forge-gateway/game/build", json={"brief": "b"}).status_code == 202
        limited = alice.post("/api/forge-gateway/game/build", json={"brief": "b"})
        assert limited.status_code == 429 and int(limited.headers["retry-after"]) >= 1
        assert bob.post("/api/forge-gateway/game/build", json={"brief": "b"}).status_code == 202
        now[0] += 61
        assert alice.post("/api/forge-gateway/game/build", json={"brief": "b"}).status_code == 202
        assert len(calls) == 4
    finally:
        gw.configure_for_tests(config=None, transport=None)


@pytest.mark.parametrize("upstream_status,body,expected,fragment", [
    (401, {"detail": "invalid seal"}, 502, "credentials"),
    (500, {"detail": "Traceback: secret stuff"}, 502, "failed"),
    (503, {"error": "service_unavailable"}, 503, "Try again"),
    (422, {"detail": "brief must be a string"}, 422, "brief must be"),
    (403, {"detail": {"error": "charter_denied", "reason": "paused"}}, 403, "charter_denied"),
])
def test_engine_errors_are_mapped(monkeypatch: pytest.MonkeyPatch, upstream_status: int, body: Dict[str, Any], expected: int, fragment: str) -> None:
    monkeypatch.setenv("GF_SEAL_SECRET", SECRET)
    gw.configure_for_tests(config=gw.GatewayConfig(engine_url="http://engine.internal"),
                           transport=httpx.MockTransport(lambda r: httpx.Response(upstream_status, json=body)))
    try:
        response = TestClient(_app(ALICE)).post("/api/forge-gateway/game/build", json={"brief": "b"})
        assert response.status_code == expected
        assert fragment in response.text and "Traceback" not in response.text
    finally:
        gw.configure_for_tests(config=None, transport=None)


def test_sealed_request_never_follows_or_returns_an_engine_redirect(monkeypatch):
    calls = []

    def redirect(request):
        calls.append(request.url.host)
        return httpx.Response(307, headers={"location": "https://other.test/build"}, json={"status": "queued"})

    monkeypatch.setenv("GF_SEAL_SECRET", SECRET)
    gw.configure_for_tests(config=gw.GatewayConfig(engine_url="http://ENGINE.internal/"),
                           transport=httpx.MockTransport(redirect))
    try:
        response = TestClient(_app(ALICE)).post("/api/forge-gateway/game/build", json={"brief": "b"})
        assert response.status_code == 502
        assert "queued" not in response.text and "location" not in response.headers
        assert calls == ["engine.internal"]
    finally:
        gw.configure_for_tests(config=None, transport=None)


def test_engine_unreachable_and_unconfigured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GF_SEAL_SECRET", SECRET)

    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    gw.configure_for_tests(config=gw.GatewayConfig(engine_url="http://engine.internal"), transport=httpx.MockTransport(boom))
    try:
        assert TestClient(_app(ALICE)).post("/api/forge-gateway/game/build", json={"brief": "b"}).status_code == 502
    finally:
        gw.configure_for_tests(config=None, transport=None)
    monkeypatch.delenv("FORGE_GATEWAY_ENGINE_URL", raising=False)
    monkeypatch.delenv("SKELETON_INTERNAL_URL", raising=False)
    client = TestClient(_app(ALICE))
    assert client.post("/api/forge-gateway/game/build", json={"brief": "b"}).status_code == 503
    status = client.get("/api/forge-gateway/status").json()
    assert status["engine_configured"] is False and status["seal_configured"] is True
    assert SECRET not in json.dumps(status)


def test_missing_seal_secret_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GF_SEAL_SECRET", raising=False)
    monkeypatch.delenv("GF_SEAL_KEYRING", raising=False)
    gw.configure_for_tests(config=gw.GatewayConfig(engine_url="http://engine.internal"),
                           transport=httpx.MockTransport(lambda r: httpx.Response(202, json={})))
    try:
        assert TestClient(_app(ALICE)).post("/api/forge-gateway/game/build", json={"brief": "b"}).status_code == 503
    finally:
        gw.configure_for_tests(config=None, transport=None)


@pytest.mark.parametrize("url", [
    "ftp://x", "http://u:p@x", "http://x/path", "http://x?q=1", "http://x#f", "not a url",
    "http://x?", "http://x#", "http://[::1]suffix", "http://x:65536", "http://x:0",
    "http://127.1", "http://x\n", " http://x", "http://[broken",
])
def test_engine_url_must_be_plain_origin(url: str) -> None:
    with pytest.raises(gw.GatewayConfigError):
        gw.normalise_engine_url(url)
    with pytest.raises(gw.GatewayConfigError):
        gw.GatewayConfig(engine_url=url)


@pytest.mark.parametrize("source", ["FORGE_GATEWAY_ENGINE_URL", "SKELETON_INTERNAL_URL"])
def test_malformed_config_stops_before_seal_and_keeps_status_private(monkeypatch, source):
    monkeypatch.delenv("FORGE_GATEWAY_ENGINE_URL", raising=False)
    monkeypatch.setenv("SKELETON_INTERNAL_URL", "http://skeleton:8001")
    monkeypatch.setenv(source, "https://private-engine.internal\n")
    monkeypatch.setattr(gw, "_mint", lambda *_: pytest.fail("invalid origin reached seal minting"))
    client = TestClient(_app(ALICE))
    status = client.get("/api/forge-gateway/status")
    assert status.status_code == 200 and status.json()["engine_configured"] is False
    response = client.post("/api/forge-gateway/game/build", json={"brief": "b"})
    assert response.status_code == 503
    assert "private-engine" not in status.text + response.text


def test_canonical_engine_fallback_and_explicit_override(monkeypatch):
    monkeypatch.delenv("FORGE_GATEWAY_ENGINE_URL", raising=False)
    monkeypatch.setenv("SKELETON_INTERNAL_URL", "http://SKELETON:8001/")
    assert gw.GatewayConfig.from_env().engine_url == "http://skeleton:8001"
    monkeypatch.setenv("FORGE_GATEWAY_ENGINE_URL", "https://[::1]:8443/")
    assert gw.GatewayConfig.from_env().engine_url == "https://[::1]:8443"


def test_actor_is_stable_pseudonymous_and_tenant_scoped() -> None:
    a1 = gw.caller_from_user(ALICE)
    a2 = gw.caller_from_user({**ALICE, "email": "ALICE@example.com"})
    other_tenant = gw.caller_from_user({**ALICE, "tenant_id": "acme"})
    assert a1.actor == a2.actor and a1.actor != other_tenant.actor
    assert "alice" not in a1.actor and len(a1.actor) <= 128
    with pytest.raises(Exception):
        gw.caller_from_user({"role": "editor"})


def test_registered_in_route_registry() -> None:
    from core.routes_registry import KNOWN_ROUTES

    assert ("routes.forge_gateway", "router") in KNOWN_ROUTES


# --------------------------------------------------------------------------- operator run/intake parity
def test_gateway_literals_match_engine_contract() -> None:
    """The gateway's allow-listed enums are the engine's, so valid operator input is never refused."""
    from typing import get_args

    from skeleton.app.runtime.command_contracts import MATERIALISE_TARGETS
    from skeleton.forge.repair import REPAIR_MODES

    assert set(get_args(gw.Target)) == set(MATERIALISE_TARGETS)
    assert set(get_args(gw.RepairMode)) == set(REPAIR_MODES)


def test_operator_run_through_gateway_against_real_engine(engine: _Recorder) -> None:
    """The Expo forge-operator console's run body (target/archetype/repair_mode) reaches the sealed engine."""
    client = TestClient(_app(ALICE))
    body = {"vision": "A tiny platformer: jump across three ledges to the flag.", "target": "json",
            "playtest": "off", "repair_mode": "suggest", "include_files": False}
    response = client.post("/api/forge-gateway/gameforge/run", json=body, headers={"Idempotency-Key": "alice-run-000001"})
    assert response.status_code == 200, response.text
    assert response.json()["gateway"]["schema"] == gw.SCHEMA
    outbound = engine.requests[-1]
    assert outbound.url.path == "/api/v1/gameforge/run"
    sent = json.loads(outbound.content)
    assert sent["target"] == "json" and sent["repair_mode"] == "suggest" and sent["include_files"] is False
    assert outbound.headers["x-gf-seal"].startswith("forge-gateway.app-")
    assert outbound.headers["idempotency-key"] == "alice-run-000001"
    assert SECRET not in response.text


def test_operator_intake_through_gateway_against_real_engine(engine: _Recorder) -> None:
    client = TestClient(_app(ALICE))
    body = {"answers": {"genre": "platformer", "goal": "reach the flag"}, "target": "yaml", "playtest": "off", "repair_mode": "apply"}
    response = client.post("/api/forge-gateway/gameforge/intake", json=body)
    assert response.status_code == 200, response.text
    assert "intake" in response.json()
    sent = json.loads(engine.requests[-1].content)
    assert engine.requests[-1].url.path == "/api/v1/gameforge/intake"
    assert sent["target"] == "yaml" and sent["answers"]["genre"] == "platformer"


@pytest.mark.parametrize("path,body", [
    ("/api/forge-gateway/gameforge/run", {"vision": "v", "target": "exe"}),
    ("/api/forge-gateway/gameforge/run", {"vision": "v", "repair_mode": "rewrite"}),
    ("/api/forge-gateway/gameforge/run", {"vision": "v", "archetype": "a" * 65}),
    ("/api/forge-gateway/gameforge/intake", {"answers": {"genre": "x"}, "target": "../godot"}),
    ("/api/forge-gateway/gameforge/intake", {"answers": {"genre": "x"}, "project_root": "/tmp"}),
    ("/api/forge-gateway/gameforge/intake", {"answers": {}}),
])
def test_operator_bodies_stay_allow_listed(engine: _Recorder, path: str, body: Dict[str, Any]) -> None:
    assert TestClient(_app(ALICE)).post(path, json=body).status_code == 422
    assert engine.requests == []


@pytest.mark.parametrize("engine_secret,expected_status", [
    (SECRET, 200), ("independent-wrong-engine-key-" + "x" * 40, 401), (None, 503),
])
def test_bff_producer_and_actual_engine_charter_consumer_require_same_role_secret(
    monkeypatch: pytest.MonkeyPatch, engine_secret, expected_status: int,
) -> None:
    from fastapi import Depends
    from skeleton.api.charter_gate import require_charter
    from skeleton.api.middleware import install_gate

    monkeypatch.delenv("GF_SEAL_KEYRING", raising=False)
    monkeypatch.delenv("GF_SEAL_LEGACY", raising=False)
    caller = gw.caller_from_user(ALICE)
    # Mint with the actual BFF producer, then switch to the independent
    # consumer environment. A shared process-global test secret must not hide
    # a production role that never received the producer's key.
    with monkeypatch.context() as producer:
        producer.setenv("GF_SEAL_SECRET", SECRET)
        headers = gw._forward_headers(caller, "role-seal-probe", "role-seal-probe-0001")
    if engine_secret is None:
        monkeypatch.delenv("GF_SEAL_SECRET", raising=False)
    else:
        monkeypatch.setenv("GF_SEAL_SECRET", engine_secret)
    reached = []
    engine = FastAPI()

    @engine.get("/api/v1/game/build/role-seal-probe")
    def protected(attester: str = Depends(require_charter("forge", "run"))):
        reached.append(attester)
        return {"attester": attester}

    install_gate(engine)
    with TestClient(engine) as client:
        response = client.get("/api/v1/game/build/role-seal-probe", headers=headers)
    assert response.status_code == expected_status
    assert reached == ([caller.actor] if expected_status == 200 else [])
    assert SECRET not in response.text
    assert "authorization" not in headers


@pytest.mark.parametrize("operation,brief", [
    ("run", {"vision": "A small platformer. Jump across three ledges to the flag."}),
    ("intake", {"answers": {"genre": "platformer", "goal": "reach the flag"}}),
])
def test_godot_operator_export_is_bound_to_original_result(engine, operation, brief):
    from skeleton.forge.source_manifest import source_manifest

    response = TestClient(_app(ALICE)).post(
        f"/api/forge-gateway/gameforge/{operation}",
        json={**brief, "target": "godot", "playtest": "off", "include_files": True},
    )
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    payload = response.json()
    assert payload["succeeded"] and "project.godot" in payload["files"], payload.get("source_export")
    assert payload["source_manifest"] == source_manifest(payload["files"])
    assert payload["source_export"]["manifest_sha256"] == payload["source_manifest"]["sha256"]
    assert len(engine.requests) == 1


def test_queued_source_resume_uses_original_actor_result_without_rebuilding(engine):
    from skeleton.forge.source_manifest import source_manifest

    client = TestClient(_app(ALICE))
    ack = client.post("/api/forge-gateway/game/build", json={
        "brief": "A small platformer. Core loop: jump over a gap.", "playtest": "off", "include_files": True,
    }).json()
    view = _poll(client, ack["status_ref"])
    assert view["status"] == "succeeded"
    result = view["result"]
    assert result["source_manifest"] == source_manifest(result["files"])
    assert result["source_export"]["origin"] == "gateway_transport"
    assert result["source_export"]["manifest_sha256"] == result["source_manifest"]["sha256"]
    assert TestClient(_app(BOB)).get(ack["status_ref"]).status_code == 404
    resumed = client.get(ack["status_ref"])
    assert resumed.headers["cache-control"] == "private, no-store"
    assert resumed.json()["result"] == result
    assert sum(r.method == "POST" for r in engine.requests) == 1


@pytest.mark.parametrize("fault", [
    "ledger", "seal", "duplicate_seal", "verification", "failed", "digest", "same_size_tamper",
    "extra", "oversize", "unsafe", "no_manifest", "case_alias", "omitted", "unsolicited",
])
def test_operator_gateway_denies_unverified_or_unsolicited_archive(fault):
    from skeleton.forge.source_manifest import source_manifest

    files = {"project.godot": "original"}
    report = {
        "succeeded": True, "ledger": {"valid": True}, "forge": {"verification": {"accepted": True}},
        "run": {"succeeded": True, "stages": [{"name": "seal", "status": "SUCCEEDED"}]},
        "files": files, "file_names": sorted(files), "source_manifest": source_manifest(files),
        "source_export": {"status": "ready"},
    }
    if fault == "ledger":
        report["ledger"]["valid"] = False
    elif fault == "seal":
        report["run"]["stages"][0]["status"] = "FAILED"
    elif fault == "duplicate_seal":
        report["run"]["stages"] *= 2
    elif fault == "verification":
        report["forge"]["verification"]["accepted"] = False
    elif fault == "failed":
        report["succeeded"] = False
    elif fault == "digest":
        report["source_manifest"]["sha256"] = "0" * 64
    elif fault == "same_size_tamper":
        files["project.godot"] = "tampered"
    elif fault == "extra":
        files["extra.gd"] = ""
    elif fault == "oversize":
        files["project.godot"] = "x" * (8 * 1024 * 1024 + 1)
    elif fault == "unsafe":
        files["../bad"] = ""
    elif fault == "no_manifest":
        report.pop("source_manifest")
    elif fault == "case_alias":
        files["PROJECT.godot"] = ""
    elif fault == "omitted":
        report["files_omitted"] = True
    gw._project_sources("gameforge.run", report, gw.caller_from_user(ALICE), "",
                        {"target": "godot", "include_files": fault != "unsolicited"})
    assert "files" not in report
    assert report.get("source_export", {}).get("status") != "ready"


@pytest.mark.parametrize("target", ["json", "yaml", "unexpected"])
def test_only_the_bound_structured_document_may_leave_gateway(target):
    import hashlib

    name = f"blueprint.{target}"
    content = "example"
    base = {
        "succeeded": True, "ledger": {"valid": True}, "forge": {"verification": {"accepted": True}},
        "run": {"succeeded": True, "stages": [{"name": "seal", "status": "SUCCEEDED"}]},
        "file_names": [name], "structured_export": {
            "target": target, "path": name, "bytes": len(content), "sha256": hashlib.sha256(content.encode()).hexdigest(),
        },
    }
    for files in ({name: content}, {name: "changed"}, {name: content, "project.godot": ""}):
        report = {**base, "files": files}
        gw._project_sources("gameforge.intake", report, gw.caller_from_user(ALICE), "",
                            {"target": target, "include_files": True})
        assert ("files" in report) == (target in ("json", "yaml") and files == {name: content})
        assert "source_export" not in report
