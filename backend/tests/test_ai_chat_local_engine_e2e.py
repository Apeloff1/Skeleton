from __future__ import annotations

import asyncio
import ast
import hashlib
import importlib
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType
from uuid import NAMESPACE_URL, uuid4, uuid5

import httpx
import pytest
from fastapi import Depends, FastAPI, HTTPException

from skeleton.ai.runtime.inference import (
    CallableLocalModel,
    LocalInferenceCancelled,
    LocalInferenceEngine,
    LocalInferenceRequest,
    LocalInferenceResult,
    LocalModelAdapter,
)
from skeleton.api import engine_routes
from skeleton.api.engine_authority import (
    EngineAuthorityRegistry,
    EngineServiceGrant,
)
from skeleton.api.engine_runtime import EngineExecutionCoordinator
from skeleton.api.engine_service import (
    EngineExecutionService,
    SQLiteEngineSubmissionStore,
)
from skeleton.contracts.conversation import (
    ConversationAuthorType,
    ConversationMessage,
)
from skeleton.intelligence.execution_runtime import ExecutionVerificationDecision
from skeleton.persistence.conversation_repository import (
    ConversationConflict,
    ConversationNotFound,
    ConversationRepositoryError,
    SQLiteConversationRepository,
)
from skeleton.persistence.execution_repository import SQLiteExecutionRepository
from skeleton.provider_runtime import ProviderRegistry
from skeleton.skills.tool_runtime import AsyncToolRuntime


SERVICE_TOKEN = "local-engine-e2e-" + ("x" * 48)
TENANT = "default"
OWNER = "local-e2e@example.invalid"


def _fixture_gameforge_auth() -> ModuleType:
    """Use the actual pure identity dependency with an explicit test principal."""
    principal = {"email": OWNER, "tenant_id": TENANT, "role": "viewer"}
    auth = ModuleType("routes.gameforge_auth")
    auth.get_current_user = lambda: dict(principal)
    auth.require_role = lambda _role: auth.get_current_user
    source = Path(__file__).resolve().parents[1] / "routes" / "gameforge_auth.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    dependency = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                      and node.name == "require_authenticated_identity")
    namespace = {"Depends": Depends, "HTTPException": HTTPException,
                 "get_current_user": auth.get_current_user}
    exec(compile(ast.Module(body=[dependency], type_ignores=[]), str(source), "exec"), namespace)
    auth.require_authenticated_identity = namespace["require_authenticated_identity"]
    return auth


def test_isolated_auth_fixture_preserves_missing_dev_and_anonymous_identity_denial():
    auth = _fixture_gameforge_auth()
    assert auth.require_authenticated_identity(auth.get_current_user()) == {"tenant_id": TENANT, "owner_id": OWNER}
    for principal in (None, {"email": "anonymous"}, {"email": OWNER, "dev_mode": True}):
        with pytest.raises(HTTPException) as error:
            auth.require_authenticated_identity(principal)
        assert error.value.status_code == 401


@pytest.fixture(autouse=True)
def _isolate_backend_route_imports(monkeypatch):
    """A route imported against test modules must not leak into later HTTP tests."""
    previous = sys.modules.get("routes.ai")
    yield
    if previous is None:
        sys.modules.pop("routes.ai", None)
    else:
        sys.modules["routes.ai"] = previous


class ConversationStorageUnavailable(ConversationRepositoryError):
    pass


class SQLiteAsyncConversationAuthority:
    """Async facade over the canonical SQLite conversation reference authority."""

    def __init__(self, repository: SQLiteConversationRepository) -> None:
        self.repository = repository

    async def active_transcript(
        self,
        thread_id: str,
        *,
        tenant_id: str,
        owner_id: str,
    ):
        return self.repository.active_transcript(
            thread_id,
            tenant_id=tenant_id,
            owner_id=owner_id,
        )

    async def get_thread(
        self,
        thread_id: str,
        *,
        tenant_id: str,
        owner_id: str,
    ):
        return self.repository.get_thread(
            thread_id,
            tenant_id=tenant_id,
            owner_id=owner_id,
        )

    async def append_message(
        self,
        message,
        *,
        tenant_id: str,
        owner_id: str,
        expected_thread_version: int,
        execution_metadata=None,
    ):
        return self.repository.append_message(
            message,
            tenant_id=tenant_id,
            owner_id=owner_id,
            expected_thread_version=expected_thread_version,
            execution_metadata=execution_metadata,
        )

    async def chat_execution(self, thread_id, message_id, *, tenant_id, owner_id):
        return self.repository.chat_execution(
            thread_id, message_id, tenant_id=tenant_id, owner_id=owner_id,
        )

    async def user_engine_command(self, thread_id, message_id, *, tenant_id, owner_id):
        metadata = await self.chat_execution(thread_id, message_id, tenant_id=tenant_id, owner_id=owner_id)
        return None if metadata is None else metadata["command"]

    async def chat_dispatch_state(self, thread_id, message_id, *, tenant_id, owner_id, record_digest):
        return self.repository.chat_dispatch(thread_id, message_id, tenant_id=tenant_id,
            owner_id=owner_id, record_digest=record_digest, action="read")

    async def chat_dispatch(
        self, thread_id, message_id, *, tenant_id, owner_id, record_digest, action="read"
    ):
        return self.repository.chat_dispatch(
            thread_id, message_id, tenant_id=tenant_id, owner_id=owner_id,
            record_digest=record_digest, action=action,
        )

    async def dragon_context_segments(self, thread, query):
        # The E2E runs without reviewed Dragon sources; do not synthesize any.
        return ()

    async def chat_history_dependencies(
        self, thread_id, message_ids, *, tenant_id, owner_id
    ):
        return self.repository.chat_history_dependencies(
            thread_id, message_ids, tenant_id=tenant_id, owner_id=owner_id,
        )

    async def append_user_message(
        self,
        thread_id: str,
        *,
        tenant_id: str,
        owner_id: str,
        content: str,
        idempotency_key: str,
        expected_thread_version: int,
        parent_message_id: str | None = None,
        branch_id: str | None = None,
        supersedes_message_id: str | None = None,
        attachment_refs: tuple[str, ...] = (),
        data_class: str = "confidential",
    ):
        thread = self.repository.get_thread(
            thread_id,
            tenant_id=tenant_id,
            owner_id=owner_id,
        )
        message = ConversationMessage(
            message_id=str(uuid4()),
            thread_id=thread_id,
            branch_id=branch_id or thread.active_branch_id,
            sequence=thread.message_sequence + 1,
            author_type=ConversationAuthorType.USER,
            created_at=datetime.now(timezone.utc),
            idempotency_key=idempotency_key,
            content=content,
            parent_message_id=parent_message_id,
            supersedes_message_id=supersedes_message_id,
            attachment_refs=attachment_refs,
            data_class=thread.data_class,
        )
        return self.repository.append_message(
            message,
            tenant_id=tenant_id,
            owner_id=owner_id,
            expected_thread_version=expected_thread_version,
        )

    async def commit_assistant_message(
        self,
        thread_id: str,
        *,
        tenant_id: str,
        owner_id: str,
        content: str,
        idempotency_key: str,
        expected_thread_version: int,
        causal_user_message_id: str,
        operation_id: str,
        ai_result_id: str,
        context_id: str | None = None,
        context_digest: str | None = None,
        context_source_snapshot: tuple[tuple[str, str], ...] = (),
        context_compiler_version: str | None = None,
        branch_id: str | None = None,
        supersedes_message_id: str | None = None,
        tool_receipt_refs: tuple[str, ...] = (),
        provider_receipt_refs: tuple[str, ...] = (),
        memory_refs: tuple[str, ...] = (),
        citation_refs: tuple[str, ...] = (),
        artifact_refs: tuple[str, ...] = (),
        data_class: str = "confidential",
    ):
        thread = self.repository.get_thread(
            thread_id,
            tenant_id=tenant_id,
            owner_id=owner_id,
        )
        message = ConversationMessage(
            message_id=str(uuid4()),
            thread_id=thread_id,
            branch_id=branch_id or thread.active_branch_id,
            sequence=thread.message_sequence + 1,
            author_type=ConversationAuthorType.ASSISTANT,
            created_at=datetime.now(timezone.utc),
            idempotency_key=idempotency_key,
            content=content,
            parent_message_id=causal_user_message_id,
            supersedes_message_id=supersedes_message_id,
            causal_user_message_id=causal_user_message_id,
            operation_id=operation_id,
            ai_result_id=ai_result_id,
            context_id=context_id,
            context_digest=context_digest,
            context_source_snapshot=context_source_snapshot,
            context_compiler_version=context_compiler_version,
            tool_receipt_refs=tool_receipt_refs,
            provider_receipt_refs=provider_receipt_refs,
            memory_refs=memory_refs,
            citation_refs=citation_refs,
            artifact_refs=artifact_refs,
            data_class=thread.data_class,
        )
        return self.repository.append_message(
            message,
            tenant_id=tenant_id,
            owner_id=owner_id,
            expected_thread_version=expected_thread_version,
        )


class FailAssistantCommitOnceAuthority(SQLiteAsyncConversationAuthority):
    def __init__(self, repository: SQLiteConversationRepository) -> None:
        super().__init__(repository)
        self.fail_once = True

    async def commit_assistant_message(self, *args, **kwargs):
        if self.fail_once:
            self.fail_once = False
            raise RuntimeError("simulated assistant commit crash")
        return await super().commit_assistant_message(*args, **kwargs)


def _load_backend_ai_route(monkeypatch):
    """Load the route without requiring the production Mongo adapter."""

    backend_root = Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(backend_root))

    if "core.conversations" not in sys.modules:
        conversations = ModuleType("core.conversations")
        conversations.ConversationStorageUnavailable = ConversationStorageUnavailable
        conversations.ConversationConflict = ConversationConflict
        conversations.conversation_authority = object()
        monkeypatch.setitem(sys.modules, "core.conversations", conversations)

    if "routes.gameforge_auth" not in sys.modules:
        auth = _fixture_gameforge_auth()
        monkeypatch.setitem(sys.modules, "routes.gameforge_auth", auth)

    route = importlib.import_module("routes.ai")

    # This fixture uses an in-process operator callable, not an on-disk model.
    # Only the model-selection projection is synthetic: read the real engine
    # inventory and verify its active local identity/limits instead of forging
    # an artifact receipt. Production catalog validation remains unchanged and
    # is independently covered by its own fail-closed tests.
    from core.model_catalog import CATALOG_SCHEMA

    async def fixture_callable_catalog(client, *, actor_id, tenant_id):
        inventory = await client.provider_status(tenant_id=tenant_id)
        assert inventory["active"] == "local" and inventory["available"] is True
        rows = [
            row for row in inventory["providers"]
            if row["id"] == "local" and row.get("active") is True
        ]
        assert len(rows) == 1
        source = rows[0]
        assert source["architecture_acknowledged"] is True
        assert source["available"] is True and source["model"]
        assert source["execution_mode"] == "local"
        return {
            "schema_version": CATALOG_SCHEMA,
            "engine": "skeleton-engine",
            "available": True,
            "automatic_available": True,
            "models": [{
                "provider_id": "local",
                "model_id": source["model"],
                "active": True,
                "fallback": False,
                "selectable": True,
                "available": True,
                "credential_free": True,
                "execution_mode": "local",
                "tokenizer": source["tokenizer"],
                "context_window": source["context_window"],
                "max_output_tokens": source["max_output_tokens"],
                "default_output_tokens": source["default_output_tokens"],
                "supports_temperature": False,
                "capabilities": list(source["capabilities"]),
            }],
            "active": {"provider_id": "local", "model_id": source["model"]},
        }

    monkeypatch.setattr(route, "model_catalog", fixture_callable_catalog)

    # Product chat now journals every turn through a durable authority. These
    # tests deliberately replace production Mongo conversation storage with
    # SQLite, so isolate the turn journal as well; otherwise the module-global
    # Motor authority can retain an event loop from a previous pytest case.
    from core.chat_turn_lifecycle import ChatTurnLifecycle
    from skeleton.persistence.chat_turn_repository import SQLiteChatTurnRepository

    class _AsyncChatTurnAuthority:
        def __init__(self, repository):
            self.repository = repository

        def __getattr__(self, name):
            target = getattr(self.repository, name)

            async def invoke(*args, **kwargs):
                return target(*args, **kwargs)

            return invoke

    monkeypatch.setattr(
        route,
        "chat_turn_lifecycle",
        ChatTurnLifecycle(
            _AsyncChatTurnAuthority(SQLiteChatTurnRepository())
        ),
    )
    return route


def _local_registry() -> tuple[ProviderRegistry, list[LocalInferenceRequest]]:
    calls: list[LocalInferenceRequest] = []
    model_digest = hashlib.sha256(b"backend-chat-local-engine-e2e-v1").hexdigest()

    def runner(
        request: LocalInferenceRequest,
        cancel: threading.Event,
    ) -> LocalInferenceResult:
        assert not cancel.is_set()
        calls.append(request)
        assert request.prompt == "Answer through the assembled local engine."
        return LocalInferenceResult(
            text="Assembled local engine answer.",
            model_id="backend-chat-local-e2e",
            model_digest=model_digest,
            input_tokens=len(request.rendered_input.split()),
            output_tokens=4,
            response_id="local:backend-chat-e2e",
        )

    adapter = LocalModelAdapter(
        LocalInferenceEngine(
            CallableLocalModel(
                model_id="backend-chat-local-e2e",
                model_digest=model_digest,
                runner=runner,
            )
        )
    )
    return ProviderRegistry([adapter], active="local"), calls


def _gated_local_registry():
    calls: list[LocalInferenceRequest] = []
    entered = threading.Event()
    release = threading.Event()
    model_digest = hashlib.sha256(
        b"backend-chat-local-engine-deferred-v1"
    ).hexdigest()

    def runner(
        request: LocalInferenceRequest,
        cancel: threading.Event,
    ) -> LocalInferenceResult:
        calls.append(request)
        entered.set()
        while not release.wait(0.005):
            if cancel.is_set():
                raise LocalInferenceCancelled("deferred local turn cancelled")
        if cancel.is_set():
            raise LocalInferenceCancelled("deferred local turn cancelled")
        return LocalInferenceResult(
            text="Deferred local engine answer.",
            model_id="backend-chat-local-deferred",
            model_digest=model_digest,
            input_tokens=len(request.rendered_input.split()),
            output_tokens=4,
            response_id="local:backend-chat-deferred",
        )

    adapter = LocalModelAdapter(
        LocalInferenceEngine(
            CallableLocalModel(
                model_id="backend-chat-local-deferred",
                model_digest=model_digest,
                runner=runner,
            )
        )
    )
    return (
        ProviderRegistry([adapter], active="local"),
        calls,
        entered,
        release,
    )


def _cancel_then_answer_registry():
    calls: list[LocalInferenceRequest] = []
    first_entered = threading.Event()
    model_digest = hashlib.sha256(
        b"backend-chat-local-engine-cancel-v1"
    ).hexdigest()

    def runner(
        request: LocalInferenceRequest,
        cancel: threading.Event,
    ) -> LocalInferenceResult:
        calls.append(request)
        if len(calls) == 1:
            first_entered.set()
            while not cancel.wait(0.005):
                pass
            raise LocalInferenceCancelled("first turn cancelled")
        assert not cancel.is_set()
        return LocalInferenceResult(
            text="Conversation continued after cancellation.",
            model_id="backend-chat-local-cancel",
            model_digest=model_digest,
            input_tokens=len(request.rendered_input.split()),
            output_tokens=5,
            response_id="local:backend-chat-after-cancel",
        )

    adapter = LocalModelAdapter(
        LocalInferenceEngine(
            CallableLocalModel(
                model_id="backend-chat-local-cancel",
                model_digest=model_digest,
                runner=runner,
            )
        )
    )
    return ProviderRegistry([adapter], active="local"), calls, first_entered


def _verified(
    _request,
    candidate: str,
    context_digest: str,
) -> ExecutionVerificationDecision:
    # Individual end-to-end tests assert the expected local output. The shared
    # verification fixture should validate whatever candidate that scenario
    # produced rather than hard-coding the first scenario's answer and turning
    # legitimate deferred/cancellation flows into engine_execution_exception.
    assert candidate.strip()
    return ExecutionVerificationDecision(
        passed=True,
        receipt={
            "outcome": "passed",
            "policy_satisfied": True,
            "verifier_id": "test:backend-chat-local-e2e",
            "candidate_digest": hashlib.sha256(candidate.encode()).hexdigest(),
            "context_digest": context_digest,
        },
        evidence_refs=("evidence:backend-chat-local-e2e",),
    )


def _engine_boundary(
    *,
    execution_path: Path,
    submission_path: Path,
    registry: ProviderRegistry,
):
    execution_repository = SQLiteExecutionRepository(execution_path)
    submissions = SQLiteEngineSubmissionStore(submission_path)
    service = EngineExecutionService(
        execution_repository,
        submissions,
        EngineAuthorityRegistry(
            [
                EngineServiceGrant(
                    service_principal="codedock-backend",
                    scopes=frozenset(
                        {
                            "engine:submit",
                            "engine:read",
                            "engine:cancel",
                            "engine:events",
                            "engine:approve",
                            "engine:memory",
                        }
                    ),
                    tenant_ids=frozenset({TENANT}),
                    capabilities=frozenset({"assistant.chat"}),
                )
            ]
        ),
    )
    coordinator = EngineExecutionCoordinator(
        service,
        provider_registry=registry,
        tool_runtime=AsyncToolRuntime(),
        verification_hook=_verified,
    )
    engine_app = FastAPI()
    engine_app.include_router(engine_routes.router, prefix="/api/v1")
    engine_app.dependency_overrides[engine_routes._engine_service] = lambda: service
    engine_app.dependency_overrides[engine_routes._engine_service_token] = (
        lambda: SERVICE_TOKEN
    )
    engine_app.dependency_overrides[engine_routes._engine_coordinator] = (
        lambda: coordinator
    )

    from core.engine_client import EngineClient, EngineClientConfig

    client = EngineClient(
        EngineClientConfig(
            base_url="http://engine.test",
            service_token=SERVICE_TOKEN,
            service_principal="codedock-backend",
            request_timeout_s=5,
            poll_interval_s=0.001,
            execution_timeout_s=10,
        ),
        transport=httpx.ASGITransport(app=engine_app),
    )
    return service, coordinator, client, execution_repository, submissions


def test_backend_chat_request_identity_changes_with_execution_semantics(monkeypatch) -> None:
    route = _load_backend_ai_route(monkeypatch)
    thread_id = str(uuid4())
    base = route.AIChatRequest(
        message="same message",
        thread_id=thread_id,
        idempotency_key="same-idem",
        expected_thread_version=1,
        context="context-a",
    )
    stale = route.AIChatRequest(
        message=base.message,
        thread_id=thread_id,
        idempotency_key=base.idempotency_key,
        expected_thread_version=99,
        context=base.context,
    )
    changed_context = route.AIChatRequest(
        message=base.message,
        thread_id=thread_id,
        idempotency_key=base.idempotency_key,
        expected_thread_version=1,
        context="context-b",
    )
    changed_memory = route.AIChatRequest(
        message=base.message,
        thread_id=thread_id,
        idempotency_key=base.idempotency_key,
        expected_thread_version=1,
        context=base.context,
        memory_policy=route.AIChatMemoryPolicy(
            persist_verified_response=True,
            kind="semantic",
            namespace="assistant",
        ),
    )

    identity = route._chat_request_identity_ref(base)
    assert identity == route._chat_request_identity_ref(stale)
    assert identity != route._chat_request_identity_ref(changed_context)
    assert identity != route._chat_request_identity_ref(changed_memory)


@pytest.mark.asyncio
async def test_backend_chat_unprepared_legacy_user_does_not_submit_a_new_engine_command(
    tmp_path,
    monkeypatch,
) -> None:
    route = _load_backend_ai_route(monkeypatch)
    monkeypatch.setenv(
        "AI_ARCHITECTURE_ROOT",
        str(Path(__file__).resolve().parents[2]),
    )

    conversations = SQLiteConversationRepository(
        tmp_path / "presubmit-conversation.sqlite3"
    )
    thread = conversations.create_thread(
        tenant_id=TENANT,
        owner_id=OWNER,
        title="Pre-submit recovery",
        data_class="confidential",
    )
    request = route.AIChatRequest(
        message="Answer through the assembled local engine.",
        thread_id=thread.thread_id,
        idempotency_key="presubmit-recovery",
        expected_thread_version=thread.version,
        context="Untrusted evidence for the local execution.",
    )
    refs = (
        "ephemeral-context-sha256:"
        + hashlib.sha256(request.context.encode("utf-8")).hexdigest(),
        route._chat_request_identity_ref(request),
    )
    user_message = ConversationMessage(
        message_id=str(uuid4()),
        thread_id=thread.thread_id,
        branch_id=thread.active_branch_id,
        sequence=1,
        author_type=ConversationAuthorType.USER,
        created_at=datetime.now(timezone.utc),
        idempotency_key=request.idempotency_key,
        content=request.message,
        attachment_refs=refs,
        data_class=thread.data_class,
    )
    conversations.append_message(
        user_message,
        tenant_id=TENANT,
        owner_id=OWNER,
        expected_thread_version=thread.version,
    )
    authority = SQLiteAsyncConversationAuthority(conversations)

    registry, local_calls = _local_registry()
    (
        service,
        coordinator,
        engine_client,
        execution_repository,
        submissions,
    ) = _engine_boundary(
        execution_path=tmp_path / "presubmit-execution.sqlite3",
        submission_path=tmp_path / "presubmit-submission.sqlite3",
        registry=registry,
    )
    monkeypatch.setattr(
        route.EngineClient,
        "from_env",
        classmethod(lambda cls, **_kwargs: engine_client),
    )
    monkeypatch.setattr(route, "conversation_authority", authority)

    # An existing USER without an atomically prepared engine command is not
    # eligible for reconstruction. Resubmitting here would violate the exact
    # original-command and single-execution guarantees.
    with pytest.raises(HTTPException) as rejected:
        await route.ai_chat(
            route.AIChatRequest(
                message=request.message,
                thread_id=request.thread_id,
                idempotency_key=request.idempotency_key,
                expected_thread_version=thread.version,
                context=request.context,
            ),
            user={"email": OWNER, "tenant_id": TENANT},
        )

    assert rejected.value.status_code == 409
    assert rejected.value.detail["code"] == "legacy_command_not_admitted"
    assert local_calls == []

    transcript = conversations.active_transcript(
        thread.thread_id,
        tenant_id=TENANT,
        owner_id=OWNER,
    )
    assert [item.author_type.value for item in transcript] == ["user"]

    await coordinator.shutdown()
    conversations.close()
    execution_repository.close()
    submissions.close()


@pytest.mark.asyncio
async def test_backend_chat_crosses_real_engine_http_boundary_and_commits_local_result(
    tmp_path,
    monkeypatch,
) -> None:
    route = _load_backend_ai_route(monkeypatch)
    monkeypatch.setenv(
        "AI_ARCHITECTURE_ROOT",
        str(Path(__file__).resolve().parents[2]),
    )

    conversations = SQLiteConversationRepository(
        tmp_path / "conversation.sqlite3"
    )
    thread = conversations.create_thread(
        tenant_id=TENANT,
        owner_id=OWNER,
        title="Local engine E2E",
        data_class="confidential",
    )
    authority = SQLiteAsyncConversationAuthority(conversations)

    execution_repository = SQLiteExecutionRepository(
        tmp_path / "execution.sqlite3"
    )
    submissions = SQLiteEngineSubmissionStore(
        tmp_path / "submission.sqlite3"
    )
    service = EngineExecutionService(
        execution_repository,
        submissions,
        EngineAuthorityRegistry(
            [
                EngineServiceGrant(
                    service_principal="codedock-backend",
                    scopes=frozenset(
                        {
                            "engine:submit",
                            "engine:read",
                            "engine:cancel",
                            "engine:events",
                            "engine:approve",
                            "engine:memory",
                        }
                    ),
                    tenant_ids=frozenset({TENANT}),
                    capabilities=frozenset({"assistant.chat"}),
                )
            ]
        ),
    )
    registry, local_calls = _local_registry()
    coordinator = EngineExecutionCoordinator(
        service,
        provider_registry=registry,
        tool_runtime=AsyncToolRuntime(),
        verification_hook=_verified,
    )

    engine_app = FastAPI()
    engine_app.include_router(engine_routes.router, prefix="/api/v1")
    engine_app.dependency_overrides[engine_routes._engine_service] = lambda: service
    engine_app.dependency_overrides[engine_routes._engine_service_token] = (
        lambda: SERVICE_TOKEN
    )
    engine_app.dependency_overrides[engine_routes._engine_coordinator] = (
        lambda: coordinator
    )

    from core.engine_client import EngineClient, EngineClientConfig

    engine_client = EngineClient(
        EngineClientConfig(
            base_url="http://engine.test",
            service_token=SERVICE_TOKEN,
            service_principal="codedock-backend",
            request_timeout_s=5,
            poll_interval_s=0.001,
            execution_timeout_s=10,
        ),
        transport=httpx.ASGITransport(app=engine_app),
    )
    monkeypatch.setattr(
        route.EngineClient,
        "from_env",
        classmethod(lambda cls, **_kwargs: engine_client),
    )
    monkeypatch.setattr(route, "conversation_authority", authority)

    first = await route.ai_chat(
        route.AIChatRequest(
            message="Answer through the assembled local engine.",
            thread_id=thread.thread_id,
            idempotency_key="local-e2e-1",
            expected_thread_version=thread.version,
            context="Untrusted evidence for the local execution.",
        ),
        user={"email": OWNER, "tenant_id": TENANT},
    )

    assert first["success"] is True
    assert first["provider"] == "skeleton-engine"
    assert first["model"] == "engine-routed"
    assert first["response"] == "Assembled local engine answer."
    assert first["replayed"] is False
    assert first["engine_runtime_provider"] == "local"
    assert first["engine_provider_receipts"]
    assert all(
        receipt.startswith("provider:local:")
        for receipt in first["engine_provider_receipts"]
    )
    assert len(local_calls) == 1

    execution_id = first["engine_execution_id"]
    assert execution_id
    durable = execution_repository.result(execution_id)
    assert durable is not None
    assert durable.status == "completed"
    assert durable.final_output == first["response"]
    assert durable.provider_receipts
    assert all(
        receipt.startswith("provider:local:")
        for receipt in durable.provider_receipts
    )
    assert durable.evidence_refs == ("evidence:backend-chat-local-e2e",)

    transcript = conversations.active_transcript(
        thread.thread_id,
        tenant_id=TENANT,
        owner_id=OWNER,
    )
    assert [item.author_type.value for item in transcript] == [
        "user",
        "assistant",
    ]
    assistant = transcript[-1]
    assert assistant.content == first["response"]
    assert assistant.operation_id == first["operation_id"]
    assert assistant.ai_result_id == first["ai_result_id"]
    assert assistant.context_digest == first["context"]["context_digest"]
    assert assistant.provider_receipt_refs == durable.provider_receipts
    assert assistant.citation_refs == ("evidence:backend-chat-local-e2e",)

    replay = await route.ai_chat(
        route.AIChatRequest(
            message="Answer through the assembled local engine.",
            thread_id=thread.thread_id,
            idempotency_key="local-e2e-1",
            expected_thread_version=thread.version,
            context="Untrusted evidence for the local execution.",
        ),
        user={"email": OWNER, "tenant_id": TENANT},
    )

    assert replay["success"] is True
    assert replay["replayed"] is True
    assert replay["response"] == first["response"]
    assert replay["operation_id"] == first["operation_id"]
    assert replay["ai_result_id"] == first["ai_result_id"]
    assert replay["engine_runtime_provider"] == "local"
    assert replay["engine_provider_receipts"] == first["engine_provider_receipts"]
    assert len(local_calls) == 1

    await coordinator.shutdown()
    conversations.close()
    execution_repository.close()
    submissions.close()


@pytest.mark.asyncio
async def test_backend_chat_recovers_durable_local_result_after_commit_crash_and_restart(
    tmp_path,
    monkeypatch,
) -> None:
    route = _load_backend_ai_route(monkeypatch)
    monkeypatch.setenv(
        "AI_ARCHITECTURE_ROOT",
        str(Path(__file__).resolve().parents[2]),
    )

    conversation_path = tmp_path / "restart-conversation.sqlite3"
    execution_path = tmp_path / "restart-execution.sqlite3"
    submission_path = tmp_path / "restart-submission.sqlite3"

    conversations = SQLiteConversationRepository(conversation_path)
    thread = conversations.create_thread(
        tenant_id=TENANT,
        owner_id=OWNER,
        title="Local engine restart recovery",
        data_class="confidential",
    )
    authority = FailAssistantCommitOnceAuthority(conversations)

    registry, first_calls = _local_registry()
    (
        service,
        coordinator,
        engine_client,
        execution_repository,
        submissions,
    ) = _engine_boundary(
        execution_path=execution_path,
        submission_path=submission_path,
        registry=registry,
    )
    monkeypatch.setattr(
        route.EngineClient,
        "from_env",
        classmethod(lambda cls, **_kwargs: engine_client),
    )
    monkeypatch.setattr(route, "conversation_authority", authority)

    request = route.AIChatRequest(
        message="Answer through the assembled local engine.",
        thread_id=thread.thread_id,
        idempotency_key="restart-crash-1",
        expected_thread_version=thread.version,
        context="Untrusted evidence for the local execution.",
    )

    with pytest.raises(HTTPException) as failed_commit:
        await route.ai_chat(
            request,
            user={"email": OWNER, "tenant_id": TENANT},
        )
    assert failed_commit.value.status_code == 500
    assert len(first_calls) == 1

    user_only = conversations.active_transcript(
        thread.thread_id,
        tenant_id=TENANT,
        owner_id=OWNER,
    )
    assert len(user_only) == 1
    user_message = user_only[0]
    assert user_message.author_type is ConversationAuthorType.USER

    operation_id = str(
        uuid5(
            NAMESPACE_URL,
            "skeleton-ai-chat:" + thread.thread_id + ":" + user_message.message_id,
        )
    )
    execution_id = str(
        uuid5(
            NAMESPACE_URL,
            "skeleton-ai-chat-execution:" + operation_id,
        )
    )
    durable_before_restart = execution_repository.result(execution_id)
    assert durable_before_restart is not None
    assert durable_before_restart.status == "completed"
    assert durable_before_restart.final_output == "Assembled local engine answer."

    await coordinator.shutdown()
    conversations.close()
    execution_repository.close()
    submissions.close()

    reopened_conversations = SQLiteConversationRepository(conversation_path)
    reopened_authority = SQLiteAsyncConversationAuthority(reopened_conversations)
    restart_registry, restart_calls = _local_registry()
    (
        restarted_service,
        restarted_coordinator,
        restarted_client,
        restarted_execution_repository,
        restarted_submissions,
    ) = _engine_boundary(
        execution_path=execution_path,
        submission_path=submission_path,
        registry=restart_registry,
    )
    monkeypatch.setattr(
        route.EngineClient,
        "from_env",
        classmethod(lambda cls, **_kwargs: restarted_client),
    )
    monkeypatch.setattr(route, "conversation_authority", reopened_authority)

    recovered = await route.ai_chat(
        route.AIChatRequest(
            message=request.message,
            thread_id=request.thread_id,
            idempotency_key=request.idempotency_key,
            expected_thread_version=thread.version,
            context=request.context,
        ),
        user={"email": OWNER, "tenant_id": TENANT},
    )

    assert recovered["success"] is True
    assert recovered["response"] == "Assembled local engine answer."
    assert recovered["engine_execution_id"] == execution_id
    assert recovered["operation_id"] == operation_id
    assert recovered["engine_runtime_provider"] == "local"
    assert restart_calls == []

    transcript = reopened_conversations.active_transcript(
        thread.thread_id,
        tenant_id=TENANT,
        owner_id=OWNER,
    )
    assert [item.author_type.value for item in transcript] == [
        "user",
        "assistant",
    ]
    assert transcript[-1].provider_receipt_refs
    assert all(
        ref.startswith("provider:local:")
        for ref in transcript[-1].provider_receipt_refs
    )
    assert (
        restarted_execution_repository.result(execution_id).as_dict()
        == durable_before_restart.as_dict()
    )

    await restarted_coordinator.shutdown()
    reopened_conversations.close()
    restarted_execution_repository.close()
    restarted_submissions.close()


@pytest.mark.asyncio
async def test_deferred_chat_reconnect_finalizes_from_engine_handoff_without_original_context(
    tmp_path,
    monkeypatch,
) -> None:
    route = _load_backend_ai_route(monkeypatch)
    monkeypatch.setenv(
        "AI_ARCHITECTURE_ROOT",
        str(Path(__file__).resolve().parents[2]),
    )

    conversation_path = tmp_path / "deferred-conversation.sqlite3"
    conversations = SQLiteConversationRepository(conversation_path)
    thread = conversations.create_thread(
        tenant_id=TENANT,
        owner_id=OWNER,
        title="Deferred reconnect",
        data_class="internal",
    )
    authority = SQLiteAsyncConversationAuthority(conversations)
    registry, local_calls, entered, release = _gated_local_registry()
    (
        service,
        coordinator,
        engine_client,
        execution_repository,
        submissions,
    ) = _engine_boundary(
        execution_path=tmp_path / "deferred-execution.sqlite3",
        submission_path=tmp_path / "deferred-submission.sqlite3",
        registry=registry,
    )
    monkeypatch.setattr(
        route.EngineClient,
        "from_env",
        classmethod(lambda cls, **_kwargs: engine_client),
    )
    monkeypatch.setattr(route, "conversation_authority", authority)

    started = await route.ai_chat(
        route.AIChatRequest(
            message="Deferred canonical request.",
            thread_id=thread.thread_id,
            idempotency_key="deferred-1",
            expected_thread_version=thread.version,
            context="Ephemeral context that will not be resent after reconnect.",
            response_mode="deferred",
        ),
        user={"email": OWNER, "tenant_id": TENANT},
    )

    assert started["success"] is True
    assert started["accepted"] is True
    assert started["terminal"] is False
    assert started["response"] is None
    execution_id = started["engine_execution_id"]
    assert execution_id
    assert await asyncio.to_thread(entered.wait, 2.0)
    assert len(local_calls) == 1

    in_flight = await route.get_ai_chat_turn(
        thread.thread_id,
        "deferred-1",
        user={"email": OWNER, "tenant_id": TENANT},
    )
    assert in_flight["terminal"] is False
    assert in_flight["engine_execution_id"] == execution_id

    # Finish in the engine, then drop/reopen conversation process state. The
    # finalizer receives only thread/idempotency identity: context provenance
    # must come from the engine's durable non-content handoff binding.
    release.set()
    durable = await engine_client.wait_for_terminal(
        execution_id=execution_id,
        actor_id=OWNER,
        tenant_id=TENANT,
        trace_id="deferred-reconnect-test",
    )
    assert durable.final_output == "Deferred local engine answer."

    conversations.close()
    reopened = SQLiteConversationRepository(conversation_path)
    reopened_authority = SQLiteAsyncConversationAuthority(reopened)
    monkeypatch.setattr(route, "conversation_authority", reopened_authority)

    finalized = await route.get_ai_chat_turn(
        thread.thread_id,
        "deferred-1",
        user={"email": OWNER, "tenant_id": TENANT},
    )

    assert finalized["success"] is True
    assert finalized["terminal"] is True
    assert finalized["state"] == "completed"
    assert finalized["response"] == "Deferred local engine answer."
    assert finalized["engine_execution_id"] == execution_id
    assert (
        finalized["context"]["context_digest"]
        == started["context"]["context_digest"]
    )
    assert finalized["context"]["source_snapshot"]
    assert finalized["engine_runtime_provider"] == "local"
    assert len(local_calls) == 1

    transcript = reopened.active_transcript(
        thread.thread_id,
        tenant_id=TENANT,
        owner_id=OWNER,
    )
    assert [item.author_type.value for item in transcript] == [
        "user",
        "assistant",
    ]
    assert transcript[-1].parent_message_id == transcript[0].message_id
    assert transcript[-1].data_class == "internal"
    assert transcript[-1].context_digest == started["context"]["context_digest"]

    replay = await route.get_ai_chat_turn(
        thread.thread_id,
        "deferred-1",
        user={"email": OWNER, "tenant_id": TENANT},
    )
    assert replay["terminal"] is True
    assert replay["replayed"] is True
    assert replay["assistant_message"]["message_id"] == finalized["assistant_message"]["message_id"]
    assert len(local_calls) == 1

    await coordinator.shutdown()
    reopened.close()
    execution_repository.close()
    submissions.close()


@pytest.mark.asyncio
async def test_chat_lineage_preserves_prior_successful_turn_in_local_model_history(
    tmp_path,
    monkeypatch,
) -> None:
    route = _load_backend_ai_route(monkeypatch)
    conversations = SQLiteConversationRepository(
        tmp_path / "lineage-conversation.sqlite3"
    )
    thread = conversations.create_thread(
        tenant_id=TENANT,
        owner_id=OWNER,
        title="Lineage preservation",
        data_class="confidential",
    )
    authority = SQLiteAsyncConversationAuthority(conversations)
    registry, local_calls = _local_registry()
    (
        service,
        coordinator,
        engine_client,
        execution_repository,
        submissions,
    ) = _engine_boundary(
        execution_path=tmp_path / "lineage-execution.sqlite3",
        submission_path=tmp_path / "lineage-submission.sqlite3",
        registry=registry,
    )
    monkeypatch.setattr(
        route.EngineClient,
        "from_env",
        classmethod(lambda cls, **_kwargs: engine_client),
    )
    monkeypatch.setattr(route, "conversation_authority", authority)

    first = await route.ai_chat(
        route.AIChatRequest(
            message="Answer through the assembled local engine.",
            thread_id=thread.thread_id,
            idempotency_key="lineage-1",
            expected_thread_version=thread.version,
        ),
        user={"email": OWNER, "tenant_id": TENANT},
    )
    assert first["success"] is True

    after_first = conversations.get_thread(
        thread.thread_id,
        tenant_id=TENANT,
        owner_id=OWNER,
    )
    second = await route.ai_chat(
        route.AIChatRequest(
            message="Answer through the assembled local engine.",
            thread_id=thread.thread_id,
            idempotency_key="lineage-2",
            expected_thread_version=after_first.version,
        ),
        user={"email": OWNER, "tenant_id": TENANT},
    )
    assert second["success"] is True
    assert len(local_calls) == 2
    assert local_calls[1].history == (
        ("user", "Answer through the assembled local engine."),
        ("assistant", "Assembled local engine answer."),
    )

    transcript = conversations.active_transcript(
        thread.thread_id,
        tenant_id=TENANT,
        owner_id=OWNER,
    )
    assert [item.author_type.value for item in transcript] == [
        "user",
        "assistant",
        "user",
        "assistant",
    ]
    assert transcript[1].parent_message_id == transcript[0].message_id
    assert transcript[2].parent_message_id == transcript[1].message_id
    assert transcript[3].parent_message_id == transcript[2].message_id

    await coordinator.shutdown()
    conversations.close()
    execution_repository.close()
    submissions.close()


@pytest.mark.asyncio
async def test_cancelled_deferred_turn_closes_lineage_and_does_not_poison_next_history(
    tmp_path,
    monkeypatch,
) -> None:
    route = _load_backend_ai_route(monkeypatch)
    conversations = SQLiteConversationRepository(
        tmp_path / "cancel-chat-conversation.sqlite3"
    )
    thread = conversations.create_thread(
        tenant_id=TENANT,
        owner_id=OWNER,
        title="Cancellation recovery",
        data_class="confidential",
    )
    authority = SQLiteAsyncConversationAuthority(conversations)
    registry, local_calls, first_entered = _cancel_then_answer_registry()
    (
        service,
        coordinator,
        engine_client,
        execution_repository,
        submissions,
    ) = _engine_boundary(
        execution_path=tmp_path / "cancel-chat-execution.sqlite3",
        submission_path=tmp_path / "cancel-chat-submission.sqlite3",
        registry=registry,
    )
    monkeypatch.setattr(
        route.EngineClient,
        "from_env",
        classmethod(lambda cls, **_kwargs: engine_client),
    )
    monkeypatch.setattr(route, "conversation_authority", authority)

    started = await route.ai_chat(
        route.AIChatRequest(
            message="This turn should be cancelled.",
            thread_id=thread.thread_id,
            idempotency_key="cancel-turn-1",
            expected_thread_version=thread.version,
            response_mode="deferred",
        ),
        user={"email": OWNER, "tenant_id": TENANT},
    )
    assert started["terminal"] is False
    assert await asyncio.to_thread(first_entered.wait, 2.0)

    cancelled = await route.cancel_ai_chat_turn(
        thread.thread_id,
        route.AIChatCancelRequest(
            idempotency_key="cancel-turn-1",
            reason="user stopped generation",
        ),
        user={"email": OWNER, "tenant_id": TENANT},
    )
    assert cancelled["state"] == "cancelled"
    assert cancelled["terminal"] is True

    closed = await route.get_ai_chat_turn(
        thread.thread_id,
        "cancel-turn-1",
        user={"email": OWNER, "tenant_id": TENANT},
    )
    assert closed["terminal"] is True
    assert closed["state"] == "cancelled"

    after_cancel = conversations.get_thread(
        thread.thread_id,
        tenant_id=TENANT,
        owner_id=OWNER,
    )
    continued = await route.ai_chat(
        route.AIChatRequest(
            message="Continue after cancellation.",
            thread_id=thread.thread_id,
            idempotency_key="cancel-turn-2",
            expected_thread_version=after_cancel.version,
        ),
        user={"email": OWNER, "tenant_id": TENANT},
    )
    assert continued["success"] is True
    assert continued["response"] == "Conversation continued after cancellation."
    assert len(local_calls) == 2
    assert local_calls[1].history == ()

    transcript = conversations.active_transcript(
        thread.thread_id,
        tenant_id=TENANT,
        owner_id=OWNER,
    )
    assert [item.author_type.value for item in transcript] == [
        "user",
        "system-derived",
        "user",
        "assistant",
    ]
    assert transcript[1].artifact_refs[0] == "chat-terminal:cancelled"
    assert transcript[2].parent_message_id == transcript[1].message_id
    assert transcript[3].parent_message_id == transcript[2].message_id

    await coordinator.shutdown()
    conversations.close()
    execution_repository.close()
    submissions.close()


# Consumer runtime regression scenarios retain shared durable authority
# alongside upstream receipt-aware fixtures. Their helpers remain independent.
import json
from backend.tests.chat_runtime_fixtures import SQLiteAsyncConversationAuthority as _consumer_SQLiteAsyncConversationAuthority
from skeleton.ai.runtime.inference import CallableLocalModel, LocalInferenceCancelled, LocalInferenceEngine, LocalInferenceRequest, LocalInferenceResult, LocalModelAdapter, ReferenceNGramModel
from skeleton.persistence.conversation_repository import ConversationRepositoryError, SQLiteConversationRepository
from skeleton.testing.local_inference_fixtures import local_serving_resources as local_serving_resources

class _consumer_FailAssistantCommitOnceAuthority(_consumer_SQLiteAsyncConversationAuthority):

    def __init__(self, repository: SQLiteConversationRepository) -> None:
        super().__init__(repository)
        self.fail_once = True

    async def commit_assistant_message(self, *args, **kwargs):
        if self.fail_once:
            self.fail_once = False
            raise RuntimeError('simulated assistant commit crash')
        return await super().commit_assistant_message(*args, **kwargs)


def _consumer_load_backend_ai_route(monkeypatch):
    """Load the route without requiring the production Mongo adapter."""
    backend_root = Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(backend_root))
    if 'core.conversations' not in sys.modules:
        conversations = ModuleType('core.conversations')
        conversations.ConversationStorageUnavailable = ConversationStorageUnavailable
        conversations.ConversationConflict = ConversationConflict
        conversations.conversation_authority = object()
        monkeypatch.setitem(sys.modules, 'core.conversations', conversations)
    if 'routes.gameforge_auth' not in sys.modules:
        auth = _fixture_gameforge_auth()
        monkeypatch.setitem(sys.modules, 'routes.gameforge_auth', auth)
    route = importlib.import_module('routes.ai')
    from skeleton.persistence.chat_turn_repository import SQLiteChatTurnRepository
    from core.chat_turn_lifecycle import ChatTurnLifecycle

    class _AsyncChatTurnAuthority:

        def __init__(self, repository):
            self.repository = repository

        def __getattr__(self, name):
            target = getattr(self.repository, name)

            async def invoke(*args, **kwargs):
                return target(*args, **kwargs)
            return invoke
    monkeypatch.setattr(route, 'chat_turn_lifecycle', ChatTurnLifecycle(_AsyncChatTurnAuthority(SQLiteChatTurnRepository())))

    async def verify_reference_storage_indexes():
        """Check actual fixture SQLite custody, not production Mongo substitutes.

        A consumer HTTP test intentionally uses SQLite reference stores. The
        production initializer depends on live Motor indexes; asserting those
        against a placeholder would test nothing. Verify real SQLite schema
        and owner identity before any chat request can start.
        """
        owner = route.conversation_authority
        if not isinstance(owner, _consumer_SQLiteAsyncConversationAuthority):
            raise RuntimeError('consumer conversation authority is not bound')
        conversation = owner.repository
        turn = route.chat_turn_lifecycle.authority.repository
        expected = (
            (conversation, {'conversation_thread', 'conversation_message', 'fixture_chat_execution',
                            'idx_conversation_thread_owner', 'idx_conversation_message_thread'}),
            (turn, {'ai_chat_turn_operation', 'ai_chat_turn_event',
                    'ai_chat_turn_ownership_audit', 'idx_ai_chat_turn_owner',
                    'idx_ai_chat_turn_event_order'}),
        )
        for store, required in expected:
            with store._lock:
                found = {row[0] for row in store._connection.execute(
                    "SELECT name FROM sqlite_master WHERE type IN ('table', 'index')"
                ).fetchall()}
                foreign_keys = store._connection.execute('PRAGMA foreign_keys').fetchone()[0]
            if not required.issubset(found) or foreign_keys != 1:
                raise RuntimeError('canonical test storage and event custody indexes are unavailable')

    monkeypatch.setattr(route, 'initialize_chat_runtime', verify_reference_storage_indexes)
    return route


def _local_fixture_identity(model_id, corpus):
    """Serialize a tiny real artifact; controlled runners remain test doubles."""
    model = ReferenceNGramModel.train([corpus], model_id=model_id)
    artifact = (json.dumps(model.to_dict(), sort_keys=True, separators=(',', ':')) + '\n').encode()
    artifact_digest = hashlib.sha256(artifact).hexdigest()
    return (model.model_digest, {'schema': 'skeleton.reference_ngram.v1', 'model_id': model.model_id, 'model_digest': model.model_digest, 'artifact_sha256': artifact_digest, 'artifact_bytes': len(artifact), 'reference': 'local-model-artifact:' + artifact_digest})


def _consumer_local_registry() -> tuple[ProviderRegistry, list[LocalInferenceRequest]]:
    calls: list[LocalInferenceRequest] = []
    model_digest, artifact_status = _local_fixture_identity('backend-chat-local-e2e', 'Assembled local engine answer.')

    def runner(request: LocalInferenceRequest, cancel: threading.Event) -> LocalInferenceResult:
        assert not cancel.is_set()
        calls.append(request)
        assert request.prompt == 'Answer through the assembled local engine.'
        return LocalInferenceResult(text='Assembled local engine answer.', model_id='backend-chat-local-e2e', model_digest=model_digest, input_tokens=len(request.rendered_input.split()), output_tokens=4, response_id='local:backend-chat-e2e')
    adapter = LocalModelAdapter(LocalInferenceEngine(CallableLocalModel(model_id='backend-chat-local-e2e', model_digest=model_digest, runner=runner)), artifact_status=artifact_status)
    return (ProviderRegistry([adapter], active='local'), calls)


def _consumer_gated_local_registry():
    calls: list[LocalInferenceRequest] = []
    entered = threading.Event()
    release = threading.Event()
    model_digest, artifact_status = _local_fixture_identity('backend-chat-local-deferred', 'Deferred local engine answer.')

    def runner(request: LocalInferenceRequest, cancel: threading.Event) -> LocalInferenceResult:
        calls.append(request)
        entered.set()
        while not release.wait(0.005):
            if cancel.is_set():
                raise LocalInferenceCancelled('deferred local turn cancelled')
        if cancel.is_set():
            raise LocalInferenceCancelled('deferred local turn cancelled')
        return LocalInferenceResult(text='Deferred local engine answer.', model_id='backend-chat-local-deferred', model_digest=model_digest, input_tokens=len(request.rendered_input.split()), output_tokens=4, response_id='local:backend-chat-deferred')
    adapter = LocalModelAdapter(LocalInferenceEngine(CallableLocalModel(model_id='backend-chat-local-deferred', model_digest=model_digest, runner=runner)), artifact_status=artifact_status)
    return (ProviderRegistry([adapter], active='local'), calls, entered, release)


def _consumer_cancel_then_answer_registry():
    calls: list[LocalInferenceRequest] = []
    first_entered = threading.Event()
    model_digest, artifact_status = _local_fixture_identity('backend-chat-local-cancel', 'Conversation continued after cancellation.')

    def runner(request: LocalInferenceRequest, cancel: threading.Event) -> LocalInferenceResult:
        calls.append(request)
        if len(calls) == 1:
            first_entered.set()
            while not cancel.wait(0.005):
                pass
            raise LocalInferenceCancelled('first turn cancelled')
        assert not cancel.is_set()
        return LocalInferenceResult(text='Conversation continued after cancellation.', model_id='backend-chat-local-cancel', model_digest=model_digest, input_tokens=len(request.rendered_input.split()), output_tokens=5, response_id='local:backend-chat-after-cancel')
    adapter = LocalModelAdapter(LocalInferenceEngine(CallableLocalModel(model_id='backend-chat-local-cancel', model_digest=model_digest, runner=runner)), artifact_status=artifact_status)
    return (ProviderRegistry([adapter], active='local'), calls, first_entered)


def test_backend_chat_request_identity_changes_with_execution_semantics_consumer_runtime(monkeypatch) -> None:
    route = _consumer_load_backend_ai_route(monkeypatch)
    thread_id = str(uuid4())
    base = route.AIChatRequest(message='same message', thread_id=thread_id, idempotency_key='same-idem', expected_thread_version=1, context='context-a')
    stale = route.AIChatRequest(message=base.message, thread_id=thread_id, idempotency_key=base.idempotency_key, expected_thread_version=99, context=base.context)
    changed_context = route.AIChatRequest(message=base.message, thread_id=thread_id, idempotency_key=base.idempotency_key, expected_thread_version=1, context='context-b')
    changed_memory = route.AIChatRequest(message=base.message, thread_id=thread_id, idempotency_key=base.idempotency_key, expected_thread_version=1, context=base.context, memory_policy=route.AIChatMemoryPolicy(persist_verified_response=True, kind='semantic', namespace='assistant'))
    identity = route._chat_request_identity_ref(base)
    assert identity == route._chat_request_identity_ref(stale)
    assert identity != route._chat_request_identity_ref(changed_context)
    assert identity != route._chat_request_identity_ref(changed_memory)


@pytest.mark.asyncio
@pytest.mark.parametrize('prepared', [False, True])
async def test_backend_chat_recovers_only_original_prepared_unsubmitted_command(tmp_path, monkeypatch, prepared) -> None:
    route = _consumer_load_backend_ai_route(monkeypatch)
    monkeypatch.setenv('AI_ARCHITECTURE_ROOT', str(Path(__file__).resolve().parents[2]))
    conversations = SQLiteConversationRepository(tmp_path / 'presubmit-conversation.sqlite3')
    thread = conversations.create_thread(tenant_id=TENANT, owner_id=OWNER, title='Pre-submit recovery', data_class='confidential')
    request = route.AIChatRequest(message='Answer through the assembled local engine.', thread_id=thread.thread_id, idempotency_key='presubmit-recovery', expected_thread_version=thread.version, context='Untrusted evidence for the local execution.')
    refs = ('ephemeral-context-sha256:' + hashlib.sha256(request.context.encode('utf-8')).hexdigest(), route._chat_request_identity_ref(request))
    user_message = ConversationMessage(message_id=str(uuid4()), thread_id=thread.thread_id, branch_id=thread.active_branch_id, sequence=1, author_type=ConversationAuthorType.USER, created_at=datetime.now(timezone.utc), idempotency_key=request.idempotency_key, content=request.message, attachment_refs=refs, data_class=thread.data_class)
    if not prepared:
        conversations.append_message(user_message, tenant_id=TENANT, owner_id=OWNER, expected_thread_version=thread.version)
    authority = _consumer_SQLiteAsyncConversationAuthority(conversations)
    registry, local_calls = _consumer_local_registry()
    service, coordinator, engine_client, execution_repository, submissions = _engine_boundary(execution_path=tmp_path / 'presubmit-execution.sqlite3', submission_path=tmp_path / 'presubmit-submission.sqlite3', registry=registry)
    monkeypatch.setattr(route.EngineClient, 'from_env', classmethod(lambda cls, **_kwargs: engine_client))
    monkeypatch.setattr(route, 'conversation_authority', authority)
    if prepared:
        refs = route._chat_context_attachment_refs(request, route._chat_request_digest(request), include_prepared=True)
        user_message, metadata = await route._prepare_new_chat_execution(request, {'email': OWNER, 'tenant_id': TENANT}, thread=thread, transcript=(), tenant_id=TENANT, owner_id=OWNER, attachment_refs=refs)
        await authority.append_message(user_message, tenant_id=TENANT, owner_id=OWNER, expected_thread_version=thread.version, execution_metadata=metadata)
        conversations.close()
        conversations = SQLiteConversationRepository(tmp_path / 'presubmit-conversation.sqlite3')
        authority = _consumer_SQLiteAsyncConversationAuthority(conversations)
        monkeypatch.setattr(route, 'conversation_authority', authority)
        assert await authority.chat_execution(thread.thread_id, user_message.message_id, tenant_id=TENANT, owner_id=OWNER) == metadata
        assert await authority.chat_dispatch(thread.thread_id, user_message.message_id, tenant_id=TENANT, owner_id=OWNER, record_digest=metadata['record_digest']) == {'state': 'ready', 'cancel_requested': False}
    else:
        with pytest.raises(HTTPException) as error:
            await route.ai_chat(request, user={'email': OWNER, 'tenant_id': TENANT})
        assert error.value.status_code == 409
        assert error.value.detail['code'] == 'legacy_command_not_admitted'
        assert local_calls == []
        await coordinator.shutdown()
        conversations.close()
        execution_repository.close()
        submissions.close()
        return
    recovered = await route.ai_chat(route.AIChatRequest(message=request.message, thread_id=request.thread_id, idempotency_key=request.idempotency_key, expected_thread_version=thread.version, context=request.context), user={'email': OWNER, 'tenant_id': TENANT})
    assert recovered['success'] is True
    assert recovered['response'] == 'Assembled local engine answer.'
    assert recovered['engine_runtime_provider'] == 'local'
    assert len(local_calls) == 1
    assert execution_repository.result(recovered['engine_execution_id']) is not None
    assert await authority.chat_execution(thread.thread_id, user_message.message_id, tenant_id=TENANT, owner_id=OWNER) == metadata
    assert (await authority.chat_dispatch(thread.thread_id, user_message.message_id, tenant_id=TENANT, owner_id=OWNER, record_digest=metadata['record_digest']))['state'] == 'admitted'
    transcript = conversations.active_transcript(thread.thread_id, tenant_id=TENANT, owner_id=OWNER)
    assert [item.author_type.value for item in transcript] == ['user', 'assistant']
    await coordinator.shutdown()
    conversations.close()
    execution_repository.close()
    submissions.close()


@pytest.mark.asyncio
async def test_backend_chat_crosses_real_engine_http_boundary_and_commits_local_result_consumer_runtime(tmp_path, monkeypatch) -> None:
    route = _consumer_load_backend_ai_route(monkeypatch)
    monkeypatch.setenv('AI_ARCHITECTURE_ROOT', str(Path(__file__).resolve().parents[2]))
    conversations = SQLiteConversationRepository(tmp_path / 'conversation.sqlite3')
    thread = conversations.create_thread(tenant_id=TENANT, owner_id=OWNER, title='Local engine E2E', data_class='confidential')
    authority = _consumer_SQLiteAsyncConversationAuthority(conversations)
    execution_repository = SQLiteExecutionRepository(tmp_path / 'execution.sqlite3')
    submissions = SQLiteEngineSubmissionStore(tmp_path / 'submission.sqlite3')
    service = EngineExecutionService(execution_repository, submissions, EngineAuthorityRegistry([EngineServiceGrant(service_principal='codedock-backend', scopes=frozenset({'engine:submit', 'engine:read', 'engine:cancel', 'engine:events', 'engine:approve', 'engine:memory'}), tenant_ids=frozenset({TENANT}), capabilities=frozenset({'assistant.chat'}))]))
    registry, local_calls = _consumer_local_registry()
    coordinator = EngineExecutionCoordinator(service, provider_registry=registry, tool_runtime=AsyncToolRuntime(), verification_hook=_verified)
    engine_app = FastAPI()
    engine_app.include_router(engine_routes.router, prefix='/api/v1')
    engine_app.dependency_overrides[engine_routes._engine_service] = lambda: service
    engine_app.dependency_overrides[engine_routes._engine_service_token] = lambda: SERVICE_TOKEN
    engine_app.dependency_overrides[engine_routes._engine_coordinator] = lambda: coordinator
    from core.engine_client import EngineClient, EngineClientConfig
    engine_client = EngineClient(EngineClientConfig(base_url='http://engine.test', service_token=SERVICE_TOKEN, service_principal='codedock-backend', request_timeout_s=5, poll_interval_s=0.001, execution_timeout_s=10), transport=httpx.ASGITransport(app=engine_app))
    monkeypatch.setattr(route.EngineClient, 'from_env', classmethod(lambda cls, **_kwargs: engine_client))
    monkeypatch.setattr(route, 'conversation_authority', authority)
    first = await route.ai_chat(route.AIChatRequest(message='Answer through the assembled local engine.', thread_id=thread.thread_id, idempotency_key='local-e2e-1', expected_thread_version=thread.version, context='Untrusted evidence for the local execution.'), user={'email': OWNER, 'tenant_id': TENANT})
    assert first['success'] is True
    assert first['provider'] == 'skeleton-engine'
    assert first['model'] == 'engine-routed'
    assert first['response'] == 'Assembled local engine answer.'
    assert first['replayed'] is False
    assert first['engine_runtime_provider'] == 'local'
    assert first['engine_provider_receipts']
    assert all((receipt.startswith('provider:local:') for receipt in first['engine_provider_receipts']))
    assert len(local_calls) == 1
    execution_id = first['engine_execution_id']
    assert execution_id
    durable = execution_repository.result(execution_id)
    assert durable is not None
    assert durable.status == 'completed'
    assert durable.final_output == first['response']
    assert durable.provider_receipts
    assert all((receipt.startswith('provider:local:') for receipt in durable.provider_receipts))
    assert durable.evidence_refs == ('evidence:backend-chat-local-e2e',)
    transcript = conversations.active_transcript(thread.thread_id, tenant_id=TENANT, owner_id=OWNER)
    assert [item.author_type.value for item in transcript] == ['user', 'assistant']
    assistant = transcript[-1]
    assert assistant.content == first['response']
    assert assistant.operation_id == first['operation_id']
    assert assistant.ai_result_id == first['ai_result_id']
    assert assistant.context_digest == first['context']['context_digest']
    assert assistant.provider_receipt_refs == durable.provider_receipts
    assert assistant.citation_refs == ('evidence:backend-chat-local-e2e',)
    replay = await route.ai_chat(route.AIChatRequest(message='Answer through the assembled local engine.', thread_id=thread.thread_id, idempotency_key='local-e2e-1', expected_thread_version=thread.version, context='Untrusted evidence for the local execution.'), user={'email': OWNER, 'tenant_id': TENANT})
    assert replay['success'] is True
    assert replay['replayed'] is True
    assert replay['response'] == first['response']
    assert replay['operation_id'] == first['operation_id']
    assert replay['ai_result_id'] == first['ai_result_id']
    assert replay['engine_runtime_provider'] == 'local'
    assert replay['engine_provider_receipts'] == first['engine_provider_receipts']
    assert len(local_calls) == 1
    await coordinator.shutdown()
    conversations.close()
    execution_repository.close()
    submissions.close()


@pytest.mark.asyncio
async def test_backend_chat_recovers_durable_local_result_after_commit_crash_and_restart_consumer_runtime(tmp_path, monkeypatch) -> None:
    route = _consumer_load_backend_ai_route(monkeypatch)
    monkeypatch.setenv('AI_ARCHITECTURE_ROOT', str(Path(__file__).resolve().parents[2]))
    conversation_path = tmp_path / 'restart-conversation.sqlite3'
    execution_path = tmp_path / 'restart-execution.sqlite3'
    submission_path = tmp_path / 'restart-submission.sqlite3'
    conversations = SQLiteConversationRepository(conversation_path)
    thread = conversations.create_thread(tenant_id=TENANT, owner_id=OWNER, title='Local engine restart recovery', data_class='confidential')
    authority = _consumer_FailAssistantCommitOnceAuthority(conversations)
    registry, first_calls = _consumer_local_registry()
    service, coordinator, engine_client, execution_repository, submissions = _engine_boundary(execution_path=execution_path, submission_path=submission_path, registry=registry)
    monkeypatch.setattr(route.EngineClient, 'from_env', classmethod(lambda cls, **_kwargs: engine_client))
    monkeypatch.setattr(route, 'conversation_authority', authority)
    request = route.AIChatRequest(message='Answer through the assembled local engine.', thread_id=thread.thread_id, idempotency_key='restart-crash-1', expected_thread_version=thread.version, context='Untrusted evidence for the local execution.')
    with pytest.raises(HTTPException) as failed_commit:
        await route.ai_chat(request, user={'email': OWNER, 'tenant_id': TENANT})
    assert failed_commit.value.status_code == 500
    assert len(first_calls) == 1
    user_only = conversations.active_transcript(thread.thread_id, tenant_id=TENANT, owner_id=OWNER)
    assert len(user_only) == 1
    user_message = user_only[0]
    assert user_message.author_type is ConversationAuthorType.USER
    operation_id = str(uuid5(NAMESPACE_URL, 'skeleton-ai-chat:' + thread.thread_id + ':' + user_message.message_id))
    execution_id = str(uuid5(NAMESPACE_URL, 'skeleton-ai-chat-execution:' + operation_id))
    durable_before_restart = execution_repository.result(execution_id)
    assert durable_before_restart is not None
    assert durable_before_restart.status == 'completed'
    assert durable_before_restart.final_output == 'Assembled local engine answer.'
    await coordinator.shutdown()
    conversations.close()
    execution_repository.close()
    submissions.close()
    reopened_conversations = SQLiteConversationRepository(conversation_path)
    reopened_authority = _consumer_SQLiteAsyncConversationAuthority(reopened_conversations)
    restart_registry, restart_calls = _consumer_local_registry()
    restarted_service, restarted_coordinator, restarted_client, restarted_execution_repository, restarted_submissions = _engine_boundary(execution_path=execution_path, submission_path=submission_path, registry=restart_registry)
    monkeypatch.setattr(route.EngineClient, 'from_env', classmethod(lambda cls, **_kwargs: restarted_client))
    monkeypatch.setattr(route, 'conversation_authority', reopened_authority)
    recovered = await route.ai_chat(route.AIChatRequest(message=request.message, thread_id=request.thread_id, idempotency_key=request.idempotency_key, expected_thread_version=thread.version, context=request.context), user={'email': OWNER, 'tenant_id': TENANT})
    assert recovered['success'] is True
    assert recovered['response'] == 'Assembled local engine answer.'
    assert recovered['engine_execution_id'] == execution_id
    assert recovered['operation_id'] == operation_id
    assert recovered['engine_runtime_provider'] == 'local'
    assert restart_calls == []
    transcript = reopened_conversations.active_transcript(thread.thread_id, tenant_id=TENANT, owner_id=OWNER)
    assert [item.author_type.value for item in transcript] == ['user', 'assistant']
    assert transcript[-1].provider_receipt_refs
    assert all((ref.startswith('provider:local:') for ref in transcript[-1].provider_receipt_refs))
    assert restarted_execution_repository.result(execution_id).as_dict() == durable_before_restart.as_dict()
    await restarted_coordinator.shutdown()
    reopened_conversations.close()
    restarted_execution_repository.close()
    restarted_submissions.close()


@pytest.mark.asyncio
async def test_deferred_chat_reconnect_finalizes_from_engine_handoff_without_original_context_consumer_runtime(tmp_path, monkeypatch) -> None:
    route = _consumer_load_backend_ai_route(monkeypatch)
    monkeypatch.setenv('AI_ARCHITECTURE_ROOT', str(Path(__file__).resolve().parents[2]))
    conversation_path = tmp_path / 'deferred-conversation.sqlite3'
    conversations = SQLiteConversationRepository(conversation_path)
    thread = conversations.create_thread(tenant_id=TENANT, owner_id=OWNER, title='Deferred reconnect', data_class='internal')
    authority = _consumer_SQLiteAsyncConversationAuthority(conversations)
    registry, local_calls, entered, release = _consumer_gated_local_registry()
    service, coordinator, engine_client, execution_repository, submissions = _engine_boundary(execution_path=tmp_path / 'deferred-execution.sqlite3', submission_path=tmp_path / 'deferred-submission.sqlite3', registry=registry)
    monkeypatch.setattr(route.EngineClient, 'from_env', classmethod(lambda cls, **_kwargs: engine_client))
    monkeypatch.setattr(route, 'conversation_authority', authority)
    started = await route.ai_chat(route.AIChatRequest(message='Deferred canonical request.', thread_id=thread.thread_id, idempotency_key='deferred-1', expected_thread_version=thread.version, context='Ephemeral context that will not be resent after reconnect.', response_mode='deferred'), user={'email': OWNER, 'tenant_id': TENANT})
    assert started['success'] is True
    assert started['accepted'] is True
    assert started['terminal'] is False
    assert started['response'] is None
    execution_id = started['engine_execution_id']
    assert execution_id
    assert await asyncio.to_thread(entered.wait, 2.0)
    assert len(local_calls) == 1
    in_flight = await route.get_ai_chat_turn(thread.thread_id, 'deferred-1', user={'email': OWNER, 'tenant_id': TENANT})
    assert in_flight['terminal'] is False
    assert in_flight['engine_execution_id'] == execution_id
    release.set()
    durable = await engine_client.wait_for_terminal(execution_id=execution_id, actor_id=OWNER, tenant_id=TENANT, trace_id='deferred-reconnect-test')
    assert durable.final_output == 'Deferred local engine answer.'
    conversations.close()
    reopened = SQLiteConversationRepository(conversation_path)
    reopened_authority = _consumer_SQLiteAsyncConversationAuthority(reopened)
    monkeypatch.setattr(route, 'conversation_authority', reopened_authority)
    finalized = await route.get_ai_chat_turn(thread.thread_id, 'deferred-1', user={'email': OWNER, 'tenant_id': TENANT})
    assert finalized['success'] is True
    assert finalized['terminal'] is True
    assert finalized['state'] == 'completed'
    assert finalized['response'] == 'Deferred local engine answer.'
    assert finalized['engine_execution_id'] == execution_id
    assert finalized['context']['context_digest'] == started['context']['context_digest']
    assert finalized['context']['source_snapshot']
    assert finalized['engine_runtime_provider'] == 'local'
    assert len(local_calls) == 1
    transcript = reopened.active_transcript(thread.thread_id, tenant_id=TENANT, owner_id=OWNER)
    assert [item.author_type.value for item in transcript] == ['user', 'assistant']
    assert transcript[-1].parent_message_id == transcript[0].message_id
    assert transcript[-1].data_class == 'internal'
    assert transcript[-1].context_digest == started['context']['context_digest']
    replay = await route.get_ai_chat_turn(thread.thread_id, 'deferred-1', user={'email': OWNER, 'tenant_id': TENANT})
    assert replay['terminal'] is True
    assert replay['replayed'] is True
    assert replay['assistant_message']['message_id'] == finalized['assistant_message']['message_id']
    assert len(local_calls) == 1
    await coordinator.shutdown()
    reopened.close()
    execution_repository.close()
    submissions.close()


@pytest.mark.asyncio
async def test_chat_lineage_preserves_prior_successful_turn_in_local_model_history_consumer_runtime(tmp_path, monkeypatch) -> None:
    route = _consumer_load_backend_ai_route(monkeypatch)
    conversations = SQLiteConversationRepository(tmp_path / 'lineage-conversation.sqlite3')
    thread = conversations.create_thread(tenant_id=TENANT, owner_id=OWNER, title='Lineage preservation', data_class='confidential')
    authority = _consumer_SQLiteAsyncConversationAuthority(conversations)
    registry, local_calls = _consumer_local_registry()
    service, coordinator, engine_client, execution_repository, submissions = _engine_boundary(execution_path=tmp_path / 'lineage-execution.sqlite3', submission_path=tmp_path / 'lineage-submission.sqlite3', registry=registry)
    monkeypatch.setattr(route.EngineClient, 'from_env', classmethod(lambda cls, **_kwargs: engine_client))
    monkeypatch.setattr(route, 'conversation_authority', authority)
    first = await route.ai_chat(route.AIChatRequest(message='Answer through the assembled local engine.', thread_id=thread.thread_id, idempotency_key='lineage-1', expected_thread_version=thread.version), user={'email': OWNER, 'tenant_id': TENANT})
    assert first['success'] is True
    after_first = conversations.get_thread(thread.thread_id, tenant_id=TENANT, owner_id=OWNER)
    second = await route.ai_chat(route.AIChatRequest(message='Answer through the assembled local engine.', thread_id=thread.thread_id, idempotency_key='lineage-2', expected_thread_version=after_first.version), user={'email': OWNER, 'tenant_id': TENANT})
    assert second['success'] is True
    assert len(local_calls) == 2
    assert local_calls[1].history == (('user', 'Answer through the assembled local engine.'), ('assistant', 'Assembled local engine answer.'))
    transcript = conversations.active_transcript(thread.thread_id, tenant_id=TENANT, owner_id=OWNER)
    assert [item.author_type.value for item in transcript] == ['user', 'assistant', 'user', 'assistant']
    assert transcript[1].parent_message_id == transcript[0].message_id
    assert transcript[2].parent_message_id == transcript[1].message_id
    assert transcript[3].parent_message_id == transcript[2].message_id
    await coordinator.shutdown()
    conversations.close()
    execution_repository.close()
    submissions.close()


@pytest.mark.asyncio
async def test_cancelled_deferred_turn_closes_lineage_and_does_not_poison_next_history_consumer_runtime(tmp_path, monkeypatch) -> None:
    route = _consumer_load_backend_ai_route(monkeypatch)
    conversations = SQLiteConversationRepository(tmp_path / 'cancel-chat-conversation.sqlite3')
    thread = conversations.create_thread(tenant_id=TENANT, owner_id=OWNER, title='Cancellation recovery', data_class='confidential')
    authority = _consumer_SQLiteAsyncConversationAuthority(conversations)
    registry, local_calls, first_entered = _consumer_cancel_then_answer_registry()
    service, coordinator, engine_client, execution_repository, submissions = _engine_boundary(execution_path=tmp_path / 'cancel-chat-execution.sqlite3', submission_path=tmp_path / 'cancel-chat-submission.sqlite3', registry=registry)
    monkeypatch.setattr(route.EngineClient, 'from_env', classmethod(lambda cls, **_kwargs: engine_client))
    monkeypatch.setattr(route, 'conversation_authority', authority)
    started = await route.ai_chat(route.AIChatRequest(message='This turn should be cancelled.', thread_id=thread.thread_id, idempotency_key='cancel-turn-1', expected_thread_version=thread.version, response_mode='deferred'), user={'email': OWNER, 'tenant_id': TENANT})
    assert started['terminal'] is False
    assert await asyncio.to_thread(first_entered.wait, 2.0)
    cancelled = await route.cancel_ai_chat_turn(thread.thread_id, route.AIChatCancelRequest(idempotency_key='cancel-turn-1', reason='user stopped generation'), user={'email': OWNER, 'tenant_id': TENANT})
    assert cancelled['state'] == 'cancelled'
    assert cancelled['terminal'] is True
    closed = await route.get_ai_chat_turn(thread.thread_id, 'cancel-turn-1', user={'email': OWNER, 'tenant_id': TENANT})
    assert closed['terminal'] is True
    assert closed['state'] == 'cancelled'
    after_cancel = conversations.get_thread(thread.thread_id, tenant_id=TENANT, owner_id=OWNER)
    continued = await route.ai_chat(route.AIChatRequest(message='Continue after cancellation.', thread_id=thread.thread_id, idempotency_key='cancel-turn-2', expected_thread_version=after_cancel.version), user={'email': OWNER, 'tenant_id': TENANT})
    assert continued['success'] is True
    assert continued['response'] == 'Conversation continued after cancellation.'
    assert len(local_calls) == 2
    assert local_calls[1].history == ()
    transcript = conversations.active_transcript(thread.thread_id, tenant_id=TENANT, owner_id=OWNER)
    assert [item.author_type.value for item in transcript] == ['user', 'system-derived', 'user', 'assistant']
    assert transcript[1].artifact_refs[0] == 'chat-terminal:cancelled'
    assert transcript[2].parent_message_id == transcript[1].message_id
    assert transcript[3].parent_message_id == transcript[2].message_id
    await coordinator.shutdown()
    conversations.close()
    execution_repository.close()
    submissions.close()



@pytest.mark.asyncio
async def test_jeeves_local_only_rejects_hosted_chat_before_any_storage_write(monkeypatch):
    """The mobile chat endpoint may never admit hosted/advisory primary models."""
    route = _consumer_load_backend_ai_route(monkeypatch)
    monkeypatch.setenv("JEEVES_LOCAL_ONLY", "1")
    monkeypatch.setenv("JEEVES_PRIMARY_MODEL_ID", "jeeves")
    monkeypatch.setenv("AI_PROVIDER", "local")
    class UnusedAuthority:
        async def active_transcript(self, *_args, **_kwargs):
            raise AssertionError("local-only rejection must precede canonical storage reads")
    monkeypatch.setattr(route, "conversation_authority", UnusedAuthority())
    for provider, model in (
        ("openai", "gpt-5.5"),
        ("local", "qwen3-0.6b"),
        ("secondary", "jeeves"),
    ):
        request = route.AIChatRequest(
            message="Do not transfer private chat text to a hosted model.",
            thread_id="thread-1", idempotency_key="deny-remote-" + provider,
            expected_thread_version=1, provider_id=provider, model_id=model,
        )
        with pytest.raises(HTTPException) as blocked:
            await route.ai_chat(
                request,
                user={"email": OWNER, "tenant_id": TENANT},
            )
        assert blocked.value.status_code == 403
        assert "local jeeves" in str(blocked.value.detail)


@pytest.mark.asyncio
async def test_jeeves_local_only_never_discloses_foreign_model_inventory(monkeypatch):
    """Fail closed if the backend and engine disagree about local-only mode."""
    route = _consumer_load_backend_ai_route(monkeypatch)
    monkeypatch.setenv("JEEVES_LOCAL_ONLY", "1")
    monkeypatch.setenv("JEEVES_PRIMARY_MODEL_ID", "jeeves")
    monkeypatch.setattr(route.EngineClient, "from_env", classmethod(lambda cls, **kwargs: None))
    async def injected_catalog(*_args, **_kwargs):
        return {
            "schema_version": "skeleton.ai.model-catalog.v1",
            "available": True, "automatic_available": True,
            "models": [{"provider_id": "openai", "model_id": "hosted-primary"}],
            "readiness": {"code": "ready"},
        }
    monkeypatch.setattr(route, "model_catalog", injected_catalog)
    catalog = await route.get_ai_models(user={"email": OWNER, "tenant_id": TENANT})
    assert catalog["available"] is False
    assert not catalog["models"]
    assert catalog["readiness"]["code"] == "local_configuration_invalid"
