"""Protocol regressions, not reviewer/model or deployment activation evidence.

Real-Mongo cases use only new *_qualification databases, never installation
source databases. Test signing keys/authorizers are explicit fixtures; no model
is invoked and none of these cases declare guarded application readiness.
"""
from __future__ import annotations

import asyncio
from dataclasses import FrozenInstanceError, replace
import json
from pathlib import Path
import sys
import threading
from uuid import uuid4

import pytest
import pytest_asyncio
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from motor.motor_asyncio import AsyncIOMotorClient

from skeleton.persistence.mongo_source_epoch import MongoCanonicalSourceEpoch, MongoSourceEpochError
from skeleton.persistence.source_writer_custody import (
    SourceCustodyError, SourceDeploymentBinding, MongoSourceWriterCustodian,
    MongoSourceCustodyVerifier, source_writer_inventory_digest,
)


def binding():
    return SourceDeploymentBinding('test-local', 1, 'test-rs', 'test_app', 'test_memory', 'test_epoch', 'a' * 64)


@pytest.mark.parametrize('change', [
    {'generation': True}, {'generation': 0}, {'generation': 2**31},
    {'conversation_database': 'mongodb://bad'}, {'memory_database': 'private/name'},
    {'epoch_database': 'a.b'}, {'replica_set': 'bad\nset'}, {'deployment_id': 'é'},
    {'release_sha256': 'A' * 64}, {'protocol_version': 'legacy'}, {'source_schema': 'other'},
])
def test_binding_closed_bounded_ascii_and_immutable(change):
    with pytest.raises(SourceCustodyError):
        replace(binding(), **change)


def test_binding_roundtrip_fixed_collections_and_data_databases_remain_distinct():
    value = binding()
    assert SourceDeploymentBinding.from_wire(value.to_wire()) == value
    assert value.conversation_database != value.memory_database
    with pytest.raises(FrozenInstanceError):
        value.generation = 2
    invalid = value.to_wire()
    invalid['collections']['memory'][0] = 'some_other_memory'
    with pytest.raises(SourceCustodyError):
        SourceDeploymentBinding.from_wire(invalid)
    invalid = value.to_wire() | {'uri': 'mongodb://untrusted'}
    with pytest.raises(SourceCustodyError):
        SourceDeploymentBinding.from_wire(invalid)
    assert replace(value, generation=2).digest != value.digest


@pytest_asyncio.fixture
async def real_sources(monkeypatch):
    config_path = Path('/workspace/verticals-runtime/guarded-v2/mongo.json')
    if not config_path.is_file():
        pytest.skip('Private real replica-set qualification configuration is absent')
    config = json.loads(config_path.read_text())
    client = AsyncIOMotorClient(config['uri'], serverSelectionTimeoutMS=3000,
                               retryWrites=False, retryReads=False)
    suffix = uuid4().hex[:12]
    names = [f'source_{part}_{suffix}_qualification' for part in ('app', 'memory', 'epoch')]
    value = SourceDeploymentBinding('source-qualification-' + suffix, 1, config['replica_set'], *names, 'a' * 64)
    async def fixture_only_authorizer(**scope):
        return scope['tenant_id'] == 'tenant' and scope['actor_id'] == 'owner' and scope['database_name'] == names[2]
    # Fixture only: this does not stand in for the operator migration evidence
    # required by the actual deployment bootstrap and its role-separated user.
    await client[names[2]]["canonical_source_migrations"].insert_one({
        "_id": value.digest, "schema": "skeleton.guarded-source-migration.v2",
        "binding_sha256": value.digest, "deployment_id": value.deployment_id,
        "generation": value.generation, "release_sha256": value.release_sha256,
        "protocol_version": value.protocol_version, "phase": "active",
        "authorization_sha256": "b" * 64, "source_scope_inventory_sha256": "c" * 64})
    epoch = MongoCanonicalSourceEpoch(client[names[2]], source_binding=value,
        migration_authorizer=fixture_only_authorizer, onboarding_authorizer=fixture_only_authorizer,
        revocation_authorizer=fixture_only_authorizer)
    await epoch.provision_migration_epoch(tenant_id='tenant', actor_id='owner')
    from core.conversations import MongoConversationAuthority
    from skeleton.persistence.memory_repository import MongoMemoryRepository
    from core.guarded_sources import GuardedApplicationSources
    conversation = MongoConversationAuthority(client[names[0]], canonical_source_epoch=epoch)
    memory = MongoMemoryRepository(client[names[1]], canonical_source_epoch=epoch)
    from core import chat_attachments
    monkeypatch.setattr(chat_attachments, "_SOURCE_OWNER", None)
    monkeypatch.setattr(chat_attachments, "_SOURCE_REQUIRED", False)
    attachment_owner = await chat_attachments.install_guarded_attachment_custody(
        conversation=conversation, epoch=epoch, binding=value)
    owner = GuardedApplicationSources(binding=value, epoch=epoch, conversation=conversation, memory=memory,
        custodian=None, attachment_owner=attachment_owner)
    custodians = []
    def custodian(*, key=None, inventory=None, context=None):
        result = MongoSourceWriterCustodian(epoch._database, binding=value,
            private_key=key or Ed25519PrivateKey.generate(), authority_id='fixture-source-writer',
            epoch=epoch, inventory_reader=inventory or owner.verify_inventory, context_reader=context)
        custodians.append(result)
        return result
    try:
        yield client, value, epoch, owner, custodian, config_path
    finally:
        for worker in custodians:
            try:
                await worker.close()
            except Exception:
                pass
        for name in names:
            await client.drop_database(name)
        client.close()


@pytest.mark.asyncio
async def test_actual_separate_source_databases_require_majority_journal_and_immutable_epoch(real_sources):
    _, value, epoch, owner, _, _ = real_sources
    assert owner.verify_inventory() == source_writer_inventory_digest()
    for collection in (owner.conversation.threads, owner.conversation.messages, owner.memory.records,
                       owner.memory.idempotency, owner.memory.revisions, owner.memory.projection_outbox,
                       epoch._collection):
        assert collection.write_concern.document['w'] == 'majority'
        assert collection.write_concern.document['j'] is True
    assert owner.conversation.threads.database.name == value.conversation_database
    assert owner.memory.records.database.name == value.memory_database
    for item in (owner.conversation, owner.memory):
        with pytest.raises(MongoSourceEpochError, match='immutable'):
            item.canonical_source_epoch = None
        with pytest.raises(MongoSourceEpochError, match='immutable'):
            item.canonical_source_epoch = object()
    with pytest.raises(AttributeError):
        epoch.source_binding = replace(value, generation=2)


@pytest.mark.asyncio
async def test_real_mongo_nonce_signature_sequence_close_and_namespace_binding(real_sources):
    client, value, epoch, owner, make, _ = real_sources
    key = Ed25519PrivateKey.generate()
    worker = make(key=key)
    await worker.start()
    # A separate Motor client proves no shared Python owner/lock is the witness.
    config = json.loads(Path('/workspace/verticals-runtime/guarded-v2/mongo.json').read_text())
    peer = AsyncIOMotorClient(config['uri'], serverSelectionTimeoutMS=3000, retryWrites=False, retryReads=False)
    try:
        verifier = MongoSourceCustodyVerifier(peer[value.epoch_database], binding=value,
            public_key=key.public_key(), authority_id=worker.authority_id)
        for sequence in (1, 2):
            expires = await verifier.verify(tenant_id='tenant', actor_id='owner', context_id='context', epoch=2)
            response = await worker.responses.find_one({'payload.sequence': sequence})
            assert type(expires) is int and expires == response['payload']['challenge']['expires_at']
        session = await worker.sessions.find_one({'_id': worker.authority_id})
        assert session['sequence'] == 2
        assert await worker.challenges.count_documents({'state': 'consumed'}) == 2
        wrong = MongoSourceCustodyVerifier(peer[value.epoch_database], binding=value,
            public_key=Ed25519PrivateKey.generate().public_key(), authority_id=worker.authority_id)
        with pytest.raises(SourceCustodyError, match='signature'):
            await wrong.verify(tenant_id='tenant', actor_id='owner', context_id='context', epoch=2)
        with pytest.raises(SourceCustodyError):
            bad = MongoSourceCustodyVerifier(peer[value.epoch_database], binding=replace(value, generation=2),
                public_key=key.public_key(), authority_id=worker.authority_id)
            await bad.verify(tenant_id='tenant', actor_id='owner', context_id='context', epoch=2)
        await worker.close()
        with pytest.raises(SourceCustodyError):
            await verifier.verify(tenant_id='tenant', actor_id='owner', context_id='context', epoch=2)
    finally:
        peer.close()


@pytest.mark.asyncio
async def test_attest_cannot_publish_expiry_after_consumption_await(real_sources, monkeypatch):
    from types import SimpleNamespace
    import skeleton.persistence.source_writer_custody as custody

    _, value, epoch, _, make, _ = real_sources
    key = Ed25519PrivateKey.generate()
    worker = make(key=key)
    await worker.start()
    verifier = MongoSourceCustodyVerifier(epoch._database, binding=value,
        public_key=key.public_key(), authority_id=worker.authority_id)
    update = verifier.challenges.update_one
    real_time = custody.time

    async def consume_then_expire(query, mutation):
        result = await update(query, mutation)
        challenge = await verifier.challenges.find_one({'_id': query['_id']})
        monkeypatch.setattr(custody, 'time', SimpleNamespace(
            time=lambda: challenge['expires_at'], monotonic=real_time.monotonic))
        return result

    monkeypatch.setattr(verifier.challenges, 'update_one', consume_then_expire)
    with pytest.raises(SourceCustodyError, match='expired'):
        await verifier.verify(tenant_id='tenant', actor_id='owner', context_id='context', epoch=2)
    assert await verifier.challenges.count_documents({'state': 'consumed'}) == 1
    monkeypatch.setattr(custody, 'time', real_time)


@pytest.mark.asyncio
async def test_live_custodian_refuses_cleared_inventory_and_unprovisioned_scope(real_sources):
    _, value, _, owner, make, _ = real_sources
    key = Ed25519PrivateKey.generate()
    worker = make(key=key)
    await worker.start()
    verifier = MongoSourceCustodyVerifier(worker.database, binding=value, public_key=key.public_key(), authority_id=worker.authority_id)
    with pytest.raises(SourceCustodyError):
        await verifier.verify(tenant_id='other-tenant', actor_id='owner', context_id='context', epoch=2)
    assert await worker.responses.count_documents({}) == 0
    owner.memory._source_epoch_required = False  # Deliberate internal corruption fixture.
    with pytest.raises(SourceCustodyError):
        await verifier.verify(tenant_id='tenant', actor_id='owner', context_id='context', epoch=2)
    assert await worker.responses.count_documents({}) == 0


@pytest.mark.asyncio
async def test_cross_os_process_writer_crash_quarantines_actor_without_takeover(real_sources):
    _, value, epoch, _, _, config_path = real_sources
    script = '''
import asyncio,json,sys
from motor.motor_asyncio import AsyncIOMotorClient
from skeleton.persistence.source_writer_custody import SourceDeploymentBinding
from skeleton.persistence.mongo_source_epoch import MongoCanonicalSourceEpoch
async def main():
 config=json.load(open(sys.argv[1]))
 binding=SourceDeploymentBinding.from_wire(json.loads(sys.argv[2]))
 client=AsyncIOMotorClient(config['uri'], retryWrites=False, retryReads=False)
 epoch=MongoCanonicalSourceEpoch(client[binding.epoch_database],source_binding=binding)
 async with epoch.writer(tenant_id='tenant',actor_id='owner'):
  print('held',flush=True)
  await asyncio.to_thread(sys.stdin.readline)
 client.close()
asyncio.run(main())
'''
    process = await asyncio.create_subprocess_exec(sys.executable, '-c', script, str(config_path),
        json.dumps(value.to_wire()), stdout=asyncio.subprocess.PIPE, stdin=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE)
    try:
        assert await asyncio.wait_for(process.stdout.readline(), 15) == b'held\n'
        with pytest.raises(MongoSourceEpochError):
            async with epoch.writer(tenant_id='tenant', actor_id='owner'):
                pytest.fail('A peer process already owns the actor')
        process.kill()
        await process.wait()
        with pytest.raises(MongoSourceEpochError):
            await epoch.read_epoch(tenant_id='tenant', actor_id='owner', context_id='context')
        with pytest.raises(MongoSourceEpochError):
            await epoch.provision_migration_epoch(tenant_id='tenant', actor_id='owner')
        row = await epoch._collection.find_one({'_id': epoch._key('tenant', 'owner')})
        assert row['phase'] == 'writing' and row['epoch'] == 3 and row['writer_token']
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


@pytest.mark.asyncio
async def test_auth_onboarding_uses_same_request_task_and_denies_token_on_failure(monkeypatch):
    from routes import gameforge_auth as auth
    from core import guarded_sources
    task = asyncio.current_task()
    main_thread = threading.get_ident()
    calls = []
    principal = {'email': 'new@example.com', 'tenant_id': 'tenant', 'role': 'viewer'}
    def credentials(_):
        assert threading.get_ident() != main_thread
        calls.append('credentials')
        return principal
    async def onboarding(actual):
        assert asyncio.current_task() is task
        assert actual is principal
        calls.append('epoch')
        raise SourceCustodyError('fixture private failure')
    monkeypatch.setattr(auth, '_register_account', credentials)
    monkeypatch.setattr(auth, '_authenticate_account', credentials)
    monkeypatch.setattr(guarded_sources, 'provision_authenticated_actor', onboarding)
    monkeypatch.setattr(auth, 'create_access_token', lambda **_: pytest.fail('No token before epoch onboarding'))
    for handler, body in ((auth.register, auth.RegisterIn(email='new@example.com', password='correct-length')),
                          (auth.login, auth.LoginIn(email='new@example.com', password='correct-length'))):
        with pytest.raises(auth.HTTPException) as caught:
            await handler(body)
        assert caught.value.status_code == 503
        assert 'private' not in json.dumps(caught.value.detail)
    assert calls == ['credentials', 'epoch', 'credentials', 'epoch']

@pytest.mark.asyncio
async def test_signed_context_projection_is_nonce_scope_epoch_and_command_bound(real_sources):
    _, value, _, _, make, _ = real_sources
    key = Ed25519PrivateKey.generate()
    calls = []
    async def fixture_context_reader(**scope):
        calls.append(scope)
        return {'schema': 'skeleton.signed-current-context.v2',
            'thread': {'thread_id': 'thread-one', 'tenant_id': 'tenant', 'owner_id': 'owner'},
            'messages': [{'message_id': 'turn-one', 'thread_id': 'thread-one'}],
            'command': {'immutable-command-fixture': 'not-an-execution'}, 'snapshot': {'version': 1},
            'source_inputs': None}
    worker = make(key=key, context=fixture_context_reader)
    await worker.start()
    verifier = MongoSourceCustodyVerifier(worker.database, binding=value, public_key=key.public_key(), authority_id=worker.authority_id)
    context = await verifier.read_current_context(tenant_id='tenant', actor_id='owner', context_id='context',
        epoch=2, turn_id='turn-one', thread_id='thread-one')
    assert context['command'] == {'immutable-command-fixture': 'not-an-execution'}
    assert calls == [{'tenant_id': 'tenant', 'actor_id': 'owner', 'context_id': 'context', 'thread_id': 'thread-one', 'turn_id': 'turn-one'}]
    response = await worker.responses.find_one({})
    assert response['payload']['challenge']['operation'] == 'context'
    assert response['purge_at'] is not None
    with pytest.raises(SourceCustodyError):
        await verifier.read_current_context(tenant_id='tenant', actor_id='owner', context_id='context',
            epoch=2, turn_id='turn-one', thread_id='different-thread')


@pytest.mark.asyncio
@pytest.mark.parametrize('source,document', [
    ('conversation_threads', {'owner_id': 'new@example.com'}),
    ('canonical_memory_records', {'subject_id': 'new@example.com'}),
    ('canonical_memory_revisions', {'record': {'subject_id': 'new@example.com'}}),
    ('canonical_memory_projection_outbox', {'record': {'subject_id': 'new@example.com'}}),
    ('canonical_memory_idempotency', {'status': 'committed', 'result': {'subject_id': 'new@example.com'}}),
    ('canonical_memory_idempotency', {'status': 'pending'}),
])
async def test_authenticated_onboarding_never_initializes_over_existing_orphan_source(real_sources, source, document):
    from datetime import datetime, timezone
    _, _, epoch, owner, _, _ = real_sources
    principal = {'email': 'new@example.com', 'tenant_id': 'tenant', 'role': 'viewer', 'disabled': False}
    await owner.conversation.database['gameforge_users'].insert_one({**principal, 'created_at': datetime.now(timezone.utc)})
    target = owner.conversation.database if source.startswith('conversation_') else owner.memory.records.database
    await target[source].insert_one({'tenant_id': 'tenant', **document})
    calls = []
    async def authorizer(**scope):
        calls.append(scope)
        return True
    epoch._onboarding_authorizer = authorizer  # Explicit fixture, not deployment migration authority.
    with pytest.raises(SourceCustodyError, match='existing'):
        await owner.provision_authenticated_actor(principal)
    assert calls == []
    assert await epoch._reader.find_one({'_id': epoch._key('tenant', principal['email'])}) is None
    assert await target[source].count_documents({}) == 1


@pytest.mark.asyncio
async def test_explicit_authenticated_empty_actor_initializes_once_and_replays_stable_epoch(real_sources):
    from datetime import datetime, timezone
    _, _, epoch, owner, _, _ = real_sources
    principal = {'email': 'new@example.com', 'tenant_id': 'tenant', 'role': 'viewer', 'disabled': False}
    await owner.conversation.database['gameforge_users'].insert_one({**principal, 'created_at': datetime.now(timezone.utc)})
    calls = []
    async def authorizer(**scope):
        calls.append(scope)
        return scope['purpose'] == 'authenticated-new-actor-v2'
    epoch._onboarding_authorizer = authorizer
    await owner.provision_authenticated_actor(principal)
    await owner.provision_authenticated_actor(principal)
    assert len(calls) == 1
    assert await epoch.read_epoch(tenant_id='tenant', actor_id=principal['email'], context_id='context') == 2
    with pytest.raises(SourceCustodyError):
        await owner.provision_authenticated_actor({**principal, 'dev_mode': True})


@pytest.mark.asyncio
async def test_withdrawn_operator_migration_immediately_blocks_source_custody(real_sources):
    _, value, _, _, make, _ = real_sources
    key = Ed25519PrivateKey.generate()
    worker = make(key=key)
    await worker.start()
    verifier = MongoSourceCustodyVerifier(worker.database, binding=value, public_key=key.public_key(), authority_id=worker.authority_id)
    await verifier.verify(tenant_id='tenant', actor_id='owner', context_id='context', epoch=2)
    await worker.database['canonical_source_migrations'].update_one({'_id': value.digest}, {'$set': {'phase': 'revoked'}})
    with pytest.raises(SourceCustodyError, match='migration'):
        await verifier.verify(tenant_id='tenant', actor_id='owner', context_id='context', epoch=2)
