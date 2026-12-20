"""Trusted application assembly for the declared guarded source/RAG owners.

The operator entrypoint supplies a parsed frozen configuration. This owner does
not parse role manifests, select Python from environment/request fields, acquire
models, create alternative Mongo clients or hold reviewer signing credentials.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from functools import partial
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from core.engine_client import EngineClient, EngineUnavailableError
from skeleton.memory.local_embeddings import embedding_identity
from skeleton.persistence.source_writer_custody import SourceDeploymentBinding


class GuardedApplicationBootstrapError(RuntimeError):
    """A guarded application dependency could not be established."""


class EngineEmbeddingProxy:
    """Thin backend delegate; no local model/runtime is loaded here."""
    def __init__(self, engine_client: EngineClient):
        if not isinstance(engine_client, EngineClient):
            raise TypeError("Canonical authenticated EngineClient required")
        self._engine = engine_client

    def identity(self):
        return embedding_identity()

    def embed(self, texts):
        return self._engine.local_embeddings_sync(texts)

    def health(self):
        return self._engine.local_embedding_health_sync()


@dataclass(frozen=True, slots=True)
class GuardedBackendConfig:
    profile: str
    binding: SourceDeploymentBinding
    epoch_database: Any = field(repr=False)
    migration_authorizer: Any = field(repr=False)
    onboarding_authorizer: Any = field(repr=False)
    private_key: Ed25519PrivateKey = field(repr=False)
    authority_id: str
    engine_client: EngineClient = field(repr=False)
    chroma_host: str = "chroma"
    chroma_port: int = 8000
    chroma_ssl: bool = False

    def __post_init__(self):
        if (type(self.profile) is not str or self.profile not in ("guarded-local", "full-guarded-local")
                or type(self.binding) is not SourceDeploymentBinding
                or not isinstance(self.private_key, Ed25519PrivateKey)
                or not isinstance(self.engine_client, EngineClient)
                or not callable(self.migration_authorizer) or not callable(self.onboarding_authorizer)
                or type(self.authority_id) is not str or not self.authority_id.strip()
                or self.authority_id != self.authority_id.strip() or len(self.authority_id) > 128
                or type(self.chroma_port) is not int or not 1 <= self.chroma_port <= 65535
                or type(self.chroma_host) is not str or not self.chroma_host
                or type(self.chroma_ssl) is not bool):
            raise ValueError("Invalid trusted guarded backend configuration")

    def bootstrap(self):
        async def trusted_bootstrap(_app):
            return await install_guarded_application(self, source_first=True)
        return trusted_bootstrap


class GuardedApplicationRuntime:
    def __init__(self, *, sources, rag, profile="guarded-local"):
        self.sources, self.rag = sources, rag
        self.profile = profile
        self._closed = False
        self._draining = False
        self._retrieval_task = None
        self._retrieval_failure = None
        self._probe_worker = None
        self._close_task = None

    @property
    def source_ready(self):
        if self._closed or self._draining:
            return False
        custodian = getattr(self.sources, "custodian", None)
        task = getattr(custodian, "_task", None)
        return task is not None and not task.done() and getattr(custodian, "last_error_code", None) is None

    @property
    def ready(self):
        if self._close_task is not None or not self.source_ready or self._retrieval_failure is not None:
            return False
        return self.profile != "full-guarded-local" or self.rag is not None

    @property
    def phase(self):
        if self._closed:
            return "closed"
        if self._draining:
            return "draining"
        if self._retrieval_failure is not None:
            return "retrieval-held"
        if self.profile == "full-guarded-local" and self.rag is None:
            return "source-ready"
        return "ready" if self.ready else "source-held"

    async def wait_ready(self):
        if self._retrieval_task is not None:
            await asyncio.shield(self._retrieval_task)
        if self._retrieval_failure is not None:
            raise GuardedApplicationBootstrapError("Full local retrieval startup failed") from None
        return self

    async def observe_readiness(self):
        """Keep one actual probe alive across timeout; never queue probes."""
        base = {"ok": self.ready, "phase": self.phase, "profile": self.profile,
                "full_stack_qualified": False}
        if not base["ok"] or self.profile != "full-guarded-local":
            return base
        if self._probe_worker is None or self._probe_worker.done():
            self._probe_worker = asyncio.get_running_loop().run_in_executor(None, self.rag.get_stats)
        try:
            async with asyncio.timeout(2):
                observed = await asyncio.shield(self._probe_worker)
            base["ok"] = (observed.get("status") == "healthy" and observed.get("full_guarded") is True)
        except Exception:
            base["ok"] = False
        if not base["ok"]:
            base["phase"] = "dependency-held"
        return base

    async def close(self):
        # The server calls this only after HTTP/background source work drains.
        if self._closed:
            return
        self.begin_drain()
        if self._close_task is None:
            self._close_task = asyncio.create_task(self._close_owned(), name="guarded-application-drain")
        cancelled = False
        while not self._close_task.done():
            try:
                await asyncio.shield(self._close_task)
            except asyncio.CancelledError:
                cancelled = True
        self._close_task.result()
        if cancelled:
            raise asyncio.CancelledError

    def begin_drain(self):
        """Withhold admission before owned application work is drained."""
        self._draining = True

    async def _close_owned(self):
        if self._retrieval_task is not None and not self._retrieval_task.done():
            self._retrieval_task.cancel()
        if self._retrieval_task is not None:
            await asyncio.gather(self._retrieval_task, return_exceptions=True)
        if self._probe_worker is not None:
            await asyncio.gather(asyncio.shield(self._probe_worker), return_exceptions=True)
        try:
            if self.profile == "full-guarded-local" and self.rag is not None:
                from services.rag_service import retire_full_guarded_rag
                await asyncio.to_thread(retire_full_guarded_rag, self.rag)
        finally:
            await self.sources.close()
        self._closed = True


class GuardedApplicationAdmissionMiddleware:
    """Source-first boot exposes auth/diagnostics while product work is held."""
    def __init__(self, app, *, application):
        self.app, self.application = app, application

    async def __call__(self, scope, receive, send):
        runtime = getattr(self.application.state, "guarded_application_runtime", None)
        if (scope.get("type") == "websocket" and type(runtime) is GuardedApplicationRuntime
                and not runtime.ready):
            await send({"type": "websocket.close", "code": 1013})
            return
        if (scope.get("type") == "http" and type(runtime) is GuardedApplicationRuntime
                and not runtime.ready and scope.get("method") != "OPTIONS"):
            path = scope.get("path", "")
            permitted = path == "/" or any(path == prefix or path.startswith(prefix + "/")
                for prefix in ("/api/auth", "/api/health", "/_kube"))
            if not permitted:
                import json
                body = json.dumps({"error": "guarded_dependencies_unavailable", "phase": runtime.phase},
                                  separators=(",", ":")).encode()
                await send({"type": "http.response.start", "status": 503,
                    "headers": [(b"content-type", b"application/json"), (b"retry-after", b"2"),
                                (b"content-length", str(len(body)).encode())]})
                await send({"type": "http.response.body", "body": body})
                return
        await self.app(scope, receive, send)


async def _prepare_retrieval(runtime, prepare, **kwargs):
    # Shield the executor Future itself, so cancellation cannot turn a running
    # physical operation into an apparently completed/cancelled Task. Source
    # custody is retained through its actual completion, including repeated
    # caller cancellation; no inference/retrieval retry is performed.
    worker = asyncio.get_running_loop().run_in_executor(None, partial(prepare, **kwargs))
    cancelled = None
    while True:
        try:
            result = await asyncio.shield(worker)
            break
        except asyncio.CancelledError as exc:
            cancelled = exc
    # Even a cancelled caller must give the drain path the actual owner.
    # Keep it separate from the public memory alias until startup completes.
    runtime.rag = result
    if cancelled is not None:
        runtime.begin_drain()
        raise cancelled
    return result


async def _initialize_retrieval(config, runtime):
    from services.rag_service import install_full_guarded_rag
    rag = await _prepare_retrieval(runtime, install_full_guarded_rag,
        embedding_provider=EngineEmbeddingProxy(config.engine_client),
        chroma_host=config.chroma_host, chroma_port=config.chroma_port, chroma_ssl=config.chroma_ssl)
    from services import memory_engine
    memory_engine._rag = rag


async def _start_phased_retrieval(config, runtime):
    try:
        # Only pre-preparation service unavailability is retried. Identity,
        # authentication, shape or artifact mismatch is a terminal hold.
        async with asyncio.timeout(180):
            while True:
                try:
                    health = await config.engine_client.local_embedding_health()
                except EngineUnavailableError:
                    await asyncio.sleep(2)
                    continue
                if health["loaded"] is True:
                    break
                await asyncio.sleep(2)
        await _initialize_retrieval(config, runtime)
    except asyncio.CancelledError:
        raise
    except Exception:
        # No exception text, tokens, prompts or connection string is public.
        # A failed preparation never falls back to an imported mock service.
        runtime._retrieval_failure = "retrieval_startup_failed"


async def install_guarded_application(config: GuardedBackendConfig, *, source_first=False) -> GuardedApplicationRuntime:
    if type(config) is not GuardedBackendConfig:
        raise TypeError("Parsed frozen guarded backend configuration required")
    if type(source_first) is not bool:
        raise TypeError("Explicit trusted bootstrap phase required")
    if config.profile == "full-guarded-local":
        from services.rag_service import require_full_guarded_rag
        require_full_guarded_rag()
    from core.guarded_sources import install_guarded_sources
    sources = await install_guarded_sources(
        binding=config.binding, epoch_database=config.epoch_database,
        migration_authorizer=config.migration_authorizer, onboarding_authorizer=config.onboarding_authorizer,
        private_key=config.private_key, authority_id=config.authority_id)
    runtime = GuardedApplicationRuntime(sources=sources, rag=None, profile=config.profile)
    try:
        await sources.start()
        if config.profile == "full-guarded-local":
            if source_first:
                runtime._retrieval_task = asyncio.create_task(_start_phased_retrieval(config, runtime),
                    name="guarded-full-retrieval-startup")
            else:
                await _initialize_retrieval(config, runtime)
        return runtime
    except BaseException:
        # No application job has been admitted at this early startup boundary.
        await runtime.close()
        raise
