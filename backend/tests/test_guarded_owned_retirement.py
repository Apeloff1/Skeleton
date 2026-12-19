"""Populated replica-set tests for bounded owned conversation retirement.

Mongo migration authorization and deterministic providers are protocol fixtures;
the actual governed writer, authenticated engine routes, coordinator and source
leases are exercised. No deployment or model-quality qualification is claimed.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from hashlib import sha256
import json
import threading
from types import SimpleNamespace
from uuid import NAMESPACE_URL, uuid4, uuid5

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from fastapi import HTTPException
from starlette.requests import Request

from backend.tests.test_engine_cross_service_closure import _context
from backend.tests.test_engine_http_boundary import _Registry
from backend.tests.test_guarded_source_custody import real_sources  # noqa: F401
from core.conversations import (
    ConversationConflict, ConversationDeletionPending, ConversationNotFound,
    ConversationStorageUnavailable, _message_doc,
)
from core.engine_client import EngineClient, EngineClientConfig, command_from_context
from skeleton.api.engine_authority import EngineAuthorityRegistry, EngineServiceGrant
from skeleton.api.engine_routes import _engine_coordinator, _engine_service, _engine_service_token, router
from skeleton.api.engine_runtime import EngineExecutionCoordinator
from skeleton.api.engine_service import EngineExecutionService, SQLiteEngineSubmissionStore
from skeleton.contracts.conversation import ConversationAuthorType, ConversationMessage, ConversationThreadState
from skeleton.contracts.memory_record import MemoryKind, MemoryWriteProposal
from skeleton.intelligence.admission_runtime import AdmissionRuntime
from skeleton.intelligence.quota import TenantQuota, TenantQuotaLedger
from skeleton.memory.writeback import AsyncGovernedMemoryWriter
from skeleton.persistence.execution_repository import SQLiteExecutionRepository
from skeleton.persistence.mongo_source_epoch import MongoSourceEpochError
from skeleton.testing.test_engine_execution_coordinator import FakeProvider, _verified_execution
from skeleton.vault.data_lifecycle import DataLifecycleRegistry
from skeleton.vault.governance_registry import GovernanceRegistry


TENANT, ACTOR = "tenant", "owner"
TOKEN = "owned-retirement-engine-token-" + "x" * 40


class ObservedEngineTransport(httpx.AsyncBaseTransport):
    def __init__(self, app):
        self.actual = httpx.ASGITransport(app=app)
        self.fault = None
        self.paths = []

    async def handle_async_request(self, request):
        self.paths.append(request.url.path)
        response = await self.actual.handle_async_request(request)
        body = await response.aread()
        if self.fault is not None:
            changed = self.fault(request, json.loads(body))
            if changed is not None:
                return httpx.Response(response.status_code, json=changed, request=request)
        return httpx.Response(response.status_code, content=body, headers=response.headers, request=request)


@pytest_asyncio.fixture
async def retirement(real_sources, tmp_path):
    _, binding, epoch, application, _, _ = real_sources
    lifecycle = DataLifecycleRegistry(tmp_path / "owned-retirement-governance.json")
    governance = GovernanceRegistry(lifecycle)
    admission = AdmissionRuntime(quota_ledger=TenantQuotaLedger(), default_tenant_quota=TenantQuota(
        window_id="owned-retirement", max_operations=10000, max_input_tokens=10_000_000,
        max_output_tokens=10_000_000, max_cost_usd=1000, max_tool_calls=1000,
        max_artifact_bytes=100_000_000, max_storage_bytes=100_000_000, max_concurrent_operations=16))
    grants = EngineAuthorityRegistry([EngineServiceGrant(service_principal="codedock-backend",
        scopes=frozenset({"engine:governance", "engine:admission", "engine:submit", "engine:read",
            "engine:cancel", "engine:events", "engine:approve", "engine:memory"}),
        tenant_ids=frozenset({TENANT}), capabilities=frozenset({"assistant.chat"}))])
    service = EngineExecutionService(SQLiteExecutionRepository(tmp_path / "owned-execution.sqlite3"),
        SQLiteEngineSubmissionStore(tmp_path / "owned-submission.sqlite3"), grants,
        admission_runtime=admission, governance_registry=governance, require_explicit_start=True)
    provider = FakeProvider()
    coordinator = EngineExecutionCoordinator(service, provider_registry=_Registry(provider),
        verification_hook=_verified_execution)
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.dependency_overrides[_engine_service] = lambda: service
    app.dependency_overrides[_engine_service_token] = lambda: TOKEN
    app.dependency_overrides[_engine_coordinator] = lambda: coordinator
    transport = ObservedEngineTransport(app)
    client = EngineClient(EngineClientConfig(base_url="http://skeleton:8001", service_token=TOKEN,
        service_principal="codedock-backend", request_timeout_s=5, execution_timeout_s=10), transport=transport)
    conversation = application.conversation
    conversation.retirement_engine_client = client
    conversation.storage_admitter = client.admit_storage_write
    conversation.governance_registrar = client.reconcile_governed_write
    conversation.governance_inventory_reader = client.governance_inventory
    await conversation.ensure_indexes()
    writer = AsyncGovernedMemoryWriter(application.memory,
        storage_admitter=client.admit_storage_write, governance_reconciler=client.reconcile_governed_write)
    thread = await conversation.create_thread(tenant_id=TENANT, owner_id=ACTOR,
        title="Owned zephyr conversation", data_class="internal")

    async def append(thread, content="Retained canonical message", *, memory_refs=()):
        message = ConversationMessage(message_id=str(uuid4()), thread_id=thread.thread_id,
            branch_id=thread.active_branch_id, sequence=thread.message_sequence + 1,
            author_type=ConversationAuthorType.USER, created_at=datetime.now(timezone.utc),
            idempotency_key="owned-turn:" + str(uuid4()), content=content,
            parent_message_id=None, memory_refs=memory_refs, data_class="internal")
        return await conversation.append_message(message, tenant_id=TENANT, owner_id=ACTOR,
            expected_thread_version=thread.version)

    async def memory(*, subject_id=ACTOR, content="Independent memory"):
        proposal = MemoryWriteProposal(proposal_id=str(uuid4()), tenant_id=TENANT, namespace="assistant",
            subject_id=subject_id, kind=MemoryKind.SEMANTIC, idempotency_key="independent:" + str(uuid4()),
            proposed_at=datetime.now(timezone.utc), content=content,
            provenance_refs=("user-policy:independent-memory",), source_operation_id=str(uuid4()))
        writer.stage(proposal)
        return await writer.commit(proposal.proposal_id)

    state = SimpleNamespace(binding=binding, epoch=epoch, application=application,
        conversation=conversation, governance=governance, lifecycle=lifecycle,
        service=service, coordinator=coordinator, provider=provider, client=client,
        transport=transport, writer=writer, thread=thread, append=append, memory=memory)
    try:
        yield state
    finally:
        await coordinator.shutdown()
        service.repository.close()
        service.submissions.close()
        lifecycle.close()


async def delete(state, thread=None, **changes):
    thread = state.thread if thread is None else thread
    return await state.conversation.delete_thread_with_governance(thread.thread_id,
        **{"tenant_id": TENANT, "owner_id": ACTOR, "expected_thread_version": thread.version, **changes})


async def actor_epoch(state):
    return await state.epoch.read_epoch(tenant_id=TENANT, actor_id=ACTOR, context_id=state.thread.thread_id)


@pytest.mark.asyncio
async def test_empty_owned_thread_retains_only_deleted_header_and_replays_exact_receipt(retirement):
    state = retirement
    before = await actor_epoch(state)
    result = await delete(state)
    assert result["complete"] is True and result["thread"]["state"] == "deleted"
    assert result["thread"]["title"] == "Deleted conversation"
    assert await actor_epoch(state) == before + 4
    assert state.lifecycle.get(state.thread.thread_id)["state"] == "deleted"
    row = await state.conversation.threads.find_one({"_id": state.thread.thread_id})
    assert row["_owned_retirement"]["complete"] is True
    assert row["_owned_retirement"]["commands"] == []
    assert "zephyr" not in json.dumps(row, default=str)
    assert await delete(state) == result
    assert await actor_epoch(state) == before + 4


@pytest.mark.asyncio
async def test_nonempty_thread_delete_preserves_independent_and_foreign_memory(retirement):
    state = retirement
    own = await state.memory(content="Independent saved lavender memory")
    original_authorizer = state.epoch._migration_authorizer
    async def fixture_foreign_actor(**scope):
        return scope["tenant_id"] == TENANT and scope["actor_id"] == "foreign-owner"
    state.epoch._migration_authorizer = fixture_foreign_actor
    await state.epoch.provision_migration_epoch(tenant_id=TENANT, actor_id="foreign-owner")
    state.epoch._migration_authorizer = original_authorizer
    foreign = await state.memory(subject_id="foreign-owner", content="Foreign owner retained memory")
    snapshots = [await state.application.memory.records.find_one({"memory_id": record.memory_id})
        for record in (own, foreign)]
    thread, message = await state.append(state.thread, "Private zephyr content",
        memory_refs=("memory:" + own.memory_id, "memory:" + foreign.memory_id))
    thread, second = await state.append(thread, "Second private canonical turn")
    before = await actor_epoch(state)
    result = await delete(state, thread)
    assert result["complete"] is True and result["thread"]["message_sequence"] == 0
    assert set(result["record_ids"]) == {thread.thread_id, message.message_id, second.message_id}
    assert await state.conversation.messages.count_documents({"thread_id": thread.thread_id}) == 0
    assert await actor_epoch(state) == before + 4
    for record, snapshot in zip((own, foreign), snapshots):
        assert await state.application.memory.records.find_one({"memory_id": record.memory_id}) == snapshot
        assert state.lifecycle.get(record.memory_id)["state"] == "active"
    for record_id in result["record_ids"]:
        assert state.lifecycle.get(record_id)["state"] == "deleted"


@pytest.mark.asyncio
async def test_deleted_thread_public_content_reads_and_replay_writes_are_closed(retirement):
    state = retirement
    thread, _ = await state.append(state.thread, "Content that must no longer be returned")
    await delete(state, thread)
    scope = {"tenant_id": TENANT, "owner_id": ACTOR}
    for method in (state.conversation.list_messages, state.conversation.active_transcript,
                   state.conversation.conversation_snapshot, state.conversation.export_thread):
        with pytest.raises((ConversationNotFound, ConversationConflict)):
            await method(thread.thread_id, **scope)
    assert await state.conversation.list_threads(**scope, include_archived=True) == ()
    with pytest.raises(ConversationNotFound):
        await state.append(thread, "Late content must not be recreated")
    assert await state.conversation.messages.count_documents({"thread_id": thread.thread_id}) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [{"owner_id": "neighbor"}, {"tenant_id": "neighbor"},
    {"expected_thread_version": 99}])
async def test_foreign_or_stale_owned_delete_never_advances_original_actor(retirement, change):
    state = retirement
    before = await actor_epoch(state)
    with pytest.raises((ConversationConflict, ConversationNotFound, ConversationStorageUnavailable, MongoSourceEpochError)):
        await delete(state, **change)
    assert await actor_epoch(state) == before
    assert (await state.conversation.get_thread(state.thread.thread_id,
        tenant_id=TENANT, owner_id=ACTOR)).state is ConversationThreadState.ACTIVE


@pytest.mark.asyncio
@pytest.mark.parametrize("bound", ["count", "bytes"])
async def test_oversized_owned_inventory_is_held_before_source_mutation(retirement, bound):
    state = retirement
    count = 257 if bound == "count" else 15
    content = "bounded row" if bound == "count" else "雪" * 100000
    rows = []
    for sequence in range(1, count + 1):
        message = ConversationMessage(message_id=str(uuid4()), thread_id=state.thread.thread_id,
            branch_id=state.thread.active_branch_id, sequence=sequence,
            author_type=ConversationAuthorType.USER, created_at=datetime.now(timezone.utc),
            idempotency_key="bounded:" + str(sequence), content=content)
        rows.append({**_message_doc(message), "_commit_state": "committed"})
    async with state.epoch.writer(tenant_id=TENANT, actor_id=ACTOR):
        await state.conversation.messages.insert_many(rows)
        await state.conversation.threads.update_one({"_id": state.thread.thread_id},
            {"$set": {"message_sequence": count}})
    before = await actor_epoch(state)
    with pytest.raises(ConversationStorageUnavailable, match="bound|oversized"):
        await delete(state)
    assert await actor_epoch(state) == before
    assert await state.conversation.messages.count_documents({"thread_id": state.thread.thread_id}) == count


@pytest.mark.asyncio
async def test_accepted_dispatch_without_command_is_held_before_mutation(retirement):
    state = retirement
    thread, message = await state.append(state.thread)
    async with state.epoch.writer(tenant_id=TENANT, actor_id=ACTOR):
        await state.conversation.messages.update_one({"_id": message.message_id},
            {"$set": {"_chat_dispatch": {"state": "admitted", "cancel_requested": False}}})
    before = await actor_epoch(state)
    with pytest.raises(ConversationStorageUnavailable, match="command missing"):
        await delete(state, thread)
    assert await actor_epoch(state) == before
    assert state.lifecycle.get(thread.thread_id)["state"] == "active"


async def accepted_held_command(state, *, submit=True):
    thread, message = await state.append(state.thread, "Accepted exact turn")
    operation_id = str(uuid5(NAMESPACE_URL, "skeleton-ai-chat:" + thread.thread_id + ":" + message.message_id))
    execution_id = str(uuid5(NAMESPACE_URL, "skeleton-ai-chat-execution:" + operation_id))
    context = _context(tenant_id=TENANT, operation_id=operation_id,
        execution_id=execution_id, turn_id=message.message_id)
    command = command_from_context(context=context, actor_id=ACTOR, capability="assistant.chat",
        idempotency_key=message.idempotency_key, instructions="Follow canonical instructions.",
        prompt=message.content, verification_profile="assistant_proposal", service_principal="codedock-backend",
        context_seed_refs=("conversation:" + thread.thread_id, "conversation-message:" + message.message_id))
    await state.conversation.bind_user_request_refs(thread.thread_id, message.message_id,
        tenant_id=TENANT, owner_id=ACTOR, expected_thread_version=thread.version,
        attachment_refs=("chat-request-sha256:" + sha256(message.content.encode()).hexdigest(),))
    await state.conversation.bind_user_engine_command(thread.thread_id, message.message_id,
        tenant_id=TENANT, owner_id=ACTOR, command=command.as_dict(), expected_thread_version=thread.version)
    if submit:
        await state.client.submit(command, defer_start=True)
    async with state.epoch.writer(tenant_id=TENANT, actor_id=ACTOR):
        await state.conversation.messages.update_one({"_id": message.message_id},
            {"$set": {"_chat_dispatch": {"state": "admitted", "cancel_requested": False}}})
    return thread, message, command


@pytest.mark.asyncio
async def test_held_accepted_execution_is_cancelled_and_physically_observed_before_purge(retirement):
    state = retirement
    thread, _, command = await accepted_held_command(state)
    result = await delete(state, thread)
    assert result["complete"] is True
    current = state.service.repository.get(command.execution_request.execution_id)
    assert current.terminal and current.state.value == "cancelled"
    assert state.provider.requests == []
    assert any(path.endswith("/drain") for path in state.transport.paths)


@pytest.mark.asyncio
async def test_unknown_accepted_execution_withdraws_sources_but_never_claims_complete(retirement):
    state = retirement
    thread, _, _ = await accepted_held_command(state, submit=False)
    before = await actor_epoch(state)
    with pytest.raises(ConversationDeletionPending, match="drainage"):
        await delete(state, thread)
    assert await actor_epoch(state) == before + 2
    current = await state.conversation.get_thread(thread.thread_id, tenant_id=TENANT, owner_id=ACTOR)
    assert current.state is ConversationThreadState.DELETING
    assert await state.conversation.messages.count_documents({"thread_id": thread.thread_id}) == 1
    with pytest.raises(ConversationNotFound):
        await state.conversation.active_transcript(thread.thread_id, tenant_id=TENANT, owner_id=ACTOR)
    assert state.lifecycle.get(thread.thread_id)["state"] == "active"


@pytest.mark.asyncio
async def test_running_physical_execution_drains_before_owned_content_purge(retirement):
    state = retirement
    class PhysicalProvider(FakeProvider):
        def __init__(self):
            super().__init__()
            self.entered, self.release, self.finished = threading.Event(), threading.Event(), threading.Event()
        async def generate(self, request):
            def work():
                self.entered.set()
                try:
                    assert self.release.wait(5)
                finally:
                    self.finished.set()
            worker = asyncio.create_task(asyncio.to_thread(work))
            cancelled = False
            while not worker.done():
                try:
                    await asyncio.shield(worker)
                except asyncio.CancelledError:
                    cancelled = True
            worker.result()
            if cancelled:
                raise asyncio.CancelledError
            return await super().generate(request)
    provider = PhysicalProvider()
    state.coordinator.provider_registry.provider = provider
    thread, _, command = await accepted_held_command(state)
    await state.client.start_execution(command)
    assert await asyncio.to_thread(provider.entered.wait, 2)
    operation = asyncio.create_task(delete(state, thread))
    try:
        for _ in range(100):
            current = await state.conversation.get_thread(thread.thread_id, tenant_id=TENANT, owner_id=ACTOR)
            if current.state is ConversationThreadState.DELETING:
                break
            await asyncio.sleep(.01)
        else:
            raise AssertionError("owned deletion did not withdraw its source")
        assert not operation.done() and not provider.finished.is_set()
        assert await state.conversation.messages.count_documents({"thread_id": thread.thread_id}) == 1
        with pytest.raises(ConversationNotFound):
            await state.conversation.active_transcript(thread.thread_id, tenant_id=TENANT, owner_id=ACTOR)
        provider.release.set()
        result = await asyncio.wait_for(operation, 5)
        assert result["complete"] is True and provider.finished.is_set()
        assert state.service.repository.get(command.execution_request.execution_id).state.value == "cancelled"
        assert await state.conversation.messages.count_documents({"thread_id": thread.thread_id}) == 0
    finally:
        provider.release.set()
        await asyncio.gather(operation, return_exceptions=True)


@pytest.mark.asyncio
async def test_regeneration_execution_is_inventoried_cancelled_and_drained(retirement):
    state = retirement
    thread, user = await state.append(state.thread, "Original user turn")
    thread, assistant = await state.conversation.commit_assistant_message(thread.thread_id,
        tenant_id=TENANT, owner_id=ACTOR, content="Original independent answer",
        idempotency_key="assistant:" + str(uuid4()), expected_thread_version=thread.version,
        causal_user_message_id=user.message_id, operation_id=str(uuid4()), ai_result_id="execution-result:fixture")
    key = "regeneration:" + str(uuid4())
    operation_id = str(uuid5(NAMESPACE_URL,
        "skeleton-conversation-regenerate:" + thread.thread_id + ":" + assistant.message_id + ":" + key))
    execution_id = str(uuid5(NAMESPACE_URL, "skeleton-conversation-regenerate-execution:" + operation_id))
    context = _context(tenant_id=TENANT, operation_id=operation_id, execution_id=execution_id, turn_id=user.message_id)
    command = command_from_context(context=context, actor_id=ACTOR, capability="assistant.chat",
        idempotency_key=key, instructions="Follow canonical instructions.", prompt=user.content,
        verification_profile="assistant_proposal", service_principal="codedock-backend",
        context_seed_refs=("conversation:" + thread.thread_id, "conversation-message:" + user.message_id))
    record = {"schema_version": "skeleton.conversation.regeneration_request.v1", "thread_id": thread.thread_id,
        "message_id": assistant.message_id, "causal_user_message_id": user.message_id, "idempotency_key": key,
        "request_digest": "c" * 64, "initial_thread_version": thread.version,
        "initial_message_sequence": thread.message_sequence, "initial_active_branch_id": thread.active_branch_id,
        "command": command.as_dict()}
    record["record_digest"] = sha256(json.dumps(record, sort_keys=True, separators=(",", ":"),
        ensure_ascii=False, allow_nan=False).encode()).hexdigest()
    await state.conversation.bind_regeneration_request(thread.thread_id, assistant.message_id,
        tenant_id=TENANT, owner_id=ACTOR, expected_thread_version=thread.version, record=record)
    await state.client.submit(command, defer_start=True)
    await state.conversation.transition_regeneration_dispatch(record, tenant_id=TENANT, owner_id=ACTOR)
    await state.conversation.transition_regeneration_dispatch(record, tenant_id=TENANT, owner_id=ACTOR, admitted=True)
    result = await delete(state, thread)
    assert result["complete"] is True
    assert state.service.repository.get(execution_id).state.value == "cancelled"
    assert any(path.endswith("/" + execution_id + "/drain") for path in state.transport.paths)
    assert await state.conversation.messages.count_documents({"thread_id": thread.thread_id}) == 0


@pytest.mark.asyncio
async def test_computed_public_response_is_rechecked_after_actual_delete(retirement, monkeypatch):
    from routes import conversations as route
    state = retirement
    thread, _ = await state.append(state.thread, "Old computed private response")
    monkeypatch.setattr(route, "conversation_authority", state.conversation)
    async def computed_response(thread_id, *, user):
        rendered = await state.conversation.conversation_snapshot(thread_id, tenant_id=TENANT, owner_id=ACTOR)
        await delete(state, thread)
        return dict(rendered)
    guarded = route._live_conversation_result(computed_response)
    with pytest.raises(HTTPException) as caught:
        await guarded(thread.thread_id, user={"tenant_id": TENANT, "email": ACTOR})
    assert caught.value.status_code == 404
    assert await state.conversation.messages.count_documents({"thread_id": thread.thread_id}) == 0


@pytest.mark.asyncio
async def test_sse_does_not_release_old_final_after_delete_during_page_fetch(retirement, monkeypatch):
    from routes import ai as route
    state = retirement
    secret = "Old zephyr SSE final must never escape"
    thread, message = await state.append(state.thread, secret)
    old = {"thread": thread.as_dict(), "terminal": True, "response": secret,
        "operation_id": str(uuid4()), "engine_execution_id": str(uuid4())}
    calls = []
    async def old_computed_status(*_args, **_kwargs):
        return dict(old)
    async def page_after_withdrawal(*_args, **_kwargs):
        calls.append("page")
        if len(calls) == 2:
            await delete(state, thread)
        return {"events": [], "has_more": False}
    monkeypatch.setattr(route, "conversation_authority", state.conversation)
    monkeypatch.setattr(route, "get_ai_chat_turn", old_computed_status)
    monkeypatch.setattr(route, "get_ai_chat_turn_events", page_after_withdrawal)
    monkeypatch.setattr(route, "_CHAT_STREAMS", {})
    response = await route.stream_ai_chat_turn(thread.thread_id,
        Request({"type": "http", "headers": []}), idempotency_key=message.idempotency_key,
        after_sequence=0, last_event_digest=None, user={"tenant_id": TENANT, "email": ACTOR})
    chunks = [chunk async for chunk in response.body_iterator]
    text = "".join(chunk.decode() if isinstance(chunk, bytes) else chunk for chunk in chunks)
    assert "event: chat.error" in text and "event: chat.final" not in text
    assert secret not in text and len(calls) == 2
    assert route._CHAT_STREAMS == {}


@pytest.mark.asyncio
async def test_sidecar_failure_holds_source_custody_and_never_returns_complete(retirement):
    state = retirement
    thread, _ = await state.append(state.thread)
    async def failed_sidecar(*_args):
        raise RuntimeError("fixture: sidecar physical retirement unavailable")
    state.conversation.dragon_projection = SimpleNamespace(delete_thread=failed_sidecar)
    with pytest.raises(ConversationStorageUnavailable, match="Dragon"):
        await delete(state, thread)
    row = await state.epoch._collection.find_one({"_id": state.epoch._key(TENANT, ACTOR)})
    assert row["phase"] == "writing" and row["writer_token"]
    assert await state.conversation.messages.count_documents({"thread_id": thread.thread_id}) == 1


@pytest.mark.asyncio
async def test_lost_actual_governance_acknowledgement_holds_without_automatic_recovery(retirement):
    state = retirement
    thread, _ = await state.append(state.thread)
    calls = []
    def lose_actual_acknowledgement(request, payload):
        if request.url.path.endswith("/governance/deletions/acknowledgements"):
            calls.append(payload)
            raise httpx.ReadTimeout("fixture: acknowledgement lost after actual engine commit")
    state.transport.fault = lose_actual_acknowledgement
    with pytest.raises(ConversationStorageUnavailable):
        await delete(state, thread)
    assert len(calls) == 1
    row = await state.epoch._collection.find_one({"_id": state.epoch._key(TENANT, ACTOR)})
    assert row["phase"] == "writing" and row["writer_token"]
    header = await state.conversation.threads.find_one({"_id": thread.thread_id})
    assert header["state"] == "deleted" and header["_owned_retirement"]["complete"] is False
    assert await state.conversation.messages.count_documents({"thread_id": thread.thread_id}) == 0
    with pytest.raises(ConversationStorageUnavailable):
        await delete(state, thread)
    assert len(calls) == 1
