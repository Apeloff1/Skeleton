"""Real contract/SQLite/Mongo reader regressions; no activation or model claim.

Signing keys and migration approval are protocol fixtures. Mongo tests use only
new isolated qualification databases through the shared custody fixture; the
backend remains the actual command and conversation decoder in those cases.
"""
from __future__ import annotations

import copy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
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


def chat_command(thread_id: str, message_id: str, *, context=None):
    operation_id = str(uuid5(NAMESPACE_URL, 'skeleton-ai-chat:' + thread_id + ':' + message_id))
    execution_id = str(uuid5(NAMESPACE_URL, 'skeleton-ai-chat-execution:' + operation_id))
    if context is not None:
        from core.engine_client import command_from_context
        return command_from_context(context=context, actor_id=ACTOR, capability='assistant.chat',
            idempotency_key='canonical-reader-turn', instructions='Fixture independently pinned policy.',
            prompt=canonical_records()[1].content, verification_profile='assistant_proposal',
            context_seed_refs=('conversation:' + thread_id, 'conversation-message:' + message_id))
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
    config = getattr(request, 'param', 'started')
    source_binding, policies, context = None, (), None
    thread_seeded, attachment_dependencies = False, []
    if type(config) is dict:
        from skeleton.context.compiler import ContextCompiler
        from skeleton.context.instruction_policy import CHAT_EVIDENCE_POLICY, InstructionPolicy
        from skeleton.context.sources import artifact_segment, conversation_message_segment, memory_record_segment
        from skeleton.contracts.context import ContextBudget
        from core.chat_sessions import prepare_metadata
        selected = await application.memory.commit(MemoryWriteProposal(
            proposal_id=str(uuid4()), tenant_id=TENANT, namespace='project', subject_id=ACTOR,
            kind=MemoryKind.SEMANTIC, idempotency_key='selected-reader-memory',
            proposed_at=datetime.now(timezone.utc), content='Actual selected canonical evidence.'))
        request_context = 'Persisted original context: 雪 and Ångström.'
        message = replace(message, attachment_refs=('chat-request-sha256:' + 'd' * 64,
            'chat-prepared-execution:v1', 'ephemeral-context-sha256:' + sha256(request_context.encode()).hexdigest()))
        primary = InstructionPolicy(policy_id='fixture.reader', version='1',
            instructions='Fixture independently pinned policy.')
        policies = (primary, CHAT_EVIDENCE_POLICY)
        segments = tuple(policy.to_segment(tenant_id=TENANT, purpose='model-inference',
            created_at=message.created_at, mandatory=True) for policy in policies)
        segments += (conversation_message_segment(thread, message, purpose='model-inference'),
            memory_record_segment(selected, tenant_id=TENANT, purpose='model-inference'),
            artifact_segment(artifact_id='chat-context:' + message.message_id, content=request_context,
                tenant_id=TENANT, purpose='model-inference', created_at=message.created_at,
                data_class=thread.data_class, retention_class='ephemeral-chat-context', priority=600, relevance=0.8))
        if config.get('attachment'):
            from skeleton.testing.test_guarded_attachment_record import attachment_row
            from core.chat_attachments import resolve_attachment_context
            from core.conversations import _thread_doc
            original_attachment = attachment_row(tenant_id=TENANT, owner_id=ACTOR, thread_id=THREAD)
            async with epoch.writer(tenant_id=TENANT, actor_id=ACTOR):
                await application.conversation.threads.insert_one(_thread_doc(thread))
                await application.attachment_owner.collection.insert_one(original_attachment)
            thread_seeded = True
            attachment_ref = 'chat-attachment://' + original_attachment['attachment_id']
            message = replace(message, attachment_refs=(*message.attachment_refs, attachment_ref))
            original_resolution = await resolve_attachment_context(thread_id=THREAD, tenant_id=TENANT,
                owner_id=ACTOR, attachment_refs=(attachment_ref,), created_at=message.created_at,
                valid_through=datetime.now(timezone.utc) + timedelta(minutes=5))
            segments += original_resolution.segments
            attachment_dependencies.append({'thread_id': THREAD, 'attachment_ref': attachment_ref,
                'source_snapshot': [[segment.segment_id, segment.content_digest] for segment in original_resolution.segments]})
        operation_id = str(uuid5(NAMESPACE_URL, 'skeleton-ai-chat:' + thread.thread_id + ':' + message.message_id))
        execution_id = str(uuid5(NAMESPACE_URL, 'skeleton-ai-chat-execution:' + operation_id))
        context = ContextCompiler().compile(operation_id=operation_id, execution_id=execution_id,
            turn_id=message.message_id, tenant_id=TENANT, purpose='model-inference',
            budget=ContextBudget(16000, 1024, 0, 1024, 256, 4000, 1 if config.get('omitted') else 4000, 4000),
            segments=segments, compiled_at=message.created_at)
        if config.get('bound', True):
            source_binding = {'schema': 'skeleton.guarded-chat-source-inputs.v1',
                'request_context': request_context, 'memory': [{'namespace': selected.namespace,
                'memory_id': selected.memory_id, 'version': selected.version,
                'payload_digest': selected.payload_digest}]}
            if config.get('attachment'):
                source_binding.update(schema='skeleton.guarded-chat-source-inputs.v2', attachments=[{
                    'attachment_id': original_attachment['attachment_id'], 'identity_digest': original_attachment['identity_digest']}])
    command = chat_command(thread.thread_id, message.message_id, context=context)
    service = guarded_service(tmp_path)
    service.submit(command, verified_service_principal='codedock-backend', defer_start=True)
    if config != 'held':
        service.start_execution(command.execution_request.execution_id,
            verified_service_principal='codedock-backend', actor_id=ACTOR, tenant_id=TENANT,
            submission_digest=command.submission_digest)
    # Seed exact canonical fixtures under the actual actor writer. The real
    # backend validates this stored command, including deterministic chat IDs.
    from core.conversations import _thread_doc, _message_doc
    raw_command = command.as_dict()
    encoded = json.dumps(raw_command, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode()
    private_metadata = {}
    if type(config) is dict:
        private_metadata['_chat_execution'] = prepare_metadata(command, request_digest='d' * 64,
            dependencies={'memory': [{'namespace': selected.namespace, 'memory_id': selected.memory_id,
                'version': selected.version, 'payload_digest': selected.payload_digest}],
                **({'guarded_source_inputs': source_binding} if source_binding is not None else {})})
        if attachment_dependencies:
            private_metadata['_chat_execution'] = prepare_metadata(command, request_digest='d' * 64,
                dependencies={**private_metadata['_chat_execution']['dependencies'], 'attachments': attachment_dependencies})
    async with epoch.writer(tenant_id=TENANT, actor_id=ACTOR):
        if not thread_seeded:
            await application.conversation.threads.insert_one(_thread_doc(thread))
        await application.conversation.messages.insert_one({**_message_doc(message), '_commit_state': 'committed',
            '_chat_engine_command': raw_command, '_chat_engine_command_digest': sha256(encoded).hexdigest(),
            **private_metadata})
    key = Ed25519PrivateKey.generate()
    worker = make_custodian(key=key, context=application.read_current_context)
    await worker.start()
    verifier = MongoSourceCustodyVerifier(epoch._database, binding=binding,
        public_key=key.public_key(), authority_id=worker.authority_id)
    factory = SignedExecutionSourceFactory(service=service, binding=binding, verifier=verifier,
        epoch=epoch, memory=application.memory, memory_namespace='assistant', instruction_policies=policies)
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
async def test_unselected_actual_memory_commit_preserves_candidates_and_changes_epoch_version(signed_reader):
    factory, command, application, epoch, _, _ = signed_reader
    first = await inspect(factory, command)
    proposal = MemoryWriteProposal(proposal_id=str(uuid4()), tenant_id=TENANT, namespace='assistant',
        subject_id=ACTOR, kind=MemoryKind.SEMANTIC, idempotency_key='new-reader-memory',
        proposed_at=datetime.now(timezone.utc), content='Remember this independently governed fact.')
    memory = await application.memory.commit(proposal)
    second = await inspect(factory, command)
    assert first.source_snapshot == second.source_snapshot and first.version != second.version
    assert len(second.source_snapshot) == 1
    assert all(digest != sha256(memory.content.encode()).hexdigest() for _, digest in second.source_snapshot)
    assert await epoch.read_epoch(tenant_id=TENANT, actor_id=ACTOR, context_id=command.compiled_context.context_id) == 6


@pytest.mark.asyncio
@pytest.mark.parametrize('signed_reader', [{'bound': True}], indirect=True)
async def test_real_selected_namespace_memory_and_persisted_context_match_actual_compiler(signed_reader, monkeypatch):
    factory, command, application, _, _, _ = signed_reader
    async def never_scan(**scope):
        pytest.fail('current selection must never enumerate subject memories')
    monkeypatch.setattr(application.memory, 'list_subject_for_context', never_scan)
    current = await inspect(factory, command)
    assert current.source_snapshot == command.compiled_context.source_snapshot
    assert len(current.source_snapshot) == 5  # Conversation, two policies, selected memory, retained context.
    proposal = MemoryWriteProposal(proposal_id=str(uuid4()), tenant_id=TENANT, namespace='project',
        subject_id=ACTOR, kind=MemoryKind.SEMANTIC, idempotency_key='unselected-same-namespace',
        proposed_at=datetime.now(timezone.utc), content='An unrelated durable memory must stay outside this request.')
    await application.memory.commit(proposal)
    later = await inspect(factory, command)
    assert later.source_snapshot == current.source_snapshot and later.version != current.version


@pytest.mark.asyncio
@pytest.mark.parametrize('signed_reader', [{'bound': False}], indirect=True)
async def test_missing_legacy_binding_never_reconstructs_optional_content_from_handoff(signed_reader):
    from skeleton.ai.runtime.inference.engine_submission_snapshot import EngineSubmissionCompiledInputLoader
    factory, command, _, _, _, _ = signed_reader
    current = await inspect(factory, command)
    assert len(current.source_snapshot) == 2  # Primary policy plus canonical conversation only.
    bridge = EngineSubmissionCompiledInputLoader(service=factory.service,
        execution_id=command.execution_request.execution_id, native_request_digest='a' * 64,
        source_authority=factory.bind_execution(command.execution_request.execution_id))
    with pytest.raises(SealedContextIntegrityError, match='custody'):
        await bridge.read(tenant_id=TENANT, context_id=command.compiled_context.context_id, request_digest='a' * 64)


@pytest.mark.asyncio
@pytest.mark.parametrize('signed_reader', [{'bound': True}], indirect=True)
async def test_changed_signed_source_input_confirmation_denies_original_candidate_read(signed_reader, monkeypatch):
    factory, command, _, _, verifier, _ = signed_reader
    actual, calls = verifier.read_current_context, 0
    async def changed(**scope):
        nonlocal calls
        projection = await actual(**scope)
        calls += 1
        if calls == 2:
            projection = copy.deepcopy(projection)
            projection['source_inputs']['request_context'] = 'different canonical plaintext fixture'
        return projection
    monkeypatch.setattr(verifier, 'read_current_context', changed)
    with pytest.raises(SealedContextBoundaryError) as denied:
        await inspect(factory, command)
    assert isinstance(denied.value.__cause__, SealedContextIntegrityError)


@pytest.mark.asyncio
@pytest.mark.parametrize('signed_reader', [{'bound': True}], indirect=True)
@pytest.mark.parametrize('damage', ['version', 'actor'])
async def test_actual_selected_memory_revision_or_actor_change_denies_signed_source(signed_reader, damage):
    factory, command, application, epoch, _, _ = signed_reader
    metadata = await application.conversation.chat_execution(THREAD, MESSAGE, tenant_id=TENANT, owner_id=ACTOR)
    pin = metadata['dependencies']['guarded_source_inputs']['memory'][0]
    if damage == 'version':
        await application.memory.commit(MemoryWriteProposal(proposal_id=str(uuid4()), tenant_id=TENANT,
            namespace=pin['namespace'], subject_id=ACTOR, kind=MemoryKind.SEMANTIC,
            idempotency_key='change-selected-reader-memory', proposed_at=datetime.now(timezone.utc),
            target_memory_id=pin['memory_id'], expected_version=pin['version'], content='A revised authoritative fact.'))
    else:
        # Deliberate isolated-database corruption exercises the actual Mongo
        # decoder and scope check; it is not an application mutation API.
        async with epoch.writer(tenant_id=TENANT, actor_id=ACTOR):
            await application.memory.records.update_one({'memory_id': pin['memory_id']}, {'$set': {'subject_id': 'foreign-actor'}})
    with pytest.raises(SealedContextBoundaryError):
        await inspect(factory, command)


@pytest.mark.asyncio
@pytest.mark.parametrize('signed_reader', [{'bound': True, 'attachment': True},
    {'bound': True, 'attachment': True, 'omitted': True}], indirect=True)
async def test_original_mongo_attachment_reconstructs_entire_actual_compiler_inventory(signed_reader):
    factory, command, application, _, _, _ = signed_reader
    current = await inspect(factory, command)
    assert current.source_snapshot == command.compiled_context.source_snapshot
    assert len(current.source_snapshot) == 6
    metadata = await application.conversation.chat_execution(THREAD, MESSAGE, tenant_id=TENANT, owner_id=ACTOR)
    binding = metadata['dependencies']['guarded_source_inputs']
    assert binding['schema'] == 'skeleton.guarded-chat-source-inputs.v2' and len(binding['attachments']) == 1
    assert not any('payload' in pin or 'context_text' in pin for pin in binding['attachments'])


@pytest.mark.asyncio
@pytest.mark.parametrize('signed_reader', [{'bound': True, 'attachment': True}], indirect=True)
@pytest.mark.parametrize('damage', ['payload', 'rights', 'deleted', 'actor', 'expiry'])
async def test_changed_or_withdrawn_original_attachment_never_uses_prepared_handoff_bytes(signed_reader, damage):
    from datetime import timedelta
    factory, command, application, epoch, _, _ = signed_reader
    metadata = await application.conversation.chat_execution(THREAD, MESSAGE, tenant_id=TENANT, owner_id=ACTOR)
    pin = metadata['dependencies']['guarded_source_inputs']['attachments'][0]
    update = {'payload': b'changed original'} if damage == 'payload' else (
        {'rights': ['training']} if damage == 'rights' else {'status': 'deleted'} if damage == 'deleted'
        else {'owner_id': 'foreign-actor'} if damage == 'actor' else
        {'expires_at': datetime.now(timezone.utc) + timedelta(seconds=1)})
    async with epoch.writer(tenant_id=TENANT, actor_id=ACTOR):
        await application.attachment_owner.collection.update_one({'_id': pin['attachment_id']}, {'$set': update})
    with pytest.raises(SealedContextBoundaryError):
        await inspect(factory, command)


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
