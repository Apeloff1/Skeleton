"""Canonical final bytes across signed review, real delivery CAS and memory.

The output model, native identity and signed review transport are explicit
deterministic protocol fixtures. Mongo, source custody, delivery authorization
and the governed delegated writer are real isolated qualification owners.
These cases do not qualify trained model output or deployment activation.
"""
from __future__ import annotations

import asyncio
from contextvars import ContextVar
from hashlib import sha256
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives import serialization

from backend.tests.test_guarded_memory_writeback import (
    ACTOR, NAMESPACE, TENANT, memory_writeback, real_sources,  # noqa: F401
)
from skeleton.ai.runtime.inference.compose_activation import (
    ActivationPhase, ExecutionScopedMongoGuardedActivation, _ScopedNativeIdentityWorker,
)
from skeleton.ai.runtime.inference.guarded_service import CanonicalGuardedLocalService
from skeleton.ai.runtime.inference.local import (
    CallableLocalModel, LocalInferenceEngine, LocalInferenceRequest,
    LocalInferenceResult, LocalModelAdapter,
)
from skeleton.ai.runtime.inference.reviewer_custody import ReviewerCustodyVerifier
from skeleton.context.pre_delivery_guard import (
    GuardedLocalInference, TrustedContextSnapshot, merkle_root, request_parts,
)
from skeleton.context.sealed_sandwich import SealedContextError, SealedContextIntegrityError
from skeleton.intelligence.execution_runtime import ExecutionVerificationDecision
from skeleton.provider_runtime import ProviderRequest
from skeleton.testing.test_bound_review_v2 import signed_client  # noqa: F401


RAW_OUTPUT = " \t\nÅngström, 雪, 👩🏽‍💻\nThe exact reviewed answer.\u2003\r\n"
CANONICAL_OUTPUT = RAW_OUTPUT.strip()


class _NativeIdentityFixture:
    """Stable test identity only; never an admitted native process."""

    model_digest, runtime_digest, tokenizer_digest = (letter * 64 for letter in "abc")
    session_custody_digest = "f" * 64

    def assert_identity(self):
        pass

    def assert_live_session(self, expected_custody_digest):
        assert expected_custody_digest == self.session_custody_digest

    def artifact_pins(self):
        return {"server_sha256": "e" * 64, "runtime_libraries": {"fixture": "f" * 64},
                "renderer": "fixture-only"}

    def execution_session_custody(self):
        return {"session_id": "fixture-only-native-child", "pid": 123}


async def _pipeline(state, signed, *, output=RAW_OUTPUT, mutate_after_review=False):
    reviewer, _, anchor = signed
    handoff = state.command.compiled_context
    context_id = handoff.context_id
    native = LocalInferenceRequest(instructions=handoff.instructions, prompt=handoff.prompt,
        history=handoff.history, max_output_tokens=128)
    snapshot = TrustedContextSnapshot(merkle_root(request_parts(native)),
        sha256(native.instructions.encode()).hexdigest(), 1, TENANT, context_id)
    observations = SimpleNamespace(envelopes=[], results=[], generations=[])

    # Preserve the actual signed client verification. Observation and the
    # adversarial mutation occur around its real protocol implementation.
    signed_review = reviewer.review_bound
    def observe_review(envelope):
        observations.envelopes.append(envelope.to_dict())
        verdict = signed_review(envelope)
        if mutate_after_review and envelope.to_dict()["stage"] == "postflight":
            object.__setattr__(observations.review_result, "text", "Changed after signed review.")
        return verdict
    reviewer.review_bound = observe_review

    class SourceSnapshot:
        async def resolve(self, *, tenant_scope_id, context_id, request_digest):
            assert (tenant_scope_id, context_id) == (TENANT, handoff.context_id)
            assert len(request_digest) == 64
            await state.epoch.read_epoch(tenant_id=TENANT, actor_id=ACTOR, context_id=context_id)
            return snapshot

    # Only native process qualification is replaced by an explicit identity
    # fixture. All gate methods, real source probes, signed reviewer custody,
    # actor-row delivery CAS and delegated-memory proof remain unmodified.
    gate = object.__new__(ExecutionScopedMongoGuardedActivation)
    gate._database, gate._epoch = state.epoch._database, state.epoch
    gate._backend = _NativeIdentityFixture()
    gate._reviewer, gate._reviewer_authority_id = reviewer, anchor.authority_id
    gate._reviewer_trust_anchor = anchor
    gate._reviewer_verifier = ReviewerCustodyVerifier(reviewer=reviewer,
        authority_id=anchor.authority_id, trust_anchor=anchor)
    gate._source_binding, gate._source_verifier = state.binding, state.verifier
    gate._source_public_key = state.verifier._key.public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    gate._tenant_id, gate._actor_id, gate._context_id = TENANT, ACTOR, context_id
    gate._identity = (gate._backend.model_digest, gate._backend.runtime_digest,
                      gate._backend.tokenizer_digest)
    gate._session_digest = gate._backend.session_custody_digest
    gate._policy_version, gate._policy_sha256 = 1, snapshot.policy_sha256
    gate._phase, gate._generation, gate._next_execution = ActivationPhase.BLOCKED, 0, 0
    gate._lock, gate._parent_custody, gate._scope_resolver = asyncio.Lock(), None, None
    gate._execution = ContextVar("fixture.final-text-execution", default=None)
    gate._identity_worker = _ScopedNativeIdentityWorker(gate._verify_backend)
    async def scope(*, tenant_scope_id, context_id, request_digest):
        assert (tenant_scope_id, context_id) == (TENANT, handoff.context_id)
        assert state.service.execution_start_allowed(state.command) is True
        return dict(execution_id=state.request.execution_id, tenant_id=TENANT,
                    actor_id=ACTOR, context_id=context_id, request_digest=request_digest)
    gate.set_scope_resolver(scope)
    await gate.activate()

    def infer(request, cancel):
        result = LocalInferenceResult(text=output, model_id="fixture-final-text",
            model_digest="a" * 64, input_tokens=1, output_tokens=16,
            response_id="fixture-native-raw", execution_receipt_digest="9" * 64)
        observations.results.append(result)
        return result
    model = CallableLocalModel(model_id="fixture-final-text", model_digest="a" * 64, runner=infer)
    engine = LocalInferenceEngine(model, cache_size=2, require_guarded_context=True)
    guard = GuardedLocalInference(engine, reviewer=reviewer, require_bound_review=True,
        review_authority=gate.review_authority,
        tokenize=lambda text: tuple(text.encode()), detokenize=lambda ids: bytes(ids).decode(),
        review_timeout_seconds=30)
    validated_delivery = guard._validate_delivery
    def observe_delivery(*args, **kwargs):
        result, receipt = validated_delivery(*args, **kwargs)
        observations.review_result = result
        return result, receipt
    guard._validate_delivery = observe_delivery
    service = CanonicalGuardedLocalService(guard, snapshots=SourceSnapshot(),
        source_timeout_seconds=30, activation_gate=gate)
    guarded_generate = service.generate
    async def observe_generation(*args, **kwargs):
        generation = await guarded_generate(*args, **kwargs)
        observations.generations.append(generation)
        return generation
    service.generate = observe_generation
    adapter = LocalModelAdapter(engine, guarded_service=service, require_guarded_inference=True)
    provider_request = ProviderRequest(instructions=native.instructions, prompt=native.prompt,
        max_output_tokens=128, tenant_id=TENANT, context_id=context_id,
        operation_id=state.request.operation_id, execution_id=state.request.execution_id,
        turn_id=handoff.turn_id, context_digest=snapshot.root,
        context_source_snapshot=handoff.source_snapshot,
        context_compiler_version=handoff.compiler_version)
    return SimpleNamespace(adapter=adapter, request=provider_request, engine=engine,
                           gate=gate, observations=observations)


async def _records(state):
    return await state.application.memory.list_subject(tenant_id=TENANT,
        namespace=NAMESPACE, subject_id=ACTOR)


@pytest.mark.asyncio
async def test_whitespace_is_canonical_before_signed_postflight_cas_and_actual_memory(
        memory_writeback, signed_client):
    state = memory_writeback
    pipeline = await _pipeline(state, signed_client)
    try:
        response = await pipeline.adapter.generate(pipeline.request)
        observed = pipeline.observations
        generation = observed.generations[-1]
        postflight = observed.envelopes[-1]["exact_postflight_output_and_sha256"]
        digest = sha256(CANONICAL_OUTPUT.encode()).hexdigest()
        assert response.text == generation.result.text == postflight["text"] == CANONICAL_OUTPUT
        assert generation.receipt.response_sha256 == postflight["sha256"] == digest
        assert generation.delivery_authorization.output_sha256 == digest
        assert generation.raw_generation.text == observed.results[0].text == RAW_OUTPUT
        assert generation.raw_generation.execution_receipt_digest == response.execution_receipt_digest == "9" * 64
        assert pipeline.engine._cache
        assert all(entry.result.text == RAW_OUTPUT for entry in pipeline.engine._cache.values())
        assert [row["stage"] for row in observed.envelopes] == ["preflight", "postflight"]

        # The actual terminal contract performs no further byte change, and
        # finalization consumes the exact proof recorded by the real gate/CAS.
        terminal = ExecutionVerificationDecision(passed=True,
            receipt={"policy_satisfied": True, "outcome": "passed"},
            evidence_refs=("signed-postflight:" + generation.receipt.postflight_binding_sha256,),
            final_output=response.text)
        assert terminal.final_output.encode() == CANONICAL_OUTPUT.encode()
        bindings = await state.delegated.finalize(state.request, terminal.final_output, {})
        records = await _records(state)
        assert len(records) == 1 and records[0].content.encode() == terminal.final_output.encode()
        assert bindings.memory_refs == ("memory:" + records[0].memory_id,)
        assert await state.worker.challenges.count_documents(
            {"operation": "delivery_authorize", "state": "consumed"}) == 1
        assert await state.worker.challenges.count_documents(
            {"operation": "memory_commit", "state": "consumed"}) == 1
    finally:
        await pipeline.adapter.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("output", ["", " \t\n\r\u2003"])
async def test_empty_canonical_output_never_reaches_postflight_cas_or_memory(
        memory_writeback, signed_client, output):
    state = memory_writeback
    pipeline = await _pipeline(state, signed_client, output=output)
    try:
        with pytest.raises(SealedContextError, match="output is empty"):
            await pipeline.adapter.generate(pipeline.request)
        assert [row["stage"] for row in pipeline.observations.envelopes] == ["preflight"]
        assert not pipeline.observations.generations
        assert not state.verifier._reviewed_deliveries
        assert await state.worker.challenges.count_documents({"operation": "delivery_authorize"}) == 0
        assert await state.worker.challenges.count_documents({"operation": "memory_commit"}) == 0
        assert await _records(state) == ()
    finally:
        await pipeline.adapter.close()


@pytest.mark.asyncio
async def test_changed_after_signed_postflight_is_denied_before_cas_or_memory(
        memory_writeback, signed_client):
    state = memory_writeback
    pipeline = await _pipeline(state, signed_client, output=CANONICAL_OUTPUT,
                               mutate_after_review=True)
    try:
        with pytest.raises(SealedContextIntegrityError, match="output changed"):
            await pipeline.adapter.generate(pipeline.request)
        assert [row["stage"] for row in pipeline.observations.envelopes] == ["preflight", "postflight"]
        assert not pipeline.observations.generations
        assert not state.verifier._reviewed_deliveries
        assert await state.worker.challenges.count_documents({"operation": "delivery_authorize"}) == 0
        assert await state.worker.challenges.count_documents({"operation": "memory_commit"}) == 0
        assert await _records(state) == ()
    finally:
        await pipeline.adapter.close()
