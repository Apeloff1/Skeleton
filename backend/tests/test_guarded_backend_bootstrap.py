"""Trusted bootstrap ordering fixtures; live source custody is qualified separately."""
from __future__ import annotations

from dataclasses import FrozenInstanceError, replace
import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest

from core.engine_client import EngineClient, EngineClientConfig
from services import guarded_bootstrap as bootstrap
from skeleton.persistence.source_writer_custody import SourceDeploymentBinding


@pytest.fixture(autouse=True)
def isolate_fixture_only_full_mode_selection(monkeypatch):
    from services import rag_service
    monkeypatch.setattr(rag_service, "_full_guarded_required", False)


def config(profile="full-guarded-local"):
    return bootstrap.GuardedBackendConfig(profile=profile,
        binding=SourceDeploymentBinding("bootstrap-fixture", 1, "fixture-rs", "app", "memory", "epoch", "a" * 64),
        epoch_database=object(), migration_authorizer=AsyncMock(), onboarding_authorizer=AsyncMock(),
        private_key=Ed25519PrivateKey.generate(), authority_id="source-fixture",
        engine_client=EngineClient(EngineClientConfig("http://engine.test", service_token="x" * 48)))


def test_configuration_is_frozen_closed_and_never_repr_discloses_private_keys_or_tokens():
    trusted = config()
    with pytest.raises(FrozenInstanceError):
        trusted.profile = "unguarded"
    assert "private_key=" not in repr(trusted)
    assert "engine_client=" not in repr(trusted)
    assert "x" * 48 not in repr(trusted)
    for fields in ({"profile": "unguarded"}, {"chroma_port": True}, {"chroma_ssl": "false"},
                   {"binding": {}}, {"private_key": "private-key"}):
        with pytest.raises(ValueError):
            replace(trusted, **fields)


@pytest.mark.asyncio
async def test_sources_start_before_real_rag_preparation_and_alias_refresh_off_event_loop(monkeypatch):
    from core import guarded_sources
    from services import rag_service, memory_engine
    events = []
    main_thread = threading.get_ident()
    sources = SimpleNamespace(start=AsyncMock(side_effect=lambda: events.append("source-start")),
                              close=AsyncMock(side_effect=lambda: events.append("source-close")))

    async def install(**kwargs):
        events.append("source-install")
        assert kwargs["binding"] == trusted.binding
        return sources

    def prepare(**kwargs):
        assert threading.get_ident() != main_thread
        assert isinstance(kwargs["embedding_provider"], bootstrap.EngineEmbeddingProxy)
        events.append("rag-prepared")
        return prepared

    trusted, prepared = config(), object()
    monkeypatch.setattr(trusted.engine_client, "local_embedding_health", AsyncMock(return_value={"loaded": True}))
    monkeypatch.setattr(guarded_sources, "install_guarded_sources", install)
    monkeypatch.setattr(rag_service, "install_full_guarded_rag", prepare)
    monkeypatch.setattr(memory_engine, "_rag", None)
    runtime = await trusted.bootstrap()(object())
    await runtime.wait_ready()
    assert runtime.rag is prepared and memory_engine._rag is prepared
    assert events == ["source-install", "source-start", "rag-prepared"]
    await runtime.close()
    await runtime.close()
    assert events[-1] == "source-close"
    sources.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_source_first_boot_exposes_auth_but_holds_product_and_websocket_until_actual_preparation(monkeypatch):
    from core import guarded_sources
    from services import rag_service, memory_engine
    from fastapi import FastAPI
    import httpx
    entered, release = asyncio.Event(), asyncio.Event()
    source_stop = asyncio.Event()
    source_task = asyncio.create_task(source_stop.wait())
    async def stop_sources():
        source_stop.set()
        await source_task
    sources = SimpleNamespace(start=AsyncMock(), close=AsyncMock(side_effect=stop_sources),
        custodian=SimpleNamespace(_task=source_task, last_error_code=None))
    monkeypatch.setattr(guarded_sources, "install_guarded_sources", AsyncMock(return_value=sources))
    trusted, prepared = config(), object()
    async def health():
        entered.set()
        await release.wait()
        return {"loaded": True}
    monkeypatch.setattr(trusted.engine_client, "local_embedding_health", health)
    monkeypatch.setattr(rag_service, "install_full_guarded_rag", lambda **kwargs: prepared)
    monkeypatch.setattr(memory_engine, "_rag", None)
    runtime = await trusted.bootstrap()(object())
    await entered.wait()
    assert runtime.phase == "source-ready" and runtime.ready is False
    app = FastAPI()
    app.state.guarded_application_runtime = runtime
    app.add_middleware(bootstrap.GuardedApplicationAdmissionMiddleware, application=app)
    @app.get("/api/auth/registration-test")
    @app.get("/api/product-test")
    async def endpoint():
        return {"invoked": True}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://app.test") as client:
        assert (await client.get("/api/auth/registration-test")).status_code == 200
        denied = await client.get("/api/product-test")
        assert denied.status_code == 503 and denied.json()["phase"] == "source-ready"
        assert (await runtime.observe_readiness())["ok"] is False
        sent = []
        middleware = bootstrap.GuardedApplicationAdmissionMiddleware(app, application=app)
        await middleware({"type": "websocket", "path": "/api/live"}, None, lambda message: _capture(sent, message))
        assert sent == [{"type": "websocket.close", "code": 1013}]
        release.set()
        await runtime.wait_ready()
        assert runtime.ready is True and runtime.phase == "ready"
        assert memory_engine._rag is prepared
        assert (await client.get("/api/product-test")).status_code == 200
    await runtime.close()


async def _capture(sent, message):
    sent.append(message)


@pytest.mark.asyncio
async def test_phased_identity_failure_holds_and_never_retries_or_starts_projection(monkeypatch):
    from core import guarded_sources
    from core.engine_client import EngineProtocolError
    from services import rag_service
    sources = SimpleNamespace(start=AsyncMock(), close=AsyncMock())
    monkeypatch.setattr(guarded_sources, "install_guarded_sources", AsyncMock(return_value=sources))
    trusted = config()
    health = AsyncMock(side_effect=EngineProtocolError("fixture model identity mismatch"))
    prepare = AsyncMock(side_effect=AssertionError("must never prepare untrusted identity"))
    monkeypatch.setattr(trusted.engine_client, "local_embedding_health", health)
    monkeypatch.setattr(rag_service, "install_full_guarded_rag", prepare)
    runtime = await trusted.bootstrap()(object())
    with pytest.raises(bootstrap.GuardedApplicationBootstrapError):
        await runtime.wait_ready()
    assert runtime.phase == "retrieval-held" and runtime.ready is False
    assert (await runtime.observe_readiness())["ok"] is False
    health.assert_awaited_once()
    prepare.assert_not_called()
    sources.close.assert_not_awaited()
    await runtime.close()
    sources.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_full_rag_failure_closes_started_source_custodian_without_false_success(monkeypatch):
    from core import guarded_sources
    from services import rag_service
    sources = SimpleNamespace(start=AsyncMock(), close=AsyncMock())
    monkeypatch.setattr(guarded_sources, "install_guarded_sources", AsyncMock(return_value=sources))

    def failed(**kwargs):
        raise RuntimeError("fixture Chroma unavailable")

    monkeypatch.setattr(rag_service, "install_full_guarded_rag", failed)
    with pytest.raises(RuntimeError):
        await bootstrap.install_guarded_application(config())
    sources.start.assert_awaited_once()
    sources.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_source_start_failure_never_starts_retrieval_or_admits_jobs(monkeypatch):
    from core import guarded_sources
    from services import rag_service
    sources = SimpleNamespace(start=AsyncMock(side_effect=RuntimeError("fixture custody denied")), close=AsyncMock())
    monkeypatch.setattr(guarded_sources, "install_guarded_sources", AsyncMock(return_value=sources))
    prepare = AsyncMock(side_effect=AssertionError("must not prepare retrieval"))
    monkeypatch.setattr(rag_service, "install_full_guarded_rag", prepare)
    with pytest.raises(RuntimeError):
        await bootstrap.install_guarded_application(config())
    prepare.assert_not_called()
    sources.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_cancelled_bootstrap_retains_source_custody_until_physical_worker_drains(monkeypatch):
    from core import guarded_sources
    from services import rag_service
    prepared = object()
    retired = []
    monkeypatch.setattr(rag_service, "retire_full_guarded_rag", retired.append)
    entered, release = threading.Event(), threading.Event()
    sources = SimpleNamespace(start=AsyncMock(), close=AsyncMock())
    monkeypatch.setattr(guarded_sources, "install_guarded_sources", AsyncMock(return_value=sources))

    def prepare(**kwargs):
        entered.set()
        assert release.wait(2), "test did not release its physical worker"
        return prepared

    monkeypatch.setattr(rag_service, "install_full_guarded_rag", prepare)
    task = asyncio.create_task(bootstrap.install_guarded_application(config()))
    for _ in range(100):
        if entered.is_set():
            break
        await asyncio.sleep(0.005)
    assert entered.is_set()
    task.cancel()
    await asyncio.sleep(0.01)
    task.cancel()  # Repeated logical cancellation still cannot release custody.
    await asyncio.sleep(0.01)
    sources.close.assert_not_awaited()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert retired == [prepared]
    sources.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_phased_shutdown_and_repeated_cancellation_keep_source_custody_until_worker_exits(monkeypatch):
    from core import guarded_sources
    from services import rag_service
    prepared = object()
    retired = []
    monkeypatch.setattr(rag_service, "retire_full_guarded_rag", retired.append)
    entered, release = threading.Event(), threading.Event()
    sources = SimpleNamespace(start=AsyncMock(), close=AsyncMock())
    monkeypatch.setattr(guarded_sources, 'install_guarded_sources', AsyncMock(return_value=sources))
    trusted = config()
    monkeypatch.setattr(trusted.engine_client, 'local_embedding_health', AsyncMock(return_value={'loaded': True}))
    def prepare(**kwargs):
        entered.set()
        assert release.wait(2), 'test did not release its physical worker'
        return prepared
    monkeypatch.setattr(rag_service, 'install_full_guarded_rag', prepare)
    runtime = await trusted.bootstrap()(object())
    for _ in range(100):
        if entered.is_set():
            break
        await asyncio.sleep(0.005)
    assert entered.is_set()
    closing = asyncio.create_task(runtime.close())
    await asyncio.sleep(0.01)
    closing.cancel()
    await asyncio.sleep(0.01)
    closing.cancel()
    await asyncio.sleep(0.01)
    sources.close.assert_not_awaited()
    assert runtime.ready is False and runtime.phase == 'draining'
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await closing
    assert retired == [prepared]
    sources.close.assert_awaited_once()
    assert runtime.phase == 'closed' and runtime.ready is False


@pytest.mark.asyncio
async def test_retrieval_pool_drains_after_physical_probe_before_source_shutdown(monkeypatch):
    from services import rag_service
    events = []
    loop = asyncio.get_running_loop()
    thread = threading.get_ident()
    started = asyncio.Event()
    owner = object()

    def retire(installed):
        assert installed is owner and threading.get_ident() != thread
        events.append("pool")

    monkeypatch.setattr(rag_service, "retire_full_guarded_rag", retire)
    sources = SimpleNamespace(close=AsyncMock(side_effect=lambda: events.append("sources")))
    runtime = bootstrap.GuardedApplicationRuntime(sources=sources, rag=owner, profile="full-guarded-local")

    async def probe():
        started.set()
        await asyncio.sleep(0.02)
        events.append("probe")

    runtime._probe_worker = loop.create_task(probe())
    await started.wait()
    await asyncio.gather(runtime.close(), runtime.close())
    assert events == ["probe", "pool", "sources"]
    assert runtime.phase == "closed"


@pytest.mark.asyncio
async def test_pool_shutdown_failure_still_releases_sources_and_holds_admission(monkeypatch):
    from services import rag_service
    def fail(_owner):
        raise RuntimeError("fixture pool shutdown")

    monkeypatch.setattr(rag_service, "retire_full_guarded_rag", fail)
    sources = SimpleNamespace(close=AsyncMock())
    runtime = bootstrap.GuardedApplicationRuntime(sources=sources, rag=object(), profile="full-guarded-local")
    with pytest.raises(RuntimeError, match="pool shutdown"):
        await runtime.close()
    assert runtime.ready is False and runtime.phase == "draining"
    sources.close.assert_awaited_once()
