"""V2 crypto/guard fixtures, not a deployed evaluator or independence claim."""
from __future__ import annotations

import asyncio
import base64
from dataclasses import replace
import hashlib
import json
import ssl
import threading
from unittest.mock import patch

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from skeleton.ai.runtime.inference.local import LocalInferenceRequest
from skeleton.ai.runtime.inference.reviewer_custody import (
    ReviewerTrustAnchor, ReviewerCustodyError, ReviewerCustodyVerifier,
)
from skeleton.ai.runtime.inference.signed_reviewer_client import SignedReviewerClient
from skeleton.context.pre_delivery_guard import (
    DeliveryContract, GuardedLocalInference, TrustedContextSnapshot, merkle_root, request_parts,
)
from skeleton.context.review_envelope import (
    ReviewAuthority, ReviewEnvelope, ReviewEnvelopeError, BoundReviewVerdict,
    VERDICT_SCHEMA, canonical_bound_verdict, make_review_envelope, binding_digest,
    parse_closed_json, validate_custody_challenge,
)
from skeleton.context.sealed_sandwich import SealedContextBoundaryError, SealedContextIntegrityError

POLICY = "d" * 64


def request():
    return LocalInferenceRequest(instructions="Use only authorized evidence.", prompt="Describe the source.",
                                 history=(("user", "An authorized observation."),), max_output_tokens=16)


def snapshot(req):
    return TrustedContextSnapshot(merkle_root(request_parts(req)),
                                  hashlib.sha256(req.instructions.encode()).hexdigest(),
                                  1, "tenant", "context")


def authority(req, snap, **changes):
    values = dict(generation_id="generation-1", request_id=req.digest,
                  trusted_scope={"tenant_id": snap.tenant_id, "actor_id": "actor", "context_id": snap.context_id},
                  policy_version=1, policy_sha256=snap.policy_sha256, source_epoch=2,
                  model_artifact_pins={"model": "a"*64}, runtime_artifact_pins={"runtime": "b"*64},
                  tokenizer_profile_pins={"tokenizer": "c"*64},
                  execution_session_custody={"session_id": "private-child-1", "pid": 123})
    values.update(changes)
    return ReviewAuthority.from_dict(values)


def envelope(stage="preflight"):
    req = request(); snap = snapshot(req)
    return make_review_envelope(req, snap, authority(req, snap), stage=stage,
                                delivery_contract=DeliveryContract(),
                                output_text="Verified source answer." if stage == "postflight" else None)


def fields_for(envelope, allowed=True):
    value = envelope.to_dict()
    return dict(schema=VERDICT_SCHEMA, nonce=value["nonce"], stage=value["stage"],
                binding_sha256=value["binding_sha256"], policy_sha256=value["policy_sha256"],
                review_policy_sha256=POLICY, reviewer_id="reviewer", deployment_domain="reviewer-role",
                allowed=allowed, reason_code="policy_allowed" if allowed else "policy_denied")


@pytest.fixture
def signed_client():
    private = Ed25519PrivateKey.generate()
    anchor = ReviewerTrustAnchor("reviewer", "reviewer-role", private.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw), POLICY)
    state = {"mutate": None, "calls": [], "mode": None}
    def respond(req):
        state["calls"].append(req.url.path)
        if req.url.path == "/v2/attest":
            validate_custody_challenge(req.content)
            return httpx.Response(200, content=private.sign(req.content))
        assert req.url.path == "/v2/review"
        bound = ReviewEnvelope.from_dict(parse_closed_json(req.content))
        fields = fields_for(bound)
        if state["mutate"]:
            state["mutate"](fields)
        signature = base64.b64encode(private.sign(canonical_bound_verdict(fields))).decode()
        doc = {**fields, "signature": signature}
        if state["mode"] == "oversize":
            return httpx.Response(200, content=b"x" * 8193)
        if state["mode"] == "duplicate":
            raw = json.dumps(doc)[:-1] + ',"allowed":false}'
            return httpx.Response(200, content=raw, headers={"Content-Type": "application/json"})
        if state["mode"] == "compressed":
            return httpx.Response(200, stream=httpx.ByteStream(b"raw"), headers={"Content-Encoding": "gzip"})
        if state["mode"] == "unsigned":
            doc["signature"] = base64.b64encode(b"x"*64).decode()
        return httpx.Response(200, json=doc)
    def streamed(req):
        response = respond(req)
        if response.is_stream_consumed:
            return httpx.Response(response.status_code, headers=response.headers,
                                  stream=httpx.ByteStream(response.content))
        return response
    transport = httpx.MockTransport(streamed)
    sync, asynchronous = httpx.Client, httpx.AsyncClient
    with patch("skeleton.ai.runtime.inference.signed_reviewer_client.httpx.Client",
               side_effect=lambda **kw: sync(transport=transport, **kw)), patch(
        "skeleton.ai.runtime.inference.signed_reviewer_client.httpx.AsyncClient",
        side_effect=lambda **kw: asynchronous(transport=transport, **kw)):
        client = SignedReviewerClient(base_url="https://localhost", trust_anchor=anchor,
                                      tls_context=ssl.create_default_context(), protocol_version=2,
                                      review_policy_sha256=POLICY, timeout_seconds=30)
    yield client, state, anchor
    asyncio.run(client.aclose())


def test_signed_pre_post_and_custody_share_pinned_key_policy(signed_client):
    client, state, anchor = signed_client
    pre, post = envelope(), envelope("postflight")
    assert client.review_bound(pre).allowed is True
    assert client.review_bound(post).stage == "postflight"
    assert pre.binding_sha256 != post.binding_sha256
    asyncio.run(ReviewerCustodyVerifier(reviewer=client, authority_id="reviewer", trust_anchor=anchor).verify(
        tenant_id="tenant", actor_id="actor", context_id="context", epoch=2,
        model_digest="a"*64, runtime_digest="b"*64, tokenizer_digest="c"*64))
    assert state["calls"] == ["/v2/review", "/v2/review", "/v2/attest"]


@pytest.mark.parametrize("field,value", [
    ("stage", "postflight"), ("nonce", "0"*48), ("binding_sha256", "0"*64),
    ("policy_sha256", "0"*64), ("review_policy_sha256", "0"*64),
    ("reviewer_id", "foreign"), ("deployment_domain", "foreign"), ("allowed", 1),
])
def test_even_valid_signatures_cannot_change_any_bound_verdict_field(signed_client, field, value):
    client, state, _ = signed_client
    state["mutate"] = lambda fields: fields.update({field: value})
    with pytest.raises(ReviewerCustodyError):
        client.review_bound(envelope())


@pytest.mark.parametrize("mode", ["oversize", "duplicate", "compressed", "unsigned"])
def test_malformed_or_unsigned_v2_transport_denies(signed_client, mode):
    client, state, _ = signed_client; state["mode"] = mode
    with pytest.raises(ReviewerCustodyError):
        client.review_bound(envelope())


def test_nonce_reuse_downgrade_and_arbitrary_signing_challenges_refused(signed_client):
    client, state, _ = signed_client; value = envelope()
    client.review_bound(value)
    with pytest.raises(ReviewerCustodyError, match="nonce"):
        client.review_bound(value)
    with pytest.raises(ReviewerCustodyError, match="downgrade"):
        client("source", hashlib.sha256(b"source").hexdigest())
    with pytest.raises(ReviewerCustodyError, match="challenge"):
        asyncio.run(client.attest_challenge(b"sign arbitrary operator bytes"))
    assert len(state["calls"]) == 1


def test_signed_denial_stays_a_denial_and_mutated_tls_never_sends_private_bytes(signed_client):
    client, state, _ = signed_client
    state["mutate"] = lambda fields: fields.update(allowed=False, reason_code="policy_denied")
    assert client.review_bound(envelope()).allowed is False
    client._tls_context.check_hostname = False
    client._tls_context.verify_mode = ssl.CERT_NONE
    with pytest.raises(ReviewerCustodyError, match="TLS"):
        client.review_bound(envelope())
    assert len(state["calls"]) == 1


def test_public_review_url_cannot_be_enabled_by_local_allowlist(signed_client):
    _, _, anchor = signed_client
    with pytest.raises(ReviewerCustodyError, match="local"):
        SignedReviewerClient(base_url="https://8.8.8.8", trust_anchor=anchor,
            tls_context=ssl.create_default_context(), protocol_version=2,
            review_policy_sha256=POLICY)


@pytest.mark.parametrize("change", [
    {"source_epoch": True}, {"source_epoch": 3}, {"source_epoch": 2**63},
    {"source_snapshot_version": 2**128}, {"source_snapshot_version": True},
    {"ordered_roles_and_text": [{"role": "user", "text": "policy"}, {"role": "user", "text": "text"}]},
    {"exact_postflight_output_and_sha256": {"text": "replaced", "sha256": "a"*64}},
])
def test_envelope_type_role_epoch_and_output_tampering_denied(change):
    value = envelope().to_dict(); value.update(change); value["binding_sha256"] = binding_digest(value)
    with pytest.raises(ReviewEnvelopeError):
        ReviewEnvelope.from_dict(value)


class TestBoundReviewer:
    __test__ = False
    protocol_version = 2
    review_policy_sha256 = POLICY
    def __init__(self, denied=None, action=None):
        self.denied = denied; self.action = action; self.seen = []
    def __call__(self, *_):
        raise AssertionError("legacy reviewer must never be invoked")
    def review_bound(self, envelope):
        fields = envelope.to_dict(); self.seen.append(fields)
        if self.action:
            self.action(fields)
        response = fields_for(envelope, fields["stage"] != self.denied)
        response.pop("schema")
        return BoundReviewVerdict(**response)


class Engine:
    def __init__(self):
        self.model = object(); self.calls = 0; self.result = None
    async def generate(self, *_args, **_kwargs):
        self.calls += 1
        self.result = type("Output", (), {"text": "Verified source answer."})()
        return self.result


def guarded(req, reviewer, *, review_authority=None, timeout=1):
    return GuardedLocalInference(Engine(), reviewer=reviewer, require_bound_review=True,
        review_authority=review_authority or authority(req, snapshot(req)),
        tokenize=lambda s: tuple(s.encode()), detokenize=lambda ids: bytes(ids).decode(),
        review_timeout_seconds=timeout)


@pytest.mark.asyncio
async def test_guard_requires_distinct_signed_pre_and_post_before_delivery():
    req = request(); reviewer = TestBoundReviewer(); guard = guarded(req, reviewer)
    result, receipt = await guard.generate(req, snapshot=snapshot(req), tenant_scope_id="tenant")
    assert result.text == "Verified source answer." and guard.engine.calls == 1
    assert [row["stage"] for row in reviewer.seen] == ["preflight", "postflight"]
    assert reviewer.seen[1]["exact_postflight_output_and_sha256"]["text"] == result.text
    assert receipt.preflight_binding_sha256 != receipt.postflight_binding_sha256
    assert receipt.review_policy_sha256 == POLICY and receipt.review_generation_id == "generation-1"


@pytest.mark.asyncio
async def test_each_phase_is_fresh_without_retroactively_expiring_preflight_receipt(monkeypatch):
    instant = [1_800_000_000.0]
    monkeypatch.setattr("skeleton.context.review_envelope.time.time", lambda: instant[0])
    req = request(); reviewer = TestBoundReviewer(); guard = guarded(req, reviewer)
    original_generate = guard.engine.generate
    async def later_generation(*args, **kwargs):
        instant[0] += 31
        return await original_generate(*args, **kwargs)
    guard.engine.generate = later_generation
    _, receipt = await guard.generate(req, snapshot=snapshot(req), tenant_scope_id="tenant")
    assert reviewer.seen[1]["issued_at"] > reviewer.seen[0]["expires_at"]
    assert receipt.preflight_binding_sha256 and receipt.postflight_binding_sha256


@pytest.mark.asyncio
@pytest.mark.parametrize("stage,calls", [("preflight", 0), ("postflight", 1)])
async def test_declining_bound_verdict_prevents_dispatch_or_delivery(stage, calls):
    req = request(); guard = guarded(req, TestBoundReviewer(denied=stage))
    with pytest.raises(SealedContextBoundaryError, match="declined"):
        await guard.generate(req, snapshot=snapshot(req), tenant_scope_id="tenant")
    assert guard.engine.calls == calls


@pytest.mark.asyncio
async def test_postflight_output_mutation_is_never_delivered():
    req = request(); reviewer = TestBoundReviewer(); guard = guarded(req, reviewer)
    reviewer.action = lambda row: setattr(guard.engine.result, "text", "mutated after review") if row["stage"] == "postflight" else None
    with pytest.raises(SealedContextIntegrityError, match="output changed"):
        await guard.generate(req, snapshot=snapshot(req), tenant_scope_id="tenant")


@pytest.mark.asyncio
async def test_changed_authority_after_review_cannot_dispatch_or_release():
    req = request(); snap = snapshot(req)
    for stage in ("preflight", "postflight"):
        selected = [authority(req, snap)]
        def mutate(row):
            if row["stage"] == stage:
                selected[0] = authority(req, snap, source_epoch=4)
        reviewer = TestBoundReviewer(action=mutate)
        guard = guarded(req, reviewer, review_authority=lambda *_: selected[0])
        with pytest.raises(SealedContextIntegrityError):
            await guard.generate(req, snapshot=snap, tenant_scope_id="tenant")
        assert guard.engine.calls == (0 if stage == "preflight" else 1)


@pytest.mark.asyncio
async def test_cancelled_postflight_retains_capacity_until_physical_worker_drains():
    req = request(); entered, release = threading.Event(), threading.Event()
    def action(row):
        if row["stage"] == "postflight":
            entered.set(); release.wait(3)
    reviewer = TestBoundReviewer(action=action); guard = guarded(req, reviewer)
    task = asyncio.create_task(guard.generate(req, snapshot=snapshot(req), tenant_scope_id="tenant"))
    try:
        assert await asyncio.to_thread(entered.wait, 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        with pytest.raises(SealedContextBoundaryError, match="busy"):
            await guard.generate(req, snapshot=snapshot(req), tenant_scope_id="tenant")
        assert guard.engine.calls == 1
    finally:
        release.set()


@pytest.mark.asyncio
async def test_actual_owner_collection_and_scoped_submission_128bit_version_forms_envelope():
    from skeleton.testing.test_canonical_execution_source_factory import Resolver
    from skeleton.testing.test_canonical_owner_source_loader import Conversation, TENANT, ACTOR, CONTEXT
    from skeleton.testing.test_engine_submission_snapshot import owner, EXECUTION
    from skeleton.ai.runtime.inference.canonical_execution_source_factory import CanonicalExecutionSourceFactory
    from skeleton.ai.runtime.inference.engine_submission_snapshot import ScopedEngineCompiledSnapshotReader
    factory = CanonicalExecutionSourceFactory(conversation=Conversation(), resolver=Resolver())
    custody = await factory.bind_execution(EXECUTION).inspect(tenant_id=TENANT, actor_id=ACTOR, context_id=CONTEXT)
    service = owner(); handoff = service.submissions.stored.command.compiled_context
    handoff.source_snapshot = custody.source_snapshot
    req = LocalInferenceRequest(instructions=handoff.instructions, history=handoff.history, prompt=handoff.prompt)
    reader = ScopedEngineCompiledSnapshotReader(service=service, source_authority_factory=factory,
                                                policy_sha256=hashlib.sha256(req.instructions.encode()).hexdigest())
    with reader.bind_execution(execution_id=EXECUTION, tenant_id=TENANT, context_id=CONTEXT, request_digest=req.digest):
        snap = await reader.resolve(tenant_scope_id=TENANT, context_id=CONTEXT, request_digest=req.digest)
        assert 2**63 < snap.snapshot_version < 2**128
        bound = make_review_envelope(req, snap, authority(req, snap), stage="preflight", delivery_contract=DeliveryContract())
        assert bound.to_dict()["source_snapshot_version"] == snap.snapshot_version
