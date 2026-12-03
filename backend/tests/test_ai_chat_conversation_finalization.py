from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from core.conversations import ConversationStorageUnavailable
from core.engine_client import EngineNotFoundError, EngineUnavailableError
from skeleton.contracts.conversation import (
    ConversationAuthorType,
    ConversationMessage,
    ConversationThread,
    ConversationThreadState,
)


def _now() -> datetime:
    return datetime(2026, 9, 26, 4, 0, tzinfo=timezone.utc)


def _thread_and_user_message():
    thread_id = str(uuid4())
    branch_id = str(uuid4())
    created = _now()
    thread = ConversationThread(
        thread_id=thread_id,
        tenant_id="tenant-a",
        owner_id="owner-a",
        created_at=created,
        updated_at=created,
        version=2,
        message_sequence=1,
        active_branch_id=branch_id,
        state=ConversationThreadState.ACTIVE,
        title="Canonical chat",
        data_class="confidential",
    )
    user_message = ConversationMessage(
        message_id=str(uuid4()),
        thread_id=thread_id,
        branch_id=branch_id,
        sequence=1,
        author_type=ConversationAuthorType.USER,
        created_at=created,
        idempotency_key="client-turn-1",
        content="Explain the invariant.",
        data_class="confidential",
    )
    return thread, user_message


def _request(route, thread_id: str):
    return route.AIChatRequest(
        message="Explain the invariant.",
        thread_id=thread_id,
        idempotency_key="client-turn-1",
        expected_thread_version=1,
    )



def _install_prepared_authority(
    route, monkeypatch, after_user, *, expected_user_id, commit_assistant_message
):
    """Exercise the real atomic-command contract, not a legacy USER-only fake.

    The fake preserves the application's exact USER/request/command identity
    while leaving engine and assistant-commit failure injection test-owned.
    """
    from dataclasses import replace
    from core.chat_turn_lifecycle import ChatTurnLifecycle
    from core.model_catalog import CATALOG_SCHEMA
    from skeleton.persistence.chat_turn_repository import SQLiteChatTurnRepository

    initial = replace(after_user, version=1, message_sequence=0)
    state = {"user": None, "metadata": None}
    import uuid as original_uuid

    # Keep the prebuilt test assertion's message identity bound to the actual
    # freshly prepared USER, rather than an unrelated fake historical message.
    class FirstPreparedUserUuid:
        def __init__(self):
            self.used = False

        def __getattr__(self, name):
            return getattr(original_uuid, name)

        def uuid4(self):
            if not self.used:
                self.used = True
                return original_uuid.UUID(expected_user_id)
            return original_uuid.uuid4()

    async def get_thread(*_args, **_kwargs):
        return initial if state["user"] is None else after_user

    async def active_transcript(*_args, **_kwargs):
        return () if state["user"] is None else (state["user"],)

    async def append_message(candidate, *, execution_metadata, **_kwargs):
        assert state["user"] is None
        assert "chat-prepared-execution:v1" in candidate.attachment_refs
        assert (
            "chat-request-sha256:" + execution_metadata["request_digest"]
        ) in candidate.attachment_refs
        state["user"] = candidate
        state["metadata"] = deepcopy(execution_metadata)
        return after_user, candidate

    async def chat_execution(_thread_id, message_id, **_kwargs):
        assert state["user"] is not None
        assert message_id == state["user"].message_id
        return deepcopy(state["metadata"])

    dispatch_state = "ready"

    async def chat_dispatch_state(_thread_id, message_id, *, record_digest, tenant_id, owner_id):
        assert _thread_id == after_user.thread_id
        assert (tenant_id, owner_id) == (after_user.tenant_id, after_user.owner_id)
        assert state["user"] is not None
        assert state["user"].message_id == message_id
        assert state["metadata"]["record_digest"] == record_digest
        return {"state": dispatch_state, "cancel_requested": False}

    async def chat_dispatch(_thread_id, message_id, *, record_digest, action="read", **_kwargs):
        nonlocal dispatch_state
        assert state["user"] is not None
        assert state["user"].message_id == message_id
        assert state["metadata"]["record_digest"] == record_digest
        if action == "claim" and dispatch_state in {"ready", "submitting"}:
            dispatch_state = "submitting"
        elif action == "admitted" and dispatch_state in {"submitting", "admitted"}:
            dispatch_state = "admitted"
        elif action != "read":
            raise AssertionError("unexpected dispatch transition")
        return {"state": dispatch_state, "cancel_requested": False}

    async def no_segments(*_args, **_kwargs):
        return ()

    async def initialized():
        return None

    async def fixture_catalog(*_args, **_kwargs):
        return {
            "schema_version": CATALOG_SCHEMA,
            "available": True,
            "automatic_available": True,
            "models": [{
                "provider_id": "local",
                "model_id": "test-local-finalization",
                "active": True,
                "fallback": False,
                "selectable": True,
                "tokenizer": "utf8_" + "bytes_upper_bound",
                "context_window": 8192,
                "max_output_tokens": 2048,
                "default_output_tokens": 512,
                "supports_temperature": False,
            }],
        }

    class AsyncTurnAuthority:
        def __init__(self):
            self.repository = SQLiteChatTurnRepository()

        def __getattr__(self, name):
            target = getattr(self.repository, name)

            async def invoke(*args, **kwargs):
                return target(*args, **kwargs)

            return invoke

    authority = SimpleNamespace(
        active_transcript=active_transcript,
        get_thread=get_thread,
        append_message=append_message,
        chat_execution=chat_execution,
        chat_dispatch=chat_dispatch,
        chat_dispatch_state=chat_dispatch_state,
        dragon_context_segments=no_segments,
        chat_history_dependencies=no_segments,
        commit_assistant_message=commit_assistant_message,
    )
    monkeypatch.setattr(route, "uuid", FirstPreparedUserUuid())
    monkeypatch.setattr(route, "conversation_authority", authority)
    monkeypatch.setattr(route, "initialize_chat_runtime", initialized)
    monkeypatch.setattr(route, "model_catalog", fixture_catalog)
    monkeypatch.setattr(route, "chat_turn_lifecycle", ChatTurnLifecycle(AsyncTurnAuthority()))
    return authority


def _enable_prepared_engine_submit(fake_client, *, wait_after_submit=False):
    """Record a single submission with a digest-bound acknowledgement."""
    result = {"value": None, "command": None}

    async def submit(command):
        result["command"] = command
        result["value"] = await fake_client.execute(command)
        return SimpleNamespace(
            operation_id=command.operation.operation_id,
            execution_id=command.execution_request.execution_id,
        )

    def validate(ack, command):
        assert ack.operation_id == command.operation.operation_id
        assert ack.execution_id == command.execution_request.execution_id

    async def terminal(**_kwargs):
        assert result["value"] is not None
        return result["value"]

    # The canonical memory boundary imports engine governance callbacks at
    # module load. The finalization cases do not request memory writes, but
    # their fake client must still satisfy that real initialization contract.
    async def forbid_memory_write(*_args, **_kwargs):
        raise AssertionError("unexpected governed memory write")

    async def status(*_args, **_kwargs):
        if result["value"] is None:
            raise EngineNotFoundError("execution has not been admitted")
        return {"execution_state": "completed", "cancellation_requested": False}

    async def terminal_result_if_available(**_kwargs):
        return result["value"]

    async def handoff_binding(*_args, **_kwargs):
        from core.engine_client import EngineContextBinding

        command = result["command"]
        assert command is not None
        context = command.compiled_context
        return EngineContextBinding(
            operation_id=command.operation.operation_id,
            execution_id=command.execution_request.execution_id,
            turn_id=context.turn_id,
            tenant_id=command.operation.tenant_id,
            actor_id=command.operation.actor_id,
            context_id=context.context_id,
            context_digest=context.context_digest,
            compiler_version=context.compiler_version,
            source_snapshot=context.source_snapshot,
            data_class=context.data_class,
            purpose=context.purpose,
            handoff_digest=context.handoff_digest,
            capability=command.operation.capability,
            idempotency_key=command.operation.idempotency_key,
            trace_id=command.operation.trace_id,
        )

    fake_client.status = status
    fake_client.terminal_result_if_available = terminal_result_if_available
    fake_client.handoff_binding = handoff_binding
    fake_client.admit_storage_write = forbid_memory_write
    fake_client.reconcile_governed_write = forbid_memory_write
    fake_client.submit = submit
    fake_client._validate_ack_identity = validate
    if wait_after_submit:
        fake_client.wait_for_terminal = terminal



@pytest.mark.asyncio
async def test_chat_commits_assistant_only_from_successful_engine_result(
    monkeypatch,
) -> None:
    import routes.ai as route

    thread, user_message = _thread_and_user_message()
    commit_calls = []
    captured_commands = []

    async def append_user_message(*_args, **_kwargs):
        return thread, user_message

    async def active_transcript(*_args, **_kwargs):
        return (user_message,)

    async def commit_assistant_message(thread_id, **kwargs):
        commit_calls.append({"thread_id": thread_id, **kwargs})
        committed = ConversationThread(
            thread_id=thread.thread_id,
            tenant_id=thread.tenant_id,
            owner_id=thread.owner_id,
            created_at=thread.created_at,
            updated_at=thread.updated_at,
            version=3,
            message_sequence=2,
            active_branch_id=thread.active_branch_id,
            state=thread.state,
            title=thread.title,
            data_class=thread.data_class,
        )
        message = ConversationMessage(
            message_id=str(uuid4()),
            thread_id=thread.thread_id,
            branch_id=thread.active_branch_id,
            sequence=2,
            author_type=ConversationAuthorType.ASSISTANT,
            created_at=_now(),
            idempotency_key=kwargs["idempotency_key"],
            content=kwargs["content"],
            parent_message_id=kwargs["causal_user_message_id"],
            causal_user_message_id=kwargs["causal_user_message_id"],
            operation_id=kwargs["operation_id"],
            ai_result_id=kwargs["ai_result_id"],
            context_id=kwargs["context_id"],
            context_digest=kwargs["context_digest"],
            context_source_snapshot=kwargs["context_source_snapshot"],
            context_compiler_version=kwargs["context_compiler_version"],
            data_class="confidential",
        )
        return committed, message

    fake_authority = _install_prepared_authority(
        route, monkeypatch, thread, expected_user_id=user_message.message_id,
        commit_assistant_message=commit_assistant_message,
    )
    fake_client = SimpleNamespace(
        config=SimpleNamespace(
            service_principal="codedock-backend",
            execution_timeout_s=30.0,
        )
    )

    async def wait_for_terminal(**_kwargs):
        raise EngineNotFoundError("engine execution not found")

    async def execute(command):
        captured_commands.append(command)
        return SimpleNamespace(
            operation_id=command.operation.operation_id,
            final_output="Verified terminal answer.",
            execution_id=command.execution_request.execution_id,
            verification="verification:terminal",
            evidence_refs=("evidence:terminal",),
            provider_receipts=("provider:test:terminal",),
        )

    fake_client.wait_for_terminal = wait_for_terminal
    fake_client.execute = execute
    _enable_prepared_engine_submit(fake_client, wait_after_submit=True)

    monkeypatch.setattr(route, "conversation_authority", fake_authority)
    monkeypatch.setattr(route.EngineClient, "from_env", lambda: fake_client)

    response = await route.ai_chat(
        _request(route, thread.thread_id),
        user={"tenant_id": "tenant-a", "email": "owner-a"},
    )

    assert response["success"] is True
    assert response["response"] == "Verified terminal answer."
    assert len(captured_commands) == 1
    assert len(commit_calls) == 1
    call = commit_calls[0]
    execution_id = captured_commands[0].execution_request.execution_id
    assert call["thread_id"] == thread.thread_id
    assert call["causal_user_message_id"] == user_message.message_id
    assert call["operation_id"] == captured_commands[0].operation.operation_id
    assert call["ai_result_id"] == "engine-result:" + execution_id
    assert call["content"] == "Verified terminal answer."
    assert response["assistant_message"]["ai_result_id"] == (
        "engine-result:" + execution_id
    )


@pytest.mark.asyncio
async def test_chat_never_commits_assistant_when_engine_is_unavailable(
    monkeypatch,
) -> None:
    import routes.ai as route

    thread, user_message = _thread_and_user_message()
    commit_calls = []

    async def append_user_message(*_args, **_kwargs):
        return thread, user_message

    async def active_transcript(*_args, **_kwargs):
        return (user_message,)

    async def forbidden_commit(*args, **kwargs):
        commit_calls.append((args, kwargs))
        raise AssertionError("assistant commit must not run after engine failure")

    fake_authority = _install_prepared_authority(
        route, monkeypatch, thread, expected_user_id=user_message.message_id,
        commit_assistant_message=forbidden_commit,
    )
    fake_client = SimpleNamespace(
        config=SimpleNamespace(
            service_principal="codedock-backend",
            execution_timeout_s=30.0,
        )
    )

    async def wait_for_terminal(**_kwargs):
        raise EngineNotFoundError("engine execution not found")

    async def execute(_command):
        raise EngineUnavailableError("engine unavailable")

    fake_client.wait_for_terminal = wait_for_terminal
    fake_client.execute = execute
    _enable_prepared_engine_submit(fake_client)

    monkeypatch.setattr(route, "conversation_authority", fake_authority)
    monkeypatch.setattr(route.EngineClient, "from_env", lambda: fake_client)

    response = await route.ai_chat(
        _request(route, thread.thread_id),
        user={"tenant_id": "tenant-a", "email": "owner-a"},
    )

    assert response["success"] is False
    assert response["error_code"] == "engine_unavailable"
    assert commit_calls == []


@pytest.mark.asyncio
async def test_chat_retry_after_assistant_commit_failure_preserves_engine_identity(
    monkeypatch,
) -> None:
    import routes.ai as route

    thread, user_message = _thread_and_user_message()
    captured_commands = []
    commit_attempts = 0

    async def append_user_message(*_args, **_kwargs):
        # Models repository idempotent replay of the already-committed user
        # message after a crash between engine completion and assistant commit.
        return thread, user_message

    async def active_transcript(*_args, **_kwargs):
        return (user_message,)

    async def commit_assistant_message(thread_id, **kwargs):
        nonlocal commit_attempts
        commit_attempts += 1
        if commit_attempts == 1:
            raise ConversationStorageUnavailable(
                "simulated post-engine commit outage"
            )
        committed = ConversationThread(
            thread_id=thread.thread_id,
            tenant_id=thread.tenant_id,
            owner_id=thread.owner_id,
            created_at=thread.created_at,
            updated_at=thread.updated_at,
            version=3,
            message_sequence=2,
            active_branch_id=thread.active_branch_id,
            state=thread.state,
            title=thread.title,
            data_class=thread.data_class,
        )
        assistant = ConversationMessage(
            message_id=str(uuid4()),
            thread_id=thread.thread_id,
            branch_id=thread.active_branch_id,
            sequence=2,
            author_type=ConversationAuthorType.ASSISTANT,
            created_at=_now(),
            idempotency_key=kwargs["idempotency_key"],
            content=kwargs["content"],
            parent_message_id=kwargs["causal_user_message_id"],
            causal_user_message_id=kwargs["causal_user_message_id"],
            operation_id=kwargs["operation_id"],
            ai_result_id=kwargs["ai_result_id"],
            context_id=kwargs["context_id"],
            context_digest=kwargs["context_digest"],
            context_source_snapshot=kwargs["context_source_snapshot"],
            context_compiler_version=kwargs["context_compiler_version"],
            data_class="confidential",
        )
        return committed, assistant

    fake_authority = _install_prepared_authority(
        route, monkeypatch, thread, expected_user_id=user_message.message_id,
        commit_assistant_message=commit_assistant_message,
    )
    fake_client = SimpleNamespace(
        config=SimpleNamespace(
            service_principal="codedock-backend",
            execution_timeout_s=30.0,
        )
    )

    terminal_result = None
    waited_execution_ids = []

    async def wait_for_terminal(*, execution_id, **_kwargs):
        waited_execution_ids.append(execution_id)
        if terminal_result is None:
            raise EngineNotFoundError("engine execution not found")
        return terminal_result

    async def execute(command):
        nonlocal terminal_result
        captured_commands.append(command)
        terminal_result = SimpleNamespace(
            operation_id=command.operation.operation_id,
            final_output="Verified terminal answer.",
            execution_id=command.execution_request.execution_id,
            verification="verification:terminal",
            evidence_refs=("evidence:terminal",),
            provider_receipts=("provider:test:terminal",),
            tool_receipts=(),
            memory_refs=(),
            artifact_refs=(),
        )
        return terminal_result

    fake_client.wait_for_terminal = wait_for_terminal
    fake_client.execute = execute
    _enable_prepared_engine_submit(fake_client)
    monkeypatch.setattr(route, "conversation_authority", fake_authority)
    monkeypatch.setattr(route.EngineClient, "from_env", lambda: fake_client)

    request = _request(route, thread.thread_id)

    with pytest.raises(HTTPException) as first_error:
        await route.ai_chat(
            request,
            user={"tenant_id": "tenant-a", "email": "owner-a"},
        )

    assert first_error.value.status_code == 503
    assert commit_attempts == 1
    assert len(captured_commands) == 1

    response = await route.ai_chat(
        request,
        user={"tenant_id": "tenant-a", "email": "owner-a"},
    )

    assert response["success"] is True
    assert response["response"] == "Verified terminal answer."
    assert commit_attempts == 2
    assert len(captured_commands) == 1

    first = captured_commands[0]
    execution_id = first.execution_request.execution_id
    # Reconciliation checks the stored terminal engine status, not a second
    # submission or duplicate wait for a fresh result.
    assert waited_execution_ids == [execution_id]
    assert first.resource_budget["max_elapsed_seconds"] == 30.0
    assert response["ai_result_id"] == "engine-result:" + execution_id


@pytest.mark.asyncio
async def test_chat_blocks_different_turn_while_prior_user_turn_is_incomplete(
    monkeypatch,
) -> None:
    import routes.ai as route

    thread, pending_user = _thread_and_user_message()
    pending_user = ConversationMessage(
        message_id=pending_user.message_id,
        thread_id=pending_user.thread_id,
        branch_id=pending_user.branch_id,
        sequence=pending_user.sequence,
        author_type=pending_user.author_type,
        created_at=pending_user.created_at,
        idempotency_key="prior-pending-turn",
        content="Prior unfinished question.",
        data_class=pending_user.data_class,
    )
    calls = {"append": 0, "engine": 0}

    async def active_transcript(*_args, **_kwargs):
        return (pending_user,)

    async def forbidden_append(*_args, **_kwargs):
        calls["append"] += 1
        raise AssertionError("different turn must not append while prior is pending")

    def forbidden_engine():
        calls["engine"] += 1
        raise AssertionError("engine must not start for blocked concurrent turn")

    monkeypatch.setattr(
        route,
        "conversation_authority",
        SimpleNamespace(
            active_transcript=active_transcript,
            append_user_message=forbidden_append,
        ),
    )
    monkeypatch.setattr(route.EngineClient, "from_env", forbidden_engine)

    request = route.AIChatRequest(
        message="New concurrent question.",
        thread_id=thread.thread_id,
        idempotency_key="new-turn",
        expected_thread_version=thread.version,
    )

    with pytest.raises(HTTPException) as exc:
        await route.ai_chat(
            request,
            user={"tenant_id": "tenant-a", "email": "owner-a"},
        )

    assert exc.value.status_code == 409
    assert "previous canonical turn is incomplete" in exc.value.detail
    assert calls == {"append": 0, "engine": 0}


# Consumer runtime regression scenarios retain shared durable authority
# alongside upstream receipt-aware fixtures. Their helpers remain independent.
from backend.tests.chat_runtime_fixtures import chat_runtime as chat_runtime
from core.engine_client import EngineUnavailableError

@pytest.mark.asyncio
async def test_chat_commits_assistant_only_from_successful_engine_result_consumer_runtime(chat_runtime):
    h = chat_runtime
    response = await h.route.ai_chat(h.request(), user=h.user)
    user, assistant = h.transcript()
    command = h.engine.commands[0]
    assert response['success'] and assistant.content == h.engine.output
    assert assistant.causal_user_message_id == user.message_id
    assert assistant.operation_id == command.operation.operation_id
    assert assistant.ai_result_id == 'engine-result:' + command.execution_request.execution_id
    assert assistant.provider_receipt_refs == h.engine.provider_receipts
    assert assistant.context_source_snapshot == command.compiled_context.source_snapshot


@pytest.mark.asyncio
async def test_chat_never_commits_assistant_when_engine_is_unavailable_consumer_runtime(chat_runtime):
    h = chat_runtime
    h.engine.submit_error = EngineUnavailableError('unavailable')
    response = await h.route.ai_chat(h.request(), user=h.user)
    assert response['success'] is False
    assert len(h.transcript()) == 1
    assert h.transcript()[0].author_type.value == 'user'


@pytest.mark.asyncio
async def test_chat_retry_after_assistant_commit_failure_preserves_engine_identity_consumer_runtime(chat_runtime, monkeypatch):
    h = chat_runtime
    commit = h.authority.commit_assistant_message
    attempts = 0

    async def fail_once(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise ConversationStorageUnavailable('simulated commit outage')
        return await commit(*args, **kwargs)
    monkeypatch.setattr(h.authority, 'commit_assistant_message', fail_once)
    with pytest.raises(HTTPException) as error:
        await h.route.ai_chat(h.request(), user=h.user)
    assert error.value.status_code == 503
    original = h.engine.commands[0]
    assert len(h.transcript()) == 1
    recovered = await h.route.ai_chat(h.request(), user=h.user)
    assert recovered['success']
    assert len(h.engine.commands) == 1
    assert h.transcript()[-1].operation_id == original.operation.operation_id
    assert h.transcript()[-1].ai_result_id == 'engine-result:' + original.execution_request.execution_id


@pytest.mark.asyncio
async def test_chat_blocks_different_turn_while_prior_user_turn_is_incomplete_consumer_runtime(chat_runtime):
    h = chat_runtime
    h.engine.complete_on_submit = False
    await h.route.ai_chat(h.request(response_mode='deferred'), user=h.user)
    with pytest.raises(HTTPException) as error:
        await h.route.ai_chat(h.request(idempotency_key='turn-2', message='New work', expected_thread_version=2), user=h.user)
    assert error.value.status_code == 409
    assert len(h.engine.commands) == 1 and len(h.transcript()) == 1
