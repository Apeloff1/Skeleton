"""Real source/SQLite/governance writeback protocol regressions.

The signing key, delivery-review digest and migration approval are explicit
protocol fixtures. These cases exercise the real delegated writer and fenced
Mongo mutation; they do not qualify a reviewer/model or declare deployment
readiness. Only the isolated qualification databases from ``real_sources``
are modified.
"""
from __future__ import annotations

import asyncio
import copy
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime, timezone
from hashlib import sha256
import json
from types import SimpleNamespace
from uuid import NAMESPACE_URL, uuid4, uuid5

import pytest
import pytest_asyncio
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from backend.tests.test_engine_cross_service_closure import _context
from backend.tests.test_guarded_source_custody import real_sources  # noqa: F401
from core.engine_client import command_from_context
from skeleton.api.engine_authority import EngineAuthorityRegistry, EngineServiceGrant
from skeleton.api.engine_service import EngineExecutionService, SQLiteEngineSubmissionStore
from skeleton.contracts.conversation import ConversationAuthorType, ConversationMessage, ConversationThread
from skeleton.intelligence.admission_runtime import AdmissionRuntime
from skeleton.intelligence.quota import TenantQuota, TenantQuotaLedger
from skeleton.memory.writeback import AsyncGovernedMemoryWriter
from skeleton.persistence.execution_repository import SQLiteExecutionRepository
from skeleton.persistence.mongo_source_epoch import DeliveryAuthorizationReceipt, MongoSourceEpochError, _delivery_hash
from skeleton.persistence.source_writer_custody import MongoSourceCustodyVerifier, MongoSourceWriterCustodian, SourceCustodyError
from skeleton.vault.governance_registry import GovernanceRegistry


TENANT, ACTOR, NAMESPACE = "tenant", "owner", "assistant"
OUTPUT = "  Ångström, 雪, 👩🏽‍💻\nThe exact reviewed answer.  "


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii")


@pytest_asyncio.fixture
async def memory_writeback(real_sources, tmp_path):
    from core.conversations import _message_doc, _thread_doc
    from core.source_writer_custody import ReviewedMemoryWriteback
    from skeleton.persistence.source_writer_custody import DelegatedCanonicalMemoryWriter

    _, binding, epoch, application, _, _ = real_sources
    now = datetime.now(timezone.utc)
    thread_id, message_id, branch_id = (str(uuid4()) for _ in range(3))
    thread = ConversationThread(thread_id=thread_id, tenant_id=TENANT, owner_id=ACTOR,
        created_at=now, updated_at=now, version=1, message_sequence=1,
        active_branch_id=branch_id, data_class="internal")
    message = ConversationMessage(message_id=message_id, thread_id=thread_id,
        branch_id=branch_id, sequence=1, author_type=ConversationAuthorType.USER,
        created_at=now, idempotency_key="reviewed-memory-turn", content="Remember this answer.",
        data_class="internal")
    operation_id = str(uuid5(NAMESPACE_URL, "skeleton-ai-chat:" + thread_id + ":" + message_id))
    execution_id = str(uuid5(NAMESPACE_URL, "skeleton-ai-chat-execution:" + operation_id))
    context = _context(tenant_id=TENANT, operation_id=operation_id,
        execution_id=execution_id, turn_id=message_id)
    command = command_from_context(context=context, actor_id=ACTOR,
        capability="assistant.chat", idempotency_key=message.idempotency_key,
        instructions="Follow canonical instructions.", prompt=message.content,
        verification_profile="assistant_proposal", service_principal="codedock-backend",
        context_seed_refs=("conversation:" + thread_id, "conversation-message:" + message_id),
        memory_write_intent={"subject_id": ACTOR, "namespace": NAMESPACE,
            "kind": "semantic", "content_from": "verified_final_output",
            "idempotency_key": "chat-memory:" + thread_id + ":" + message_id + ":semantic",
            "provenance_refs": ["conversation:" + thread_id,
                "conversation-message:" + message_id, "user-policy:verified-response-memory"]})

    ledger = TenantQuotaLedger()
    ledger.configure(TENANT, TenantQuota(window_id="reviewed-memory-protocol",
        max_operations=100, max_input_tokens=1_000_000, max_output_tokens=1_000_000,
        max_cost_usd=100, max_tool_calls=100, max_artifact_bytes=1_000_000_000,
        max_storage_bytes=1_000_000_000, max_concurrent_operations=8))
    admission = AdmissionRuntime(quota_ledger=ledger)
    authorities = EngineAuthorityRegistry([EngineServiceGrant(
        service_principal="codedock-backend", tenant_ids=frozenset({TENANT}),
        capabilities=frozenset({"assistant.chat"}), scopes=frozenset({
            "engine:submit", "engine:read", "engine:cancel", "engine:events",
            "engine:approve", "engine:memory"}))])
    service = EngineExecutionService(SQLiteExecutionRepository(tmp_path / "memory-executions.sqlite3"),
        SQLiteEngineSubmissionStore(tmp_path / "memory-submissions.sqlite3"), authorities,
        admission_runtime=admission, require_explicit_start=True)
    service.submit(command, verified_service_principal="codedock-backend", defer_start=True)
    service.start_execution(execution_id, verified_service_principal="codedock-backend",
        tenant_id=TENANT, actor_id=ACTOR, submission_digest=command.submission_digest)
    raw = command.as_dict()
    encoded = json.dumps(raw, sort_keys=True, separators=(",", ":"),
        ensure_ascii=False, allow_nan=False).encode()
    async with epoch.writer(tenant_id=TENANT, actor_id=ACTOR):
        await application.conversation.threads.insert_one(_thread_doc(thread))
        await application.conversation.messages.insert_one({**_message_doc(message),
            "_commit_state": "committed", "_chat_engine_command": raw,
            "_chat_engine_command_digest": sha256(encoded).hexdigest(),
            "_chat_dispatch": {"state": "admitted", "cancel_requested": False}})

    governance = GovernanceRegistry()
    writer = AsyncGovernedMemoryWriter(application.memory, governance=governance,
        admission_runtime=admission)
    handler = ReviewedMemoryWriteback(conversation=application.conversation,
        repository=application.memory, writer=writer, epoch=epoch, binding=binding)
    key = Ed25519PrivateKey.generate()
    worker = MongoSourceWriterCustodian(epoch._database, binding=binding,
        private_key=key, authority_id="reviewed-memory-writer", epoch=epoch,
        inventory_reader=application.verify_inventory,
        context_reader=application.read_current_context, memory_writer=handler)
    await worker.start()
    verifier = MongoSourceCustodyVerifier(epoch._database, binding=binding,
        public_key=key.public_key(), authority_id=worker.authority_id)
    delegated = DelegatedCanonicalMemoryWriter(verifier=verifier, service=service, epoch=epoch)
    state = SimpleNamespace(binding=binding, epoch=epoch, application=application,
        command=command, request=command.execution_request, service=service,
        governance=governance, ledger=ledger, writer=writer, handler=handler,
        worker=worker, verifier=verifier, delegated=delegated, output=OUTPUT)
    try:
        yield state
    finally:
        await worker.close()
        service.repository.close()
        service.submissions.close()


async def _authorize(state, *, output=OUTPUT):
    request = state.request
    epoch = await state.epoch.read_epoch(tenant_id=TENANT, actor_id=ACTOR,
        context_id=request.context_policy["context_id"])
    native = "d" * 64
    identity = dict(execution_id=request.execution_id, tenant_id=TENANT, actor_id=ACTOR,
        context_id=request.context_policy["context_id"], request_digest=native,
        source_binding_sha256=state.binding.digest)
    digest = sha256(b"skeleton.execution-delivery-request.v2\0" + _canonical(identity)).hexdigest()
    return await state.verifier.authorize_delivery(tenant_id=TENANT, actor_id=ACTOR,
        context_id=request.context_policy["context_id"], epoch=epoch,
        request_sha256=digest, output_sha256=sha256(output.encode()).hexdigest(),
        reviewer_generation_sha256="e" * 64, execution_id=request.execution_id,
        native_request_sha256=native)


async def _records(state):
    return await state.application.memory.list_subject(tenant_id=TENANT,
        namespace=NAMESPACE, subject_id=ACTOR)


def _write_request(state, authorization):
    """The same closed intent the actual delegate sends to its custodian."""
    from skeleton.persistence.source_writer_custody import reviewed_memory_request

    intent = dict(state.request.context_policy["memory_write_intent"])
    return reviewed_memory_request({"schema": "skeleton.reviewed-memory-request.v2",
        "execution_id": state.request.execution_id,
        "operation_id": state.command.operation.operation_id,
        "turn_id": state.command.compiled_context.turn_id,
        "command_sha256": state.command.command_digest,
        "native_request_sha256": "d" * 64, "output": OUTPUT,
        "output_sha256": authorization.output_sha256, "intent": intent,
        "intent_sha256": sha256(_canonical(intent)).hexdigest(),
        "delivery_authorization": authorization.to_wire()})


async def _backend_write(state, authorization, *, request=None, context_id=None):
    return await state.handler(tenant_id=TENANT, actor_id=ACTOR,
        context_id=context_id or state.request.context_policy["context_id"],
        expected_epoch=authorization.source_epoch, challenge_nonce="a" * 64,
        request=_write_request(state, authorization) if request is None else request)


@pytest.mark.asyncio
async def test_actual_delegated_writer_preserves_exact_reviewed_bytes_and_advances_one_fence(memory_writeback):
    from skeleton.api.server import ServerState

    state = memory_writeback
    authorization = await _authorize(state)
    runtime = ServerState()
    runtime.canonical_memory_writer = state.delegated
    bindings = await runtime.bind_verified_memory_finalization(state.request, OUTPUT, {})
    records = await _records(state)
    assert len(records) == 1 and records[0].content == OUTPUT
    assert bindings.memory_refs == ("memory:" + records[0].memory_id,)
    assert records[0].source_operation_id == state.command.operation.operation_id
    assert state.governance.lifecycle.get(records[0].memory_id)["state"] == "active"
    assert state.ledger.snapshot(TENANT)["metered_by_category"]["storage"]["storage_bytes"] > 0
    row = await state.epoch._collection.find_one({"_id": state.epoch._key(TENANT, ACTOR)})
    assert row["phase"] == "stable" and row["epoch"] == authorization.source_epoch + 2
    assert row["delivery_sequence"] == authorization.delivery_sequence
    assert row["delivery_authorizations"] == {}
    assert await state.worker.challenges.count_documents({"operation": "memory_commit", "state": "consumed"}) == 1
    consumed = await state.worker.challenges.find_one({"operation": "memory_commit", "state": "consumed"})
    with pytest.raises(SourceCustodyError):
        await state.worker._respond(consumed)
    assert len(await _records(state)) == 1


@pytest.mark.asyncio
async def test_protected_engine_cannot_construct_a_local_memory_writer():
    from skeleton.api.server import ServerState

    runtime = ServerState()
    runtime._trusted_guarded_stack = object()
    with pytest.raises(RuntimeError, match="protected memory"):
        await runtime.bind_canonical_memory_writer()
    assert runtime.canonical_memory_writer is None
    assert runtime.canonical_memory_repository is None
    assert runtime.canonical_memory_mongo_client is None


@pytest.mark.asyncio
async def test_protected_finalization_rejects_actual_local_writer(memory_writeback):
    from skeleton.api.server import ServerState

    state = memory_writeback
    runtime = ServerState()
    runtime._trusted_guarded_stack = object()
    runtime.canonical_memory_writer = state.writer
    with pytest.raises(RuntimeError, match="exact backend delegate"):
        await runtime.bind_verified_memory_finalization(state.request, OUTPUT, {})
    assert await _records(state) == ()
    with pytest.raises(RuntimeError, match="delegate changed"):
        await runtime.bind_canonical_memory_writer()


@pytest.mark.asyncio
async def test_reviewed_append_preserves_existing_governed_memory_and_history(memory_writeback):
    from skeleton.contracts.memory_record import MemoryKind, MemoryWriteProposal

    state = memory_writeback
    proposal = MemoryWriteProposal(proposal_id=str(uuid4()), tenant_id=TENANT,
        namespace=NAMESPACE, subject_id=ACTOR, kind=MemoryKind.PREFERENCE,
        idempotency_key="existing-user-preference", proposed_at=datetime.now(timezone.utc),
        content="The user already prefers concrete examples.",
        provenance_refs=("user-policy:existing-preference",),
        source_operation_id=state.command.operation.operation_id)
    state.writer.stage(proposal)
    prior = await state.writer.commit(proposal.proposal_id)
    prior_wire = prior.as_dict()
    authorization = await _authorize(state)
    bindings = await state.delegated.finalize(state.request, OUTPUT, {})
    records = await _records(state)
    assert len(records) == 2
    assert (await state.application.memory.get(prior.memory_id,
        tenant_id=TENANT, namespace=NAMESPACE)).as_dict() == prior_wire
    written = next(record for record in records if record.memory_id != prior.memory_id)
    assert written.content == OUTPUT and bindings.memory_refs == ("memory:" + written.memory_id,)
    assert await state.application.memory.revisions.count_documents({"memory_id": prior.memory_id}) == 1
    assert await state.application.memory.projection_outbox.count_documents({"memory_id": prior.memory_id}) == 1
    assert state.governance.lifecycle.get(prior.memory_id)["state"] == "active"
    assert await state.epoch.read_epoch(tenant_id=TENANT, actor_id=ACTOR,
        context_id=state.request.context_policy["context_id"]) == authorization.source_epoch + 2


@pytest.mark.asyncio
@pytest.mark.parametrize("output", [OUTPUT + "changed", OUTPUT.strip()])
async def test_output_or_whitespace_change_cannot_persist_unreviewed_bytes(memory_writeback, output):
    state = memory_writeback
    authorization = await _authorize(state)
    with pytest.raises((SourceCustodyError, MongoSourceEpochError, RuntimeError)):
        await state.delegated.finalize(state.request, output, {})
    assert await _records(state) == ()
    assert await state.epoch.read_epoch(tenant_id=TENANT, actor_id=ACTOR,
        context_id=state.request.context_policy["context_id"]) == authorization.source_epoch


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["actor", "namespace", "operation"])
async def test_changed_request_cannot_reuse_immutable_memory_authority(memory_writeback, change):
    state = memory_writeback
    await _authorize(state)
    request = state.request
    if change == "operation":
        request = replace(request, operation_id=str(uuid4()))
    else:
        policy = dict(request.context_policy)
        intent = dict(policy["memory_write_intent"])
        intent["subject_id" if change == "actor" else "namespace"] = "neighbor"
        policy["memory_write_intent"] = intent
        request = replace(request, context_policy=policy)
    with pytest.raises((SourceCustodyError, MongoSourceEpochError, RuntimeError)):
        await state.delegated.finalize(request, OUTPUT, {})
    assert await _records(state) == ()


@pytest.mark.asyncio
@pytest.mark.parametrize("dispatch", [None,
    {"state": "ready", "cancel_requested": False},
    {"state": "withdrawn", "cancel_requested": False},
    {"state": "admitted", "cancel_requested": True}])
async def test_backend_requires_current_admitted_uncancelled_user_turn(memory_writeback, dispatch):
    state = memory_writeback
    authorization = await _authorize(state)
    # Deliberate raw fixture corruption leaves the epoch unchanged to prove the
    # backend still checks canonical admission rather than trusting the proof.
    update = ({"$unset": {"_chat_dispatch": ""}} if dispatch is None
        else {"$set": {"_chat_dispatch": dispatch}})
    await state.application.conversation.messages.update_one(
        {"_id": state.command.compiled_context.turn_id}, update)
    with pytest.raises(SourceCustodyError):
        await _backend_write(state, authorization)
    assert await _records(state) == ()
    assert await state.epoch.read_epoch(tenant_id=TENANT, actor_id=ACTOR,
        context_id=state.request.context_policy["context_id"]) == authorization.source_epoch


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["native", "context"])
async def test_backend_refuses_native_or_context_identity_substitution(memory_writeback, change):
    state = memory_writeback
    authorization = await _authorize(state)
    wire = _write_request(state, authorization)
    if change == "native":
        wire["native_request_sha256"] = "f" * 64
    with pytest.raises(SourceCustodyError):
        await _backend_write(state, authorization, request=wire,
            context_id="foreign-context" if change == "context" else None)
    assert await _records(state) == ()
    assert await state.epoch.read_epoch(tenant_id=TENANT, actor_id=ACTOR,
        context_id=state.request.context_policy["context_id"]) == authorization.source_epoch


@pytest.mark.asyncio
async def test_backend_writer_cas_rejects_source_transition_after_preliminary_checks(memory_writeback, monkeypatch):
    state = memory_writeback
    authorization = await _authorize(state)
    original = state.epoch.writer
    attempts = []
    @asynccontextmanager
    async def concurrent_source_write(*, tenant_id, actor_id, expected_epoch=None,
                                      delivery_authorization=None):
        if expected_epoch is not None:
            attempts.append(expected_epoch)
            async with original(tenant_id=tenant_id, actor_id=actor_id):
                pass
        async with original(tenant_id=tenant_id, actor_id=actor_id,
            expected_epoch=expected_epoch, delivery_authorization=delivery_authorization):
            yield
    monkeypatch.setattr(state.epoch, "writer", concurrent_source_write)
    with pytest.raises(MongoSourceEpochError):
        await _backend_write(state, authorization)
    assert attempts == [authorization.source_epoch]
    assert await _records(state) == ()
    assert await state.epoch.read_epoch(tenant_id=TENANT, actor_id=ACTOR,
        context_id=state.request.context_policy["context_id"]) == authorization.source_epoch + 2


@pytest.mark.asyncio
async def test_intervening_source_epoch_change_denies_writeback_without_new_write(memory_writeback):
    state = memory_writeback
    authorization = await _authorize(state)
    async with state.epoch.writer(tenant_id=TENANT, actor_id=ACTOR):
        pass
    with pytest.raises((SourceCustodyError, MongoSourceEpochError, RuntimeError)):
        await state.delegated.finalize(state.request, OUTPUT, {})
    assert await _records(state) == ()
    assert await state.epoch.read_epoch(tenant_id=TENANT, actor_id=ACTOR,
        context_id=state.request.context_policy["context_id"]) == authorization.source_epoch + 2


@pytest.mark.asyncio
async def test_replaced_held_start_authority_cannot_delegate_memory(memory_writeback, monkeypatch):
    state = memory_writeback
    await _authorize(state)
    monkeypatch.setattr(state.service, "execution_start_allowed", lambda _command: True)
    with pytest.raises((SourceCustodyError, MongoSourceEpochError, RuntimeError)):
        await state.delegated.finalize(state.request, OUTPUT, {})
    assert await _records(state) == ()


@pytest.mark.asyncio
async def test_successful_writeback_cannot_replay_the_reviewed_authority(memory_writeback):
    state = memory_writeback
    authorization = await _authorize(state)
    await state.delegated.finalize(state.request, OUTPUT, {})
    with pytest.raises((SourceCustodyError, MongoSourceEpochError, RuntimeError)):
        await state.delegated.finalize(state.request, OUTPUT, {})
    assert len(await _records(state)) == 1
    assert await state.epoch.read_epoch(tenant_id=TENANT, actor_id=ACTOR,
        context_id=state.request.context_policy["context_id"]) == authorization.source_epoch + 2


@pytest.mark.asyncio
async def test_public_receipt_hash_cannot_forge_actual_delivery_authorization(memory_writeback):
    state = memory_writeback
    original = await _authorize(state)
    material = original.to_wire() | {"output_sha256": "f" * 64}
    material.pop("authorization_sha256")
    forged = DeliveryAuthorizationReceipt.from_wire(material | {"authorization_sha256": _delivery_hash(material)})
    with pytest.raises(MongoSourceEpochError):
        async with state.epoch.writer(tenant_id=TENANT, actor_id=ACTOR,
            expected_epoch=original.source_epoch, delivery_authorization=forged):
            pytest.fail("A public hash is not an observed durable delivery receipt")
    assert await _records(state) == ()
    assert await state.epoch.read_epoch(tenant_id=TENANT, actor_id=ACTOR,
        context_id=state.request.context_policy["context_id"]) == original.source_epoch


@pytest.mark.asyncio
async def test_ambiguous_actual_memory_write_keeps_writer_held_and_never_returns_success(memory_writeback, monkeypatch):
    state = memory_writeback
    authorization = await _authorize(state)
    original = state.application.memory.records.insert_one
    calls = []
    async def lose_acknowledgement(document, *args, **kwargs):
        calls.append(document["memory_id"])
        await original(document, *args, **kwargs)
        raise TimeoutError("protocol fixture: actual write acknowledged ambiguously")
    monkeypatch.setattr(state.application.memory.records, "insert_one", lose_acknowledgement)
    with pytest.raises((SourceCustodyError, MongoSourceEpochError, RuntimeError)):
        await state.delegated.finalize(state.request, OUTPUT, {})
    assert len(calls) == 1
    assert await state.application.memory.records.count_documents({"subject_id": ACTOR}) == 1
    row = await state.epoch._collection.find_one({"_id": state.epoch._key(TENANT, ACTOR)})
    assert row["phase"] == "writing" and row["epoch"] == authorization.source_epoch + 1
    assert row["writer_token"]
    with pytest.raises(MongoSourceEpochError):
        await state.epoch.read_epoch(tenant_id=TENANT, actor_id=ACTOR,
            context_id=state.request.context_policy["context_id"])
    assert await state.worker.responses.count_documents({"payload.challenge.operation": "memory_commit"}) == 0


@pytest.mark.asyncio
async def test_cancelled_backend_callback_retains_lease_until_actual_write_drains(memory_writeback, monkeypatch):
    state = memory_writeback
    authorization = await _authorize(state)
    entered, release = asyncio.Event(), asyncio.Event()
    original = state.application.memory.records.insert_one
    async def hold_actual_acknowledgement(document, *args, **kwargs):
        acknowledged = await original(document, *args, **kwargs)
        entered.set()
        await release.wait()
        return acknowledged
    monkeypatch.setattr(state.application.memory.records, "insert_one", hold_actual_acknowledgement)
    operation = asyncio.create_task(state.handler(tenant_id=TENANT, actor_id=ACTOR,
        context_id=state.request.context_policy["context_id"],
        expected_epoch=authorization.source_epoch, challenge_nonce="a" * 64,
        request=_write_request(state, authorization)))
    try:
        await asyncio.wait_for(entered.wait(), timeout=3)
        operation.cancel()
        # Crossing one scheduling turn lets the cancellation reach the handler.
        # The physical Mongo operation still owns the writer while blocked.
        await asyncio.sleep(0)
        assert not operation.done()
        row = await state.epoch._collection.find_one({"_id": state.epoch._key(TENANT, ACTOR)})
        assert row["phase"] == "writing" and row["epoch"] == authorization.source_epoch + 1
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(operation, timeout=3)
        row = await state.epoch._collection.find_one({"_id": state.epoch._key(TENANT, ACTOR)})
        assert row["phase"] == "writing" and row["writer_token"]
        assert await state.application.memory.records.count_documents({"subject_id": ACTOR}) == 1
        assert await state.worker.responses.count_documents({"payload.challenge.operation": "memory_commit"}) == 0
    finally:
        release.set()
        await asyncio.gather(operation, return_exceptions=True)


@pytest.mark.asyncio
async def test_cancellation_during_source_read_drains_without_starting_memory_mutation(memory_writeback, monkeypatch):
    state = memory_writeback
    authorization = await _authorize(state)
    entered, release = asyncio.Event(), asyncio.Event()
    original = state.application.conversation.messages.find_one
    calls = []
    async def hold_first_actual_read(*args, **kwargs):
        observed = await original(*args, **kwargs)
        calls.append(observed)
        if len(calls) == 1:
            entered.set()
            await release.wait()
        return observed
    monkeypatch.setattr(state.application.conversation.messages, "find_one", hold_first_actual_read)
    operation = asyncio.create_task(_backend_write(state, authorization))
    try:
        await asyncio.wait_for(entered.wait(), timeout=3)
        operation.cancel()
        await asyncio.sleep(0)
        assert not operation.done()
        assert await state.epoch.read_epoch(tenant_id=TENANT, actor_id=ACTOR,
            context_id=state.request.context_policy["context_id"]) == authorization.source_epoch
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(operation, timeout=3)
        assert await _records(state) == ()
        assert state.writer.staged_ids() == ()
        assert await state.epoch.read_epoch(tenant_id=TENANT, actor_id=ACTOR,
            context_id=state.request.context_policy["context_id"]) == authorization.source_epoch
    finally:
        release.set()
        await asyncio.gather(operation, return_exceptions=True)


@pytest.mark.asyncio
async def test_tampered_signed_memory_transition_cannot_finalize_or_replay(memory_writeback, monkeypatch):
    state = memory_writeback
    authorization = await _authorize(state)
    original = state.worker.responses.insert_one
    async def corrupt_published_transition(document, *args, **kwargs):
        document = copy.deepcopy(document)
        if document["payload"]["challenge"]["operation"] == "memory_commit":
            document["payload"]["memory_receipt"]["source_epoch_after"] += 2
        return await original(document, *args, **kwargs)
    monkeypatch.setattr(state.worker.responses, "insert_one", corrupt_published_transition)
    with pytest.raises(SourceCustodyError):
        await state.delegated.finalize(state.request, OUTPUT, {})
    # Acknowledged canonical memory is preserved despite the rejected transport
    # receipt. The consumer cannot turn uncertainty into a second write.
    assert len(await _records(state)) == 1
    with pytest.raises(SourceCustodyError):
        await state.delegated.finalize(state.request, OUTPUT, {})
    assert await state.epoch.read_epoch(tenant_id=TENANT, actor_id=ACTOR,
        context_id=state.request.context_policy["context_id"]) == authorization.source_epoch + 2
    assert await state.worker.challenges.count_documents({"operation": "memory_commit", "state": "consumed"}) == 0
