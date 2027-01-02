"""Isolated real-Mongo attachment custody, not model or install qualification."""
from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timedelta, timezone
import json
from uuid import uuid4

import pytest
from backend.tests.test_guarded_source_custody import real_sources  # noqa: F401
from skeleton.contracts.conversation import ConversationThread
from skeleton.context.sources.artifact import conversation_attachment_segment


async def attachment_thread(application, epoch):
    from core.conversations import _thread_doc
    instant = datetime.now(timezone.utc)
    thread = ConversationThread(thread_id=str(uuid4()), tenant_id='tenant', owner_id='owner',
        created_at=instant, updated_at=instant, version=1, message_sequence=0, active_branch_id=str(uuid4()))
    async with epoch.writer(tenant_id='tenant', actor_id='owner'):
        await application.conversation.threads.insert_one(_thread_doc(thread))
    async def admit(**values):
        epoch.require_actor_writer(tenant_id='tenant', actor_id='owner')
        return values
    async def register(**values):
        epoch.require_actor_writer(tenant_id='tenant', actor_id='owner')
        return {'record': {'tenant_id': values['tenant_id'], 'record_id': values['record_id'],
            'source_ref': values['source_ref'], 'owner_plane': 'conversation', 'state': 'active',
            'data_class': values['data_class'], 'purposes': list(values['purposes']),
            'deletion_targets': list(values['deletion_targets'])}}
    application.conversation.storage_admitter = admit
    application.conversation.governance_registrar = register
    return thread


@pytest.mark.asyncio
async def test_actual_upload_publication_and_exact_delete_hold_same_actor_epoch(real_sources):
    from core import chat_attachments as files
    _, _, epoch, application, _, _ = real_sources
    thread = await attachment_thread(application, epoch)
    public = await files.upload_attachment(thread_id=thread.thread_id, tenant_id='tenant', owner_id='owner',
        filename='actual.txt', media_type='text/plain', encoded=base64.b64encode(b'Original file bytes.').decode(),
        rights_acknowledged=True, upload_id=str(uuid4()))
    row = await application.attachment_owner.collection.find_one({'_id': public['attachment_id']})
    segment = conversation_attachment_segment(row, tenant_id='tenant', actor_id='owner', thread_id=thread.thread_id,
        created_at=thread.created_at, valid_through=datetime.now(timezone.utc) + timedelta(minutes=2))
    assert 'Original file bytes.' in segment.content
    assert row['status'] == 'active' and row['payload'] == b'Original file bytes.'
    assert not any('expireAfterSeconds' in index for index in await application.attachment_owner.collection.list_indexes().to_list(64))
    before = await epoch.read_epoch(tenant_id='tenant', actor_id='owner', context_id=thread.thread_id)
    plans = []
    async def planner(**values):
        epoch.require_actor_writer(tenant_id='tenant', actor_id='owner')
        plans.append(values)
        return {'tenant_id': 'tenant', 'plan_id': 'exact-attachment-delete', 'actions': [{
            'tenant_id': 'tenant', 'record_id': row['attachment_id'], 'target': 'conversation',
            'source_ref': f"conversation-attachment://{thread.thread_id}/{row['attachment_id']}"}]}
    async def acknowledge(**values):
        epoch.require_actor_writer(tenant_id='tenant', actor_id='owner')
        retired = await application.attachment_owner.collection.find_one({'_id': row['attachment_id']})
        assert retired['status'] == 'deleted' and 'payload' not in retired and 'context_text' not in retired
        return {**values, 'state': 'deleted'}
    application.conversation.governance_deletion_planner = planner
    application.conversation.governance_deletion_acker = acknowledge
    for _ in range(2):
        result = await files.delete_attachment(public['attachment_ref'], thread_id=thread.thread_id,
            tenant_id='tenant', owner_id='owner')
        assert result['deleted'] is True
    assert len(plans) == 1
    assert await epoch.read_epoch(tenant_id='tenant', actor_id='owner', context_id=thread.thread_id) == before + 4


@pytest.mark.asyncio
async def test_required_attachment_owner_cannot_be_cleared_and_ttl_drift_holds(real_sources, monkeypatch):
    from core import chat_attachments as files
    _, _, epoch, application, _, _ = real_sources
    await application.attachment_owner.collection.create_index('expires_at', expireAfterSeconds=0, name='legacy_ttl')
    with pytest.raises(files.ChatAttachmentError, match='TTL'):
        await application.attachment_owner.verify_storage()
    monkeypatch.setattr(files, '_SOURCE_OWNER', None)
    with pytest.raises(files.ChatAttachmentError, match='Required'):
        files._collection()
    assert await epoch.read_epoch(tenant_id='tenant', actor_id='owner', context_id='context') == 2


@pytest.mark.asyncio
async def test_expired_owner_cleanup_scrubs_exact_original_under_actor_epoch(real_sources):
    from core import chat_attachments as files
    from skeleton.testing.test_guarded_attachment_record import attachment_row
    _, _, epoch, application, _, _ = real_sources
    thread = await attachment_thread(application, epoch)
    row = attachment_row(tenant_id='tenant', owner_id='owner', thread_id=thread.thread_id)
    row['created_at'] -= timedelta(days=2)
    row['expires_at'] -= timedelta(days=2)
    row['created_at_iso'], row['expires_at_iso'] = row['created_at'].isoformat(), row['expires_at'].isoformat()
    row['identity_digest'] = files._digest(files._identity(row))
    quota = {'_id': files._quota_id('tenant', 'owner'), 'kind': 'quota', 'tenant_id': 'tenant', 'owner_id': 'owner',
        'bytes': row['size_bytes'], 'count': 1, 'threads': {files._thread_key(thread.thread_id): 1},
        'allocations': {row['attachment_id']: {'thread_id': thread.thread_id, 'size_bytes': row['size_bytes'],
            'expires_at': row['expires_at'], 'reserved_at': row['created_at']}}}
    async with epoch.writer(tenant_id='tenant', actor_id='owner'):
        await application.attachment_owner.collection.insert_one(row)
        await application.attachment_owner.collection.insert_one(quota)
    before = await epoch.read_epoch(tenant_id='tenant', actor_id='owner', context_id='context')
    await files._cleanup_owner('tenant', 'owner')
    current = await application.attachment_owner.collection.find_one({'_id': row['attachment_id']})
    after_quota = await application.attachment_owner.collection.find_one({'_id': quota['_id']})
    assert current['status'] == 'expired' and all(key not in current for key in ('payload', 'extracted_text', 'context_text'))
    assert after_quota['bytes'] == after_quota['count'] == 0 and not after_quota['allocations']
    assert await epoch.read_epoch(tenant_id='tenant', actor_id='owner', context_id='context') == before + 2


@pytest.mark.asyncio
async def test_operator_ttl_retirement_is_empty_create_only_and_exactly_replayable(real_sources):
    from pymongo import MongoClient
    from skeleton.app.guarded_migration import retire_empty_attachment_ttl, migration_record_digest, GuardedMigrationError
    _, binding, epoch, application, _, config_path = real_sources
    config = json.loads(config_path.read_text())
    def operator_work():
        with MongoClient(config['uri'], retryWrites=False, retryReads=False) as client:
            migrations = client[binding.epoch_database]['canonical_source_migrations']
            record = migrations.find_one({'_id': binding.digest})
            record.update(kind='deployment', retirement_evidence={
                'mode': 'new-isolated-local-replica-set', 'prior_source_databases_present': False})
            record['authorization_sha256'] = migration_record_digest(record)
            migrations.replace_one({'_id': binding.digest}, record)
            files = client[binding.conversation_database]['chat_attachments']
            files.create_index('expires_at', expireAfterSeconds=0, name='chat_attachment_expiry')
            receipt = retire_empty_attachment_ttl(client, binding,
                migration_authorization_sha256=record['authorization_sha256'])
            assert receipt['retired_indexes'] == ['chat_attachment_expiry'] and receipt['source_count'] == 0
            files.insert_one({'_id': 'retained-original', 'payload': b'must survive migration replay'})
            assert retire_empty_attachment_ttl(client, binding,
                migration_authorization_sha256=record['authorization_sha256']) == receipt
            migrations.delete_one({'schema': 'skeleton.guarded-attachment-ttl-retirement.v1'})
            with pytest.raises(GuardedMigrationError, match='nonempty'):
                retire_empty_attachment_ttl(client, binding,
                    migration_authorization_sha256=record['authorization_sha256'])
            assert files.find_one({'_id': 'retained-original'})['payload'] == b'must survive migration replay'
    await asyncio.to_thread(operator_work)


@pytest.mark.asyncio
async def test_actual_engine_source_role_reads_original_attachments_and_cannot_mutate(real_sources):
    from urllib.parse import quote, urlsplit
    from motor.motor_asyncio import AsyncIOMotorClient
    from pymongo.errors import OperationFailure
    from skeleton.app.guarded_migration import source_role_specifications
    client, binding, _, application, _, config_path = real_sources
    suffix = uuid4().hex
    user, role, password = 'attachment_reader_' + suffix, 'attachment_role_' + suffix, uuid4().hex
    specification = source_role_specifications(binding)['engine']
    assert {'resource': {'db': binding.conversation_database, 'collection': 'chat_attachments'},
            'actions': ['find']} in specification['privileges']
    await client.admin.command('createRole', role, **specification)
    await client.admin.command('createUser', user, pwd=password, roles=[{'role': role, 'db': 'admin'}])
    config = json.loads(config_path.read_text())
    parsed = urlsplit(config['uri'])
    uri = parsed.scheme + '://' + quote(user, safe='') + ':' + quote(password, safe='') + '@' + parsed.netloc.rsplit('@', 1)[-1] + '/?' + parsed.query
    peer = AsyncIOMotorClient(uri, retryWrites=False, retryReads=False, serverSelectionTimeoutMS=3000)
    try:
        await application.attachment_owner.collection.insert_one({'_id': 'read-only-principal-probe'})
        collection = peer[binding.conversation_database]['chat_attachments']
        assert (await collection.find_one({'_id': 'read-only-principal-probe'}))['_id'] == 'read-only-principal-probe'
        for mutation in (lambda: collection.insert_one({'_id': 'forbidden'}),
                         lambda: collection.update_one({'_id': 'read-only-principal-probe'}, {'$set': {'payload': b'forbidden'}}),
                         lambda: collection.delete_one({'_id': 'read-only-principal-probe'})):
            with pytest.raises(OperationFailure) as denied:
                await mutation()
            assert denied.value.code == 13
    finally:
        peer.close()
        await client.admin.command('dropUser', user)
        await client.admin.command('dropRole', role)
