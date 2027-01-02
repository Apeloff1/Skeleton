"""Real source-row authorization/revocation ordering; no model activation claims."""
import asyncio
from dataclasses import FrozenInstanceError

import pytest

from backend.tests.test_guarded_source_custody import real_sources  # noqa: F401
from skeleton.persistence.mongo_source_epoch import MongoSourceEpochError
from skeleton.persistence.source_writer_custody import MongoSourceCustodyVerifier
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def request(value, *, request='d', output='e', reviewer='f'):
    return dict(tenant_id='tenant', actor_id='owner', expected_epoch=2,
        expected_binding_sha256=value.digest, request_sha256=request * 64,
        output_sha256=output * 64, reviewer_generation_sha256=reviewer * 64)


@pytest.mark.asyncio
async def test_delivery_exact_receipt_replay_is_immutable_and_mismatches_deny(real_sources):
    _, value, epoch, _, _, _ = real_sources
    args = request(value)
    receipt = await epoch.authorize_delivery(**args)
    assert receipt.delivery_sequence == 1
    assert await epoch.authorize_delivery(**args) == receipt
    with pytest.raises(FrozenInstanceError):
        receipt.output_sha256 = '0' * 64
    for change in ({'output_sha256': '0' * 64}, {'reviewer_generation_sha256': '1' * 64},
                   {'expected_binding_sha256': '2' * 64}, {'expected_epoch': True},
                   {'request_sha256': 'NaN'}, {'output_sha256': 'E' * 64}):
        with pytest.raises(MongoSourceEpochError):
            await epoch.authorize_delivery(**(args | change))
    row = await epoch._collection.find_one({'_id': epoch._key('tenant', 'owner')})
    assert row['delivery_sequence'] == 1
    assert row['delivery_authorizations'][args['request_sha256']] == receipt.to_wire()
    async with epoch.writer(tenant_id='tenant', actor_id='owner'):
        pass
    with pytest.raises(MongoSourceEpochError):
        await epoch.authorize_delivery(**args)


@pytest.mark.asyncio
@pytest.mark.parametrize('order', ['authorization-first', 'revocation-first', 'concurrent'])
async def test_real_replica_authorization_serializes_on_same_row_as_revocation(real_sources, order):
    _, value, epoch, _, _, _ = real_sources
    async def explicit_fixture_revocation_authority(**scope):
        return scope['tenant_id'] == 'tenant' and scope['actor_id'] == 'owner' and scope['reason_code'] == 'operator-revoke'
    epoch._revocation_authorizer = explicit_fixture_revocation_authority
    async def revoke():
        return await epoch.revoke_actor(tenant_id='tenant', actor_id='owner', expected_epoch=2, reason_code='operator-revoke')
    if order == 'authorization-first':
        receipt = await epoch.authorize_delivery(**request(value))
        assert await revoke() == 3
    elif order == 'revocation-first':
        assert await revoke() == 3
        receipt = None
        with pytest.raises(MongoSourceEpochError):
            await epoch.authorize_delivery(**request(value))
    else:
        authorization, revoked = await asyncio.gather(epoch.authorize_delivery(**request(value)), revoke(), return_exceptions=True)
        assert revoked == 3
        assert not isinstance(authorization, Exception) or isinstance(authorization, MongoSourceEpochError)
        receipt = None if isinstance(authorization, Exception) else authorization
    row = await epoch._collection.find_one({'_id': epoch._key('tenant', 'owner')})
    assert row['phase'] == 'revoked' and row['epoch'] == 3
    assert row.get('delivery_sequence', 0) == (1 if receipt is not None else 0)
    # After revocation's acknowledged CAS, even an exact receipt replay denies.
    with pytest.raises(MongoSourceEpochError):
        await epoch.authorize_delivery(**request(value))


@pytest.mark.asyncio
async def test_uncertain_committed_cas_denies_without_retry_then_explicit_recovery(real_sources, monkeypatch):
    _, value, epoch, _, _, _ = real_sources
    original = epoch._bounded_mutation
    calls = []
    async def uncertain(operation):
        calls.append('cas')
        await operation
        raise TimeoutError('fixture ambiguous acknowledgement after actual commit')
    monkeypatch.setattr(epoch, '_bounded_mutation', uncertain)
    with pytest.raises(MongoSourceEpochError, match='uncertain'):
        await epoch.authorize_delivery(**request(value))
    assert calls == ['cas']
    row = await epoch._collection.find_one({'_id': epoch._key('tenant', 'owner')})
    assert row['delivery_sequence'] == 1
    monkeypatch.setattr(epoch, '_bounded_mutation', original)
    recovered = await epoch.authorize_delivery(**request(value))
    assert recovered.delivery_sequence == 1
    assert calls == ['cas']


@pytest.mark.asyncio
async def test_bound_capacity_and_corrupted_receipt_never_prune_or_reauthorize(real_sources, monkeypatch):
    _, value, epoch, _, _, _ = real_sources
    import skeleton.persistence.mongo_source_epoch as module
    monkeypatch.setattr(module, '_MAX_DELIVERY_AUTHORIZATIONS', 2)
    await epoch.authorize_delivery(**request(value))
    second = await epoch.authorize_delivery(**request(value, request='a'))
    assert second.delivery_sequence == 2
    with pytest.raises(MongoSourceEpochError, match='capacity'):
        await epoch.authorize_delivery(**request(value, request='b'))
    await epoch._collection.update_one({'_id': epoch._key('tenant', 'owner')},
        {'$set': {'delivery_authorizations.' + 'd' * 64 + '.output_sha256': '0' * 64}})
    with pytest.raises(MongoSourceEpochError, match='receipt'):
        await epoch.authorize_delivery(**request(value))
    row = await epoch._collection.find_one({'_id': epoch._key('tenant', 'owner')})
    assert row['delivery_sequence'] == len(row['delivery_authorizations']) == 2


@pytest.mark.asyncio
async def test_acknowledged_source_transition_rotates_bounded_window_without_resetting_sequence(real_sources, monkeypatch):
    _, value, epoch, _, _, _ = real_sources
    import skeleton.persistence.mongo_source_epoch as module
    monkeypatch.setattr(module, '_MAX_DELIVERY_AUTHORIZATIONS', 2)
    original = request(value)
    first = await epoch.authorize_delivery(**original)
    second = await epoch.authorize_delivery(**request(value, request='a'))
    with pytest.raises(MongoSourceEpochError, match='capacity'):
        await epoch.authorize_delivery(**request(value, request='b'))
    async with epoch.writer(tenant_id='tenant', actor_id='owner'):
        # The source fence, rather than an unaudited cleanup, owns rotation.
        pass
    row = await epoch._collection.find_one({'_id': epoch._key('tenant', 'owner')})
    assert row['epoch'] == row['delivery_window_epoch'] == 4
    assert row['delivery_authorizations'] == {} and row['delivery_sequence'] == 2
    with pytest.raises(MongoSourceEpochError):
        await epoch.authorize_delivery(**original)
    third = await epoch.authorize_delivery(**(original | {'expected_epoch': 4}))
    assert third.delivery_sequence == 3 > second.delivery_sequence > first.delivery_sequence
    assert third.source_epoch == 4 and third.authorization_sha256 != first.authorization_sha256
    assert await epoch.authorize_delivery(**(original | {'expected_epoch': 4})) == third
    # The receipt schema accepts the lifetime sequence beyond a window cap.
    assert module.DeliveryAuthorizationReceipt.from_wire(third.to_wire()) == third


@pytest.mark.asyncio
async def test_driver_cannot_automatically_replay_source_operations(real_sources):
    client, value, _, _, _, _ = real_sources
    from skeleton.persistence.source_writer_custody import verify_authenticated_source_database, SourceCustodyError
    from motor.motor_asyncio import AsyncIOMotorClient
    import json
    from pathlib import Path
    config = json.loads(Path('/workspace/verticals-runtime/guarded-v2/mongo.json').read_text())
    unsafe = AsyncIOMotorClient(config['uri'], serverSelectionTimeoutMS=1000,
                               retryWrites=True, retryReads=True)
    try:
        with pytest.raises(SourceCustodyError, match='retries forbidden'):
            await verify_authenticated_source_database(unsafe[value.epoch_database], value)
        assert await verify_authenticated_source_database(client[value.epoch_database], value)
    finally:
        unsafe.close()


@pytest.mark.asyncio
async def test_actual_bson_int64_delivery_sequence_roundtrips_and_replays(real_sources):
    _, value, epoch, _, _, _ = real_sources
    await epoch._collection.update_one({'_id': epoch._key('tenant', 'owner')},
        {'$set': {'delivery_sequence': (1 << 31) - 1}})
    receipt = await epoch.authorize_delivery(**request(value))
    assert receipt.delivery_sequence == 1 << 31
    assert await epoch.authorize_delivery(**request(value)) == receipt
    row = await epoch._collection.find_one({'_id': epoch._key('tenant', 'owner')})
    from bson.int64 import Int64
    assert type(row['delivery_authorizations']['d' * 64]['delivery_sequence']) is Int64


@pytest.mark.asyncio
async def test_engine_uses_signed_custodian_to_authorize_exact_output_without_epoch_write(real_sources):
    _, value, epoch, _, make, _ = real_sources
    key = Ed25519PrivateKey.generate()
    worker = make(key=key)
    await worker.start()
    verifier = MongoSourceCustodyVerifier(worker.database, binding=value,
        public_key=key.public_key(), authority_id=worker.authority_id)
    args = dict(tenant_id='tenant', actor_id='owner', context_id='context', epoch=2,
        request_sha256='d' * 64, output_sha256='e' * 64, reviewer_generation_sha256='f' * 64)
    first = await verifier.authorize_delivery(**args)
    assert await verifier.authorize_delivery(**args) == first
    row = await epoch._collection.find_one({'_id': epoch._key('tenant', 'owner')})
    assert row['delivery_sequence'] == 1 and row['epoch'] == 2
    response = await worker.responses.find_one({})
    assert response['payload']['challenge']['operation'] == 'delivery_authorize'
    assert response['payload']['delivery_receipt'] == first.to_wire()
