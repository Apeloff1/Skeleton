"""Real replica-set source contracts with explicit native/signing fixtures.

Actual trained native and reviewer acceptance are separate evidence. No fixture
in this module establishes model quality or protected deployment readiness.
"""
import asyncio
import hashlib
import os
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from backend.tests.test_guarded_source_custody import real_sources
from skeleton.ai.runtime.inference.compose_activation import (
    ActivationBlocked,ExecutionScopedMongoGuardedActivation,
)
from skeleton.ai.runtime.inference.resident_guarded_gguf import ResidentGuardedGGUF
from skeleton.ai.runtime.inference.signed_reviewer_client import SignedReviewerClient
from skeleton.ai.runtime.inference.reviewer_custody import ReviewerTrustAnchor
from skeleton.ai.runtime.inference.local import LocalInferenceRequest
from skeleton.persistence.source_writer_custody import MongoSourceCustodyVerifier
from skeleton.persistence.mongo_source_epoch import MongoCanonicalSourceEpoch
from skeleton.context.pre_delivery_guard import TrustedContextSnapshot,merkle_root,request_parts


async def gate_fixture(real_sources):
    _,binding,epoch,owner,make,_=real_sources
    source_key=Ed25519PrivateKey.generate();custodian=make(key=source_key);await custodian.start()
    source=MongoSourceCustodyVerifier(epoch._database,binding=binding,
        public_key=source_key.public_key(),authority_id=custodian.authority_id)
    native=object.__new__(ResidentGuardedGGUF)
    native._model_digest="a"*64;native._runtime_digest="b"*64;native._tokenizer_digest="c"*64
    native._custody={"schema":"test-only-native-session","session_id":"d"*64,"pid":os.getpid(),"uid":os.geteuid()}
    native.assert_identity=lambda:None
    native.check_readiness=lambda:None  # Explicit physical-native fixture only.
    native.artifact_pins=lambda:{"server_sha256":"e"*64,"runtime_libraries":[],"renderer":"canonical"}
    native.execution_session_custody=lambda:dict(native._custody)
    review_key=Ed25519PrivateKey.generate();review_policy="f"*64
    anchor=ReviewerTrustAnchor("test-reviewer","test-separate-role",
        review_key.public_key().public_bytes(serialization.Encoding.Raw,serialization.PublicFormat.Raw),review_policy)
    reviewer=object.__new__(SignedReviewerClient)
    reviewer._anchor=anchor;reviewer._protocol_version=2;reviewer._review_policy_sha256=review_policy
    async def fixture_challenge(payload):return review_key.sign(payload)
    reviewer.attest_challenge=fixture_challenge
    policy=hashlib.sha256(b"test policy").hexdigest()
    gate=ExecutionScopedMongoGuardedActivation(database=epoch._database,epoch=epoch,
        backend=native,reviewer=reviewer,reviewer_authority_id=anchor.authority_id,
        reviewer_trust_anchor=anchor,source_binding=binding,source_verifier=source,
        tenant_id="tenant",actor_id="owner",context_id="startup-context",
        expected_model_digest="a"*64,expected_runtime_digest="b"*64,expected_tokenizer_digest="c"*64,
        policy_version=1,policy_sha256=policy)
    await gate.activate()
    return gate,epoch,owner,custodian,policy


def metadata(request,*,execution="execution-one",context="context-one",tenant="tenant",actor="owner"):
    return {"execution_id":execution,"tenant_id":tenant,"actor_id":actor,
            "context_id":context,"request_digest":request.digest}


@pytest.mark.asyncio
async def test_actual_source_write_invalidates_current_leaf_but_next_turn_admits_fresh_epoch(real_sources):
    gate,epoch,owner,_,_=await gate_fixture(real_sources)
    request=LocalInferenceRequest(prompt="first")
    async with gate.execution_scope(metadata(request)) as first:
        assert (await gate.assert_active(first)).epoch==2
        await owner.conversation.create_thread(tenant_id="tenant",owner_id="owner",title="Qualification")
        with pytest.raises(ActivationBlocked):await gate.assert_active(first)
    async with gate.execution_scope(metadata(request,execution="execution-two",context="context-two")) as second:
        assert second.epoch>first.epoch and second.generation!=first.generation
        assert await gate.assert_active(second)==second
        with pytest.raises(ActivationBlocked):await gate.assert_active(first)
    assert gate.source_identity["writer_session_id"]


@pytest.mark.asyncio
async def test_inherited_child_task_and_cleared_scope_cannot_reuse_permit(real_sources):
    gate,_,_,_,_=await gate_fixture(real_sources)
    request=LocalInferenceRequest(prompt="task ownership")
    values=metadata(request)
    async with gate.execution_scope(values) as permit:
        values["actor_id"]="foreign"
        assert (await gate.assert_active(permit)).actor_id=="owner"
        async def stolen():
            with pytest.raises(ActivationBlocked):await gate.assert_active(permit)
            with pytest.raises(ActivationBlocked):
                async with gate.execution_scope(metadata(request)):pass
        await asyncio.create_task(stolen())
    with pytest.raises(ActivationBlocked):await gate.assert_active(permit)
    with pytest.raises(ActivationBlocked):
        async with gate.execution_scope(metadata(request,tenant="foreign-tenant")):pass


@pytest.mark.asyncio
async def test_bound_review_changes_generation_and_denies_foreign_request_or_policy(real_sources):
    gate,_,_,_,policy=await gate_fixture(real_sources)
    request=LocalInferenceRequest(prompt="review",instructions="test policy")
    snapshot=TrustedContextSnapshot(merkle_root(request_parts(request)),policy,1,"tenant","context-one")
    generations=[]
    for execution in ["one","two"]:
        async with gate.execution_scope(metadata(request,execution=execution)):
            authority=await asyncio.to_thread(gate.review_authority,request,snapshot)
            fields=authority.to_dict();generations.append(fields["generation_id"])
            assert fields["trusted_scope"]["actor_id"]=="owner"
            assert fields["source_epoch"]==2 and fields["request_id"]==execution
            assert fields["execution_session_custody"]["source_writer_session"]==gate.source_identity["writer_session_id"]
            with pytest.raises(ActivationBlocked):gate.review_authority(LocalInferenceRequest(prompt="other"),snapshot)
    assert generations[0]!=generations[1]
    with pytest.raises(ActivationBlocked):gate.review_authority(request,snapshot)


@pytest.mark.asyncio
async def test_source_writer_retirement_and_revocation_prevent_new_execution(real_sources):
    gate,_,_,custodian,_=await gate_fixture(real_sources)
    request=LocalInferenceRequest(prompt="source custody")
    await custodian.close()
    with pytest.raises(ActivationBlocked):
        async with gate.execution_scope(metadata(request)):pass
    await gate.revoke()
    with pytest.raises(ActivationBlocked):await gate.activate()


@pytest.mark.asyncio
async def test_scope_resolver_is_one_time_and_closed_scope_rejects_unknown_fields(real_sources):
    gate,_,_,_,_=await gate_fixture(real_sources)
    request=LocalInferenceRequest(prompt="scope")
    async def resolve(**kwargs):return metadata(request)
    gate.set_scope_resolver(resolve)
    assert (await gate.resolve_execution_scope(tenant_scope_id="tenant",context_id="context-one",request_digest=request.digest))["actor_id"]=="owner"
    with pytest.raises(ActivationBlocked):gate.set_scope_resolver(resolve)
    with pytest.raises(ActivationBlocked):
        async with gate.execution_scope(metadata(request)|{"actor_override":"other"}):pass


@pytest.mark.asyncio
async def test_new_explicitly_onboarded_actor_gets_own_epoch_without_reusing_startup_actor(real_sources):
    gate,epoch,_,_,_=await gate_fixture(real_sources)
    async def fixture_onboarding(**scope):
        return scope==dict(tenant_id="tenant",actor_id="second-owner",
            database_name=epoch._database.name,purpose="authenticated-new-actor-v2")
    onboarding=MongoCanonicalSourceEpoch(epoch._database,source_binding=gate.source_binding,
        onboarding_authorizer=fixture_onboarding)
    await onboarding.provision_authenticated_actor(tenant_id="tenant",actor_id="second-owner")
    request=LocalInferenceRequest(prompt="second owner")
    async with gate.execution_scope(metadata(request,actor="second-owner")) as permit:
        assert (await gate.assert_active(permit)).actor_id=="second-owner"
        assert permit.epoch==2
    async with gate.execution_scope(metadata(request,actor="owner",execution="original-owner-again")) as permit:
        assert (await gate.assert_active(permit)).actor_id=="owner"


@pytest.mark.asyncio
async def test_actual_acknowledged_actor_revocation_invalidates_leaf_and_future_admission(real_sources):
    gate,epoch,_,_,_=await gate_fixture(real_sources)
    async def fixture_revocation(**scope):
        return scope==dict(tenant_id="tenant",actor_id="owner",expected_epoch=2,reason_code="operator-revoke")
    operator=MongoCanonicalSourceEpoch(epoch._database,source_binding=gate.source_binding,
        revocation_authorizer=fixture_revocation)
    request=LocalInferenceRequest(prompt="revocation")
    async with gate.execution_scope(metadata(request)) as permit:
        await operator.revoke_actor(tenant_id="tenant",actor_id="owner",expected_epoch=2,reason_code="operator-revoke")
        with pytest.raises(ActivationBlocked):await gate.assert_active(permit)
    with pytest.raises(ActivationBlocked):
        async with gate.execution_scope(metadata(request,execution="after-revocation")):pass


@pytest.mark.asyncio
async def test_service_keeps_one_task_scope_through_dispatch_and_postflight(real_sources):
    from skeleton.ai.runtime.inference.guarded_service import CanonicalGuardedLocalService
    from skeleton.context.pre_delivery_guard import GuardedLocalInference
    gate,_,_,_,policy=await gate_fixture(real_sources)
    request=LocalInferenceRequest(prompt="same task",instructions="test policy")
    snapshot=TrustedContextSnapshot(merkle_root(request_parts(request)),policy,1,"tenant","context-one")
    async def resolve_scope(**kwargs):return metadata(request)
    gate.set_scope_resolver(resolve_scope)
    observed=[];owner=asyncio.current_task()
    async def resolve(**kwargs):
        observed.append(asyncio.current_task());gate._active_execution();return snapshot
    async def generation(*args,**kwargs):
        assert gate.review_authority(request,snapshot).to_dict()["request_id"]=="execution-one"
        await kwargs["_before_dispatch"]();observed.append(asyncio.current_task())
        from skeleton.ai.runtime.inference.local import LocalInferenceResult
        from skeleton.context.pre_delivery_guard import PreDeliveryReceipt
        fields = gate.review_authority(request, snapshot).to_dict()
        result = LocalInferenceResult("explicit-model-fixture", "fixture-only", "a"*64, 3, 2)
        from skeleton.ai.runtime.inference.guarded_service import _CanonicalFinalText
        result = _CanonicalFinalText.prepare(kwargs['_canonical_final_text'], result)
        receipt = PreDeliveryReceipt(snapshot.root, "e"*64, "test-reviewer", request.digest,
            hashlib.sha256(result.text.encode()).hexdigest(), "d"*64,
            "1"*64, "2"*64, "f"*64, fields["generation_id"])
        return result, receipt
    guard=object.__new__(GuardedLocalInference);guard.generate=generation
    service=CanonicalGuardedLocalService(guard,snapshots=SimpleNamespace(resolve=resolve),activation_gate=gate)
    result=await service.generate(request,tenant_scope_id="tenant",context_id="context-one")
    assert result.result.text=="explicit-model-fixture" and all(task is owner for task in observed)
    assert result.delivery_authorization.delivery_sequence == 1
    assert result.delivery_authorization.output_sha256 == hashlib.sha256(b"explicit-model-fixture").hexdigest()
    with pytest.raises(ActivationBlocked):gate._active_execution()


def delivery_fixture(gate, request, snapshot):
    """Native/review result fixture only; the remote Mongo CAS remains real."""
    from skeleton.ai.runtime.inference.local import LocalInferenceResult
    from skeleton.context.pre_delivery_guard import PreDeliveryReceipt
    generation = gate.review_authority(request, snapshot).to_dict()['generation_id']
    result = LocalInferenceResult('bounded reviewed fixture', 'fixture-only', 'a'*64, 3, 2)
    receipt = PreDeliveryReceipt(snapshot.root, 'e'*64, 'test-reviewer', request.digest,
        hashlib.sha256(result.text.encode()).hexdigest(), 'd'*64,
        '1'*64, '2'*64, 'f'*64, generation)
    return result, receipt


@pytest.mark.asyncio
async def test_delivery_authorizes_same_native_input_as_distinct_durable_executions(real_sources):
    gate, _, _, _, policy = await gate_fixture(real_sources)
    request = LocalInferenceRequest(prompt='same bytes', instructions='test policy')
    snapshot = TrustedContextSnapshot(merkle_root(request_parts(request)), policy, 1, 'tenant', 'context-one')
    receipts = []
    for execution in ['delivery-one', 'delivery-two']:
        async with gate.execution_scope(metadata(request, execution=execution)) as permit:
            result, reviewed = delivery_fixture(gate, request, snapshot)
            receipts.append(await gate.authorize_delivery(permit, request=request, result=result, receipt=reviewed))
    assert receipts[0].request_sha256 != receipts[1].request_sha256
    assert [item.delivery_sequence for item in receipts] == [1, 2]
    assert all(item.output_sha256 == hashlib.sha256(b'bounded reviewed fixture').hexdigest() for item in receipts)


@pytest.mark.asyncio
@pytest.mark.parametrize('field,value', [('review_generation_id','foreign-generation'),
    ('request_digest','8'*64), ('response_sha256','9'*64), ('review_policy_sha256','0'*64),
    ('preflight_binding_sha256',None), ('postflight_binding_sha256','1'*64)])
async def test_delivery_denies_changed_phase_binding_before_remote_cas(real_sources, field, value):
    from dataclasses import replace
    gate, epoch, _, _, policy = await gate_fixture(real_sources)
    request = LocalInferenceRequest(prompt='receipt tamper', instructions='test policy')
    snapshot = TrustedContextSnapshot(merkle_root(request_parts(request)), policy, 1, 'tenant', 'context-one')
    async with gate.execution_scope(metadata(request)) as permit:
        result, reviewed = delivery_fixture(gate, request, snapshot)
        with pytest.raises(ActivationBlocked):
            await gate.authorize_delivery(permit, request=request, result=result, receipt=replace(reviewed, **{field:value}))
    row = await epoch._reader.find_one({'tenant_id':'tenant','actor_id':'owner'})
    assert not row.get('delivery_authorizations')


@pytest.mark.asyncio
async def test_revocation_acknowledged_after_cas_but_before_authorization_return_withholds_result(real_sources, monkeypatch):
    gate, epoch, _, _, policy = await gate_fixture(real_sources)
    async def fixture_authorizer(**scope):
        return scope == dict(tenant_id='tenant', actor_id='owner', expected_epoch=2, reason_code='operator-revoke')
    operator = MongoCanonicalSourceEpoch(epoch._database, source_binding=gate.source_binding,
        revocation_authorizer=fixture_authorizer)
    original = gate._source_verifier.authorize_delivery
    async def revoke_after_authorization(**kwargs):
        authorized = await original(**kwargs)
        await operator.revoke_actor(tenant_id='tenant', actor_id='owner', expected_epoch=2, reason_code='operator-revoke')
        return authorized
    monkeypatch.setattr(gate._source_verifier, 'authorize_delivery', revoke_after_authorization)
    request = LocalInferenceRequest(prompt='withhold revoked', instructions='test policy')
    snapshot = TrustedContextSnapshot(merkle_root(request_parts(request)), policy, 1, 'tenant', 'context-one')
    async with gate.execution_scope(metadata(request)) as permit:
        result, reviewed = delivery_fixture(gate, request, snapshot)
        with pytest.raises(ActivationBlocked):
            await gate.authorize_delivery(permit, request=request, result=result, receipt=reviewed)
