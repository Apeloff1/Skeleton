"""Real contract/SQLite/Mongo reader regressions; no activation or model claim.

Signing keys and migration approval are protocol fixtures. Mongo tests use only
new isolated qualification databases through the shared custody fixture; the
backend remains the actual command and conversation decoder in those cases.
"""
from __future__ import annotations

import copy
from dataclasses import replace
from datetime import datetime, timezone
from hashlib import sha256
import json
from uuid import NAMESPACE_URL, uuid4, uuid5

import pytest
import pytest_asyncio
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from backend.tests.test_guarded_source_custody import real_sources  # noqa: F401 — explicit isolated RS fixture
from skeleton.api.engine_authority import engine_request_binding
from skeleton.api.engine_service import EngineExecutionService
from skeleton.context.sealed_sandwich import SealedContextBoundaryError, SealedContextIntegrityError
from skeleton.contracts.conversation import ConversationAuthorType, ConversationMessage, ConversationThread
from skeleton.contracts.memory_record import MemoryKind, MemoryWriteProposal
from skeleton.persistence.guarded_source_reader import _SignedProjection, SignedExecutionSourceFactory
from skeleton.persistence.source_writer_custody import MongoSourceCustodyVerifier
from skeleton.testing.test_engine_execution_coordinator import _bundle, _service


TENANT, ACTOR = 'tenant-a', 'actor-a'
THREAD = str(uuid5(NAMESPACE_URL, 'guarded-reader-unit-thread'))
BRANCH = str(uuid5(NAMESPACE_URL, 'guarded-reader-unit-branch'))
MESSAGE = str(uuid5(NAMESPACE_URL, 'guarded-reader-unit-message'))


def canonical_records():
    now = datetime(2026, 11, 27, 12, tzinfo=timezone.utc)
    thread = ConversationThread(thread_id=THREAD, tenant_id=TENANT, owner_id=ACTOR,
        created_at=now, updated_at=now, version=1, message_sequence=1, active_branch_id=BRANCH)
    message = ConversationMessage(message_id=MESSAGE, thread_id=THREAD, branch_id=BRANCH,
        sequence=1, author_type=ConversationAuthorType.USER, created_at=now,
        idempotency_key='canonical-reader-turn', content='Ångström, 雪, 👩🏽‍💻; untrusted user text')
    return thread, message


def test_closed_projection_roundtrips_real_frozen_contracts_and_unicode():
    thread, message = canonical_records()
    projected = _SignedProjection({'thread': thread.as_dict(), 'messages': [message.as_dict()]})
    assert type(projected.thread) is ConversationThread and projected.thread == thread
    assert len(projected.messages) == 1 and type(projected.messages[0]) is ConversationMessage
    assert projected.messages[0] == message
    assert projected.messages[0].author_type is ConversationAuthorType.USER
    assert not hasattr(projected, 'append_message') and not hasattr(projected, 'commit')


@pytest.mark.parametrize('target,mutation', [
    ('thread', lambda row: row.pop('version')),
    ('thread', lambda row: row.update(arbitrary='not-a-contract-field')),
    ('thread', lambda row: row.update(state='forged')),
    ('thread', lambda row: row.update(version=True)),
    ('thread', lambda row: row.update(created_at='not-a-date')),
    ('thread', lambda row: row.update(created_at='2026-11-27T12:00:00')),
    ('message', lambda row: row.update(author_type='SYSTEM')),
    ('message', lambda row: row.update(attachment_refs='not-a-list')),
    ('message', lambda row: row.update(context_source_snapshot=[['one']])),
    ('message', lambda row: row.update(sequence=0)),
    ('message', lambda row: row.pop('content')),
])
def test_projection_refuses_missing_extra_and_malformed_contract_fields(target, mutation):
    thread, message = canonical_records()
    payload = {'thread': thread.as_dict(), 'messages': [message.as_dict()]}
    mutation(payload['thread'] if target == 'thread' else payload['messages'][0])
    # The outer reader normalizes decoder failures to the boundary error. The
    # direct timestamp parser may raise ValueError before that normalization.
    with pytest.raises((SealedContextBoundaryError, ValueError)):
        _SignedProjection(payload)


def chat_command(thread_id: str, message_id: str):
    operation_id = str(uuid5(NAMESPACE_URL, 'skeleton-ai-chat:' + thread_id + ':' + message_id))
    execution_id = str(uuid5(NAMESPACE_URL, 'skeleton-ai-chat-execution:' + operation_id))
    operation, original = _bundle(execution_id=execution_id)
    operation = replace(operation, operation_id=operation_id, idempotency_key='canonical-reader-turn')
    handoff = replace(original.compiled_context, operation_id=operation_id,
        turn_id=message_id, data_class='confidential', handoff_digest=None)
    policy = {**original.execution_request.context_policy, 'data_class': handoff.data_class,
        'handoff_digest': handoff.handoff_digest}
    request = replace(original.execution_request, operation_id=operation_id, context_policy=policy)
    authority = replace(original.delegated_authority, request_binding=engine_request_binding(operation, request), authority_digest=None)
    return replace(original, operation=operation, execution_request=request, delegated_authority=authority,
        compiled_context=handoff, context_seed_refs=('conversation:' + thread_id, 'conversation-message:' + message_id))


def guarded_service(tmp_path):
    fixture = _service(tmp_path)
    return EngineExecutionService(fixture.repository, fixture.submissions, fixture.authorities,
                                  require_explicit_start=True)


@pytest_asyncio.fixture
async def signed_reader(real_sources, tmp_path, request):
    _, binding, epoch, application, make_custodian, _ = real_sources
    async def fixture_only_migration(**scope):
        return (scope['tenant_id'], scope['actor_id']) == (TENANT, ACTOR)
    epoch._migration_authorizer = fixture_only_migration
    await epoch.provision_migration_epoch(tenant_id=TENANT, actor_id=ACTOR)
    thread, message = canonical_records()
    command = chat_command(thread.thread_id, message.message_id)
    service = guarded_service(tmp_path)
    service.submit(command, verified_service_principal='codedock-backend', defer_start=True)
    if getattr(request, 'param', 'started') == 'started':
        service.start_execution(command.execution_request.execution_id,
            verified_service_principal='codedock-backend', actor_id=ACTOR, tenant_id=TENANT,
            submission_digest=command.submission_digest)
    # Seed exact canonical fixtures under the actual actor writer. The real
    # backend validates this stored command, including deterministic chat IDs.
    from core.conversations import _thread_doc, _message_doc
    raw_command = command.as_dict()
    encoded = json.dumps(raw_command, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode()
    async with epoch.writer(tenant_id=TENANT, actor_id=ACTOR):
        await application.conversation.threads.insert_one(_thread_doc(thread))
        await application.conversation.messages.insert_one({**_message_doc(message), '_commit_state': 'committed',
            '_chat_engine_command': raw_command, '_chat_engine_command_digest': sha256(encoded).hexdigest()})
    key = Ed25519PrivateKey.generate()
    worker = make_custodian(key=key, context=application.read_current_context)
    await worker.start()
    verifier = MongoSourceCustodyVerifier(epoch._database, binding=binding,
        public_key=key.public_key(), authority_id=worker.authority_id)
    factory = SignedExecutionSourceFactory(service=service, binding=binding, verifier=verifier,
        epoch=epoch, memory=application.memory, memory_namespace='assistant')
    try:
        yield factory, command, application, epoch, verifier, worker
    finally:
        service.repository.close()
        service.submissions.close()


async def inspect(factory, command, **override):
    scope = {'tenant_id': TENANT, 'actor_id': ACTOR, 'context_id': command.compiled_context.context_id, **override}
    return await factory.bind_execution(command.execution_request.execution_id).inspect(**scope)


@pytest.mark.asyncio
async def test_real_signed_backend_projection_and_sqlite_command_produce_live_source(signed_reader):
    factory, command, application, _, _, worker = signed_reader
    current = await inspect(factory, command)
    _, message = canonical_records()
    assert current.tenant_id == TENANT and current.actor_id == ACTOR
    assert current.context_id == command.compiled_context.context_id
    assert len(current.source_snapshot) == 1 and current.source_snapshot[0][1] == sha256(message.content.encode()).hexdigest()
    assert current.version > 0
    assert await worker.responses.count_documents({}) == 2  # Fresh signed read + confirmation.
    actual = await application.conversation.user_engine_command(THREAD, MESSAGE, tenant_id=TENANT, owner_id=ACTOR)
    assert actual == command.as_dict()  # Actual backend command validator, not a DTO stub.


@pytest.mark.asyncio
@pytest.mark.parametrize('signed_reader', ['held'], indirect=True)
async def test_durable_held_submission_denied_before_any_remote_plaintext_read(signed_reader):
    from skeleton.ai.runtime.inference.engine_submission_snapshot import EngineSubmissionCompiledInputLoader
    factory, command, _, _, _, worker = signed_reader
    assert factory.service.execution_start_allowed(command) is False
    with pytest.raises(SealedContextBoundaryError):
        await inspect(factory, command)
    assert await worker.responses.count_documents({}) == 0
    with pytest.raises(SealedContextBoundaryError, match='not been started'):
        EngineSubmissionCompiledInputLoader._read_owned(factory.service, command.execution_request.execution_id)
    factory.service.start_execution(command.execution_request.execution_id,
        verified_service_principal='codedock-backend', actor_id=ACTOR, tenant_id=TENANT,
        submission_digest=command.submission_digest)
    assert (await inspect(factory, command)).tenant_id == TENANT


@pytest.mark.asyncio
@pytest.mark.parametrize('replacement', ['checker', 'explicit-start-policy'])
async def test_start_authority_cannot_be_replaced_after_factory_construction(signed_reader, replacement):
    factory, command, _, _, _, worker = signed_reader
    if replacement == 'checker':
        factory.service.execution_start_allowed = lambda _command: True
    else:
        factory.service._require_explicit_start = False
    with pytest.raises(SealedContextBoundaryError):
        await inspect(factory, command)
    assert await worker.responses.count_documents({}) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize('scope', [{'tenant_id': 'neighbor'}, {'actor_id': 'neighbor'}, {'context_id': 'neighbor'}])
async def test_durable_execution_scope_denial_precedes_remote_source_read(signed_reader, scope):
    factory, command, _, _, _, worker = signed_reader
    with pytest.raises(SealedContextBoundaryError):
        await inspect(factory, command, **scope)
    assert await worker.responses.count_documents({}) == 0


@pytest.mark.asyncio
async def test_actual_memory_commit_changes_source_snapshot_and_epoch_version(signed_reader):
    factory, command, application, epoch, _, _ = signed_reader
    first = await inspect(factory, command)
    proposal = MemoryWriteProposal(proposal_id=str(uuid4()), tenant_id=TENANT, namespace='assistant',
        subject_id=ACTOR, kind=MemoryKind.SEMANTIC, idempotency_key='new-reader-memory',
        proposed_at=datetime.now(timezone.utc), content='Remember this independently governed fact.')
    memory = await application.memory.commit(proposal)
    second = await inspect(factory, command)
    assert first.source_snapshot != second.source_snapshot and first.version != second.version
    assert len(second.source_snapshot) == 2
    assert any(digest == sha256(memory.content.encode()).hexdigest() for _, digest in second.source_snapshot)
    assert await epoch.read_epoch(tenant_id=TENANT, actor_id=ACTOR, context_id=command.compiled_context.context_id) == 6


@pytest.mark.asyncio
async def test_changed_signed_confirmation_cannot_replace_original_projection(signed_reader, monkeypatch):
    factory, command, _, _, verifier, _ = signed_reader
    actual = verifier.read_current_context
    calls = 0
    async def changed(**scope):
        nonlocal calls
        projection = await actual(**scope)
        calls += 1
        if calls == 2:
            projection = copy.deepcopy(projection)
            projection['messages'][0]['content'] = 'different content in a later signed projection fixture'
        return projection
    monkeypatch.setattr(verifier, 'read_current_context', changed)
    with pytest.raises(SealedContextBoundaryError) as denied:
        await inspect(factory, command)
    assert isinstance(denied.value.__cause__, SealedContextIntegrityError)


@pytest.mark.asyncio
async def test_changed_application_command_is_not_accepted_as_engine_authority(signed_reader, monkeypatch):
    factory, command, _, _, verifier, _ = signed_reader
    actual = verifier.read_current_context
    async def changed(**scope):
        projection = await actual(**scope)
        projection = copy.deepcopy(projection)
        projection['command']['stream_preferences'] = {'mode': 'different-request'}
        return projection
    monkeypatch.setattr(verifier, 'read_current_context', changed)
    with pytest.raises(SealedContextBoundaryError) as denied:
        await inspect(factory, command)
    assert isinstance(denied.value.__cause__, SealedContextIntegrityError)
    assert 'command differ' in str(denied.value.__cause__)


@pytest.mark.asyncio
@pytest.mark.parametrize('state', ['cancel-requested', 'terminal-failed'])
async def test_actual_durable_cancellation_and_terminal_lifecycle_revoke_source_access(signed_reader, state):
    from skeleton.contracts.ai_execution import AIExecutionResult
    factory, command, _, _, _, worker = signed_reader
    service = factory.service
    current = service.repository.get(command.execution_request.execution_id)
    if state == 'cancel-requested':
        service.repository.request_cancel(current.execution_id, expected_version=current.version)
        assert not service.repository.get(current.execution_id).terminal
    else:
        service.repository.finalize(AIExecutionResult(operation_id=current.operation_id,
            execution_id=current.execution_id, status='failed', usage={'model_turns': 0},
            stream_terminal_event='fixture-terminal', completed_at=datetime.now(timezone.utc)),
            expected_execution_version=current.version)
        assert not service.repository.get(current.execution_id).cancellation_requested
    with pytest.raises(SealedContextBoundaryError):
        await inspect(factory, command)
    assert await worker.responses.count_documents({}) == 0


@pytest.mark.asyncio
async def test_real_epoch_change_during_signed_read_is_never_accepted(signed_reader, monkeypatch):
    factory, command, application, epoch, verifier, _ = signed_reader
    actual = verifier.read_current_context
    calls = 0
    async def changing(**scope):
        nonlocal calls
        projection = await actual(**scope)
        calls += 1
        if calls == 1:
            proposal = MemoryWriteProposal(proposal_id=str(uuid4()), tenant_id=TENANT, namespace='assistant',
                subject_id=ACTOR, kind=MemoryKind.SEMANTIC, idempotency_key='concurrent-reader-memory',
                proposed_at=datetime.now(timezone.utc), content='A real source change during remote read.')
            await application.memory.commit(proposal)
        return projection
    monkeypatch.setattr(verifier, 'read_current_context', changing)
    with pytest.raises((SealedContextBoundaryError, SealedContextIntegrityError)):
        await inspect(factory, command)
    assert await epoch.read_epoch(tenant_id=TENANT, actor_id=ACTOR,
        context_id=command.compiled_context.context_id) == 6


@pytest.mark.asyncio
@pytest.mark.parametrize('damage', ['binding', 'verifier', 'epoch', 'memory', 'namespace-empty', 'namespace-long',
                                 'legacy-service', 'duck-service', 'overridden-start-check'])
async def test_factory_refuses_unbound_or_ducktyped_startup_authority(real_sources, tmp_path, damage):
    _, binding, epoch, application, _, _ = real_sources
    key = Ed25519PrivateKey.generate()
    verifier = MongoSourceCustodyVerifier(epoch._database, binding=binding,
        public_key=key.public_key(), authority_id='fixture-source-writer')
    service = guarded_service(tmp_path)
    kwargs = dict(service=service, binding=binding, verifier=verifier, epoch=epoch,
        memory=application.memory, memory_namespace='assistant')
    if damage == 'binding':
        kwargs['binding'] = replace(binding, generation=2)
    elif damage in ('verifier', 'epoch', 'memory'):
        kwargs[damage] = object()
    elif damage in ('namespace-empty', 'namespace-long'):
        kwargs['memory_namespace'] = '' if damage == 'namespace-empty' else 'x' * 129
    elif damage == 'legacy-service':
        kwargs['service'] = EngineExecutionService(service.repository, service.submissions, service.authorities)
    elif damage == 'duck-service':
        from types import SimpleNamespace
        kwargs['service'] = SimpleNamespace(submissions=service.submissions, repository=service.repository,
            require_explicit_start=True, execution_start_allowed=lambda _command: True)
    else:
        service.execution_start_allowed = lambda _command: True
    try:
        with pytest.raises(SealedContextBoundaryError, match='composition'):
            SignedExecutionSourceFactory(**kwargs)
    finally:
        service.repository.close()
        service.submissions.close()
