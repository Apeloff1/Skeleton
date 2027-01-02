"""Real populated Mongo retirement and authenticated governance regressions.

Isolated qualification databases and explicit migration fixtures come from
real_sources. EngineClient reaches the real engine governance/admission routes
and durable registry through ASGI; no model or installation qualification is
claimed. Protocol faults alter actual acknowledged responses, not authority.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI

from backend.tests.test_guarded_source_custody import real_sources  # noqa: F401
from core import canonical_memory
from core.canonical_memory import CanonicalMemoryWithdrawalError, CanonicalMemoryWithdrawalOwner
from core.engine_client import EngineClient, EngineClientConfig
from skeleton.api.engine_authority import EngineAuthorityRegistry, EngineServiceGrant
from skeleton.api.engine_routes import _engine_service, _engine_service_token, router
from skeleton.api.engine_service import EngineExecutionService, SQLiteEngineSubmissionStore
from skeleton.context.sources.memory import memory_record_segment
from skeleton.contracts.memory_record import MemoryKind, MemoryState, MemoryWriteProposal
from skeleton.intelligence.admission_runtime import AdmissionRuntime
from skeleton.intelligence.quota import TenantQuota, TenantQuotaLedger
from skeleton.memory.core import InMemoryTFIDFStore
from skeleton.memory.projection import AsyncMemoryProjectionCoordinator, TFIDFStoreProjection
from skeleton.memory.writeback import AsyncGovernedMemoryWriter, MemoryWritebackError
from skeleton.persistence.execution_repository import SQLiteExecutionRepository
from skeleton.persistence.memory_repository import MemoryConflict, MemoryNotFound, MongoMemoryRepository
from skeleton.persistence.mongo_source_epoch import MongoSourceEpochError
from skeleton.vault.data_lifecycle import DataLifecycleRegistry, DeletionAction
from skeleton.vault.governance_registry import GovernanceRegistry
from skeleton.vault.lifecycle_adapters import MongoMemoryLifecycleAdapter


TENANT, ACTOR, NAMESPACE = "tenant", "owner", "assistant"
TOKEN = "retirement-real-engine-service-token-" + "x" * 40
FIELD = "_canonical_memory_retirement"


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
        return httpx.Response(response.status_code, content=body,
            headers=response.headers, request=request)


@pytest_asyncio.fixture
async def withdrawal(real_sources, tmp_path, monkeypatch):
    _, binding, epoch, application, _, _ = real_sources
    lifecycle = DataLifecycleRegistry(tmp_path / "retirement-governance.json")
    governance = GovernanceRegistry(lifecycle)
    ledger = TenantQuotaLedger()
    admission = AdmissionRuntime(quota_ledger=ledger, default_tenant_quota=TenantQuota(
        window_id="retirement-real-engine", max_operations=100,
        max_input_tokens=1_000_000, max_output_tokens=1_000_000, max_cost_usd=100,
        max_tool_calls=100, max_artifact_bytes=1_000_000_000,
        max_storage_bytes=1_000_000_000, max_concurrent_operations=8))
    grants = EngineAuthorityRegistry([EngineServiceGrant(service_principal="codedock-backend",
        scopes=frozenset({"engine:governance", "engine:admission"}),
        tenant_ids=frozenset({TENANT}), capabilities=frozenset({"assistant.chat"}))])
    service = EngineExecutionService(SQLiteExecutionRepository(tmp_path / "retirement-execution.sqlite3"),
        SQLiteEngineSubmissionStore(tmp_path / "retirement-submission.sqlite3"), grants,
        admission_runtime=admission, governance_registry=governance)
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.dependency_overrides[_engine_service] = lambda: service
    app.dependency_overrides[_engine_service_token] = lambda: TOKEN
    transport = ObservedEngineTransport(app)
    client = EngineClient(EngineClientConfig(base_url="http://skeleton:8001", service_token=TOKEN),
        transport=transport)
    writer = AsyncGovernedMemoryWriter(application.memory,
        storage_admitter=client.admit_storage_write,
        governance_reconciler=client.reconcile_governed_write)
    owner = CanonicalMemoryWithdrawalOwner(repository=application.memory,
        writer=writer, engine_client=client)
    monkeypatch.setattr(canonical_memory, "_canonical_memory_withdrawal_owner", owner)
    monkeypatch.setattr(canonical_memory, "canonical_memory_repository", application.memory)
    monkeypatch.setattr(canonical_memory, "canonical_memory_writer", writer)
    monkeypatch.setattr(canonical_memory, "_engine_client", client)
    proposals = {}
    async def seed(*, content="Canonical retained memory.", expires_at=None):
        now = datetime.now(timezone.utc)
        proposed = now - timedelta(hours=2) if expires_at is not None and expires_at <= now else now
        proposal = MemoryWriteProposal(proposal_id=str(uuid4()), tenant_id=TENANT,
            namespace=NAMESPACE, subject_id=ACTOR, kind=MemoryKind.SEMANTIC,
            idempotency_key="retirement-seed:" + str(uuid4()), proposed_at=proposed,
            content=content, provenance_refs=("user-policy:explicit-memory",),
            source_operation_id=str(uuid4()), expires_at=expires_at)
        writer.stage(proposal)
        record = await writer.commit(proposal.proposal_id, now=proposed)
        proposals[record.memory_id] = proposal
        return record
    target = await seed(content="Target zephyr memory.")
    independent = await seed(content="Independent lavender memory.")
    state = SimpleNamespace(binding=binding, epoch=epoch, repository=application.memory,
        writer=writer, owner=owner, client=client, governance=governance,
        lifecycle=lifecycle, transport=transport, target=target, independent=independent,
        proposals=proposals, seed=seed)
    try:
        yield state
    finally:
        service.repository.close()
        service.submissions.close()


async def _arguments(state, *, record=None, mode="withdraw", **changes):
    record = state.target if record is None else record
    values = dict(tenant_id=TENANT, actor_id=ACTOR, namespace=NAMESPACE,
        memory_id=record.memory_id, expected_version=record.version,
        expected_epoch=await state.epoch.read_epoch(tenant_id=TENANT, actor_id=ACTOR, context_id=ACTOR),
        mode=mode)
    return values | changes


async def _row(state, record=None):
    return await state.repository.records.find_one({"memory_id": (record or state.target).memory_id})


@pytest.mark.asyncio
async def test_actual_populated_withdrawal_and_exact_repeat_preserve_other_memory(withdrawal):
    state = withdrawal
    arguments = await _arguments(state)
    before = state.independent.as_dict()
    result = await canonical_memory.withdraw_canonical_memory(**arguments)
    assert result["complete"] is True and result["state"] == "tombstoned"
    assert result["source_epoch"] == arguments["expected_epoch"] + 2
    assert result["projection_cleanup"] == "pending" and result["retained_history"] is True
    assert state.lifecycle.get(state.target.memory_id)["state"] == "deleted"
    assert (await state.repository.get(state.independent.memory_id,
        tenant_id=TENANT, namespace=NAMESPACE)).as_dict() == before
    with pytest.raises(MemoryNotFound):
        await state.repository.get(state.target.memory_id, tenant_id=TENANT, namespace=NAMESPACE)
    history = await state.repository.history(state.target.memory_id, tenant_id=TENANT, namespace=NAMESPACE)
    assert [revision.mutation for revision in history] == ["create", "tombstone"]
    events = await state.repository.pending_projection_events()
    assert [(event.memory_version, event.action) for event in events if event.memory_id == state.target.memory_id] == [(1, "upsert"), (2, "delete")]
    calls = list(state.transport.paths)
    assert await canonical_memory.withdraw_canonical_memory(**arguments) == result
    assert state.transport.paths == calls
    assert len(await state.repository.history(state.target.memory_id, tenant_id=TENANT, namespace=NAMESPACE)) == 2
    assert (await _row(state))[FIELD]["governance_receipt"] == result["governance_receipt"]
    assert await state.owner.withdraw(**(arguments | {"expected_version": 2,
        "expected_epoch": result["source_epoch"]})) == result


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["actor", "tenant", "version", "epoch", "boolean", "mode"])
async def test_foreign_or_stale_guards_never_retire_source(withdrawal, change):
    state = withdrawal
    args = await _arguments(state)
    updates = {"actor": {"actor_id": "neighbor"}, "tenant": {"tenant_id": "foreign"},
        "version": {"expected_version": 2}, "epoch": {"expected_epoch": args["expected_epoch"] - 2},
        "boolean": {"expected_version": True}, "mode": {"mode": "force"}}
    with pytest.raises((CanonicalMemoryWithdrawalError, MemoryConflict, MongoSourceEpochError)):
        await state.owner.withdraw(**(args | updates[change]))
    assert (await _row(state))["state"] == "active"
    assert state.lifecycle.get(state.target.memory_id)["state"] == "active"


@pytest.mark.asyncio
async def test_real_expired_active_row_emits_expire_revision_and_future_expiry_denies(withdrawal):
    state = withdrawal
    expired = await state.seed(expires_at=datetime.now(timezone.utc) - timedelta(minutes=5))
    assert expired.state is MemoryState.ACTIVE
    result = await state.owner.withdraw(**await _arguments(state, record=expired, mode="expiry"))
    assert result["complete"] is True and result["mode"] == "expiry"
    history = await state.repository.history(expired.memory_id, tenant_id=TENANT, namespace=NAMESPACE)
    assert [revision.mutation for revision in history] == ["create", "expire"]
    assert any(event.memory_id == expired.memory_id and event.action == "delete"
        for event in await state.repository.pending_projection_events())
    future = await state.seed(expires_at=datetime.now(timezone.utc) + timedelta(days=1))
    with pytest.raises(CanonicalMemoryWithdrawalError, match="has not expired"):
        await state.owner.withdraw(**await _arguments(state, record=future, mode="expiry"))
    assert (await _row(state, future))["state"] == "active"


@pytest.mark.asyncio
async def test_actual_mongo_lifecycle_adapter_expires_active_row(withdrawal):
    state = withdrawal
    expired = await state.seed(expires_at=datetime.now(timezone.utc) - timedelta(minutes=5))
    action = DeletionAction(record_id=expired.memory_id, tenant_id=TENANT, target="memory",
        source_ref=MongoMemoryLifecycleAdapter.source_ref(NAMESPACE, expired.memory_id), reason="retention-expired")
    await MongoMemoryLifecycleAdapter(state.repository).delete(action)
    assert (await state.repository.history(expired.memory_id, tenant_id=TENANT, namespace=NAMESPACE))[-1].mutation == "expire"


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["tenant", "target", "source", "extra"])
async def test_malformed_actual_governance_plan_never_enters_source_writer(withdrawal, change):
    state = withdrawal
    args = await _arguments(state)
    def fault(request, payload):
        if request.url.path.endswith("/governance/deletions"):
            if change == "tenant":
                payload["tenant_id"] = "foreign"
            elif change == "target":
                payload["actions"][0]["target"] = "conversation"
            elif change == "source":
                payload["actions"][0]["source_ref"] = "memory://foreign/" + state.target.memory_id
            else:
                payload["actions"].append(dict(payload["actions"][0]))
            return payload
    state.transport.fault = fault
    with pytest.raises(CanonicalMemoryWithdrawalError):
        await state.owner.withdraw(**args)
    assert (await _row(state))["state"] == "active"
    assert await state.epoch.read_epoch(tenant_id=TENANT, actor_id=ACTOR, context_id=ACTOR) == args["expected_epoch"]


@pytest.mark.asyncio
async def test_source_race_at_acquisition_cas_does_not_retire_new_epoch(withdrawal, monkeypatch):
    state = withdrawal
    args = await _arguments(state)
    original = state.epoch.writer
    @asynccontextmanager
    async def raced_writer(*, tenant_id, actor_id, expected_epoch=None, **kwargs):
        if expected_epoch is not None:
            async with original(tenant_id=tenant_id, actor_id=actor_id):
                pass
        async with original(tenant_id=tenant_id, actor_id=actor_id,
            expected_epoch=expected_epoch, **kwargs):
            yield
    monkeypatch.setattr(state.epoch, "writer", raced_writer)
    with pytest.raises(MongoSourceEpochError):
        await state.owner.withdraw(**args)
    assert (await _row(state))["state"] == "active"
    assert await state.epoch.read_epoch(tenant_id=TENANT, actor_id=ACTOR, context_id=ACTOR) == args["expected_epoch"] + 2


@pytest.mark.asyncio
async def test_unshadowed_owner_inventory_and_existing_unacknowledged_tombstone_stay_held(withdrawal, monkeypatch):
    state = withdrawal
    with monkeypatch.context() as override:
        override.setattr(state.owner, "_publish_receipt", lambda *_: None)
        with pytest.raises(CanonicalMemoryWithdrawalError, match="inventory changed"):
            state.owner.verify_inventory()
    await state.repository.tombstone(state.target.memory_id, tenant_id=TENANT,
        namespace=NAMESPACE, expected_version=1)
    calls = list(state.transport.paths)
    with pytest.raises(CanonicalMemoryWithdrawalError, match="unverified"):
        await state.owner.withdraw(**await _arguments(state))
    assert state.transport.paths == calls
    assert state.lifecycle.get(state.target.memory_id)["state"] == "active"


@pytest.mark.asyncio
async def test_ambiguous_actual_tombstone_never_acknowledges_or_repairs_partial_source(withdrawal, monkeypatch):
    state = withdrawal
    args = await _arguments(state)
    original = state.repository.records.find_one_and_update
    calls = []
    async def lose_ack(*positional, **keywords):
        observed = await original(*positional, **keywords)
        calls.append(observed)
        raise TimeoutError("fixture actual tombstone CAS committed before acknowledgement loss")
    monkeypatch.setattr(state.repository.records, "find_one_and_update", lose_ack)
    with pytest.raises(TimeoutError):
        await state.owner.withdraw(**args)
    assert len(calls) == 1 and (await _row(state))["state"] == "tombstoned"
    assert state.lifecycle.get(state.target.memory_id)["state"] == "delete_pending"
    assert not any(path.endswith("/acknowledgements") for path in state.transport.paths)
    assert await state.repository.revisions.count_documents({"memory_id": state.target.memory_id}) == 1
    with pytest.raises(MongoSourceEpochError):
        await state.owner.withdraw(**args)
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_lost_actual_governance_ack_keeps_writing_and_denies_repeat(withdrawal):
    state = withdrawal
    args = await _arguments(state)
    acknowledgements = []
    def fault(request, payload):
        if request.url.path.endswith("/governance/deletions/acknowledgements"):
            acknowledgements.append(payload)
            raise httpx.ReadError("fixture lost acknowledgement after real registry commit", request=request)
    state.transport.fault = fault
    with pytest.raises(RuntimeError):
        await state.owner.withdraw(**args)
    assert len(acknowledgements) == 1 and state.lifecycle.get(state.target.memory_id)["state"] == "deleted"
    assert (await _row(state))["state"] == "tombstoned" and FIELD not in await _row(state)
    assert (await state.epoch._collection.find_one({"_id": state.epoch._key(TENANT, ACTOR)}))["phase"] == "writing"
    with pytest.raises(MongoSourceEpochError):
        await state.owner.withdraw(**args)
    assert len(acknowledgements) == 1


@pytest.mark.asyncio
async def test_explicit_repeat_recovers_observed_stable_receipt_after_lost_epoch_ack(withdrawal, monkeypatch):
    state = withdrawal
    args = await _arguments(state)
    original = state.epoch._bounded_mutation
    attempts = []
    async def uncertain(operation):
        observed = await original(operation)
        attempts.append(observed)
        if len(attempts) == 2:
            raise TimeoutError("fixture actual STABLE CAS committed before acknowledgement loss")
        return observed
    monkeypatch.setattr(state.epoch, "_bounded_mutation", uncertain)
    with pytest.raises(MongoSourceEpochError):
        await state.owner.withdraw(**args)
    assert len(attempts) == 2
    result = await state.owner.withdraw(**args)
    assert result["complete"] is True and result["source_epoch"] == args["expected_epoch"] + 2
    assert len(attempts) == 2


@pytest.mark.asyncio
async def test_cancellation_retains_physical_tombstone_custody_until_drain(withdrawal, monkeypatch):
    state = withdrawal
    args = await _arguments(state)
    entered, release = asyncio.Event(), asyncio.Event()
    original = state.repository.records.find_one_and_update
    async def hold_ack(*positional, **keywords):
        observed = await original(*positional, **keywords)
        entered.set()
        await release.wait()
        return observed
    monkeypatch.setattr(state.repository.records, "find_one_and_update", hold_ack)
    operation = asyncio.create_task(state.owner.withdraw(**args))
    try:
        await asyncio.wait_for(entered.wait(), timeout=3)
        operation.cancel()
        await asyncio.sleep(0)
        assert not operation.done()
        assert (await state.epoch._collection.find_one({"_id": state.epoch._key(TENANT, ACTOR)}))["phase"] == "writing"
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(operation, timeout=3)
        assert (await _row(state))["state"] == "tombstoned" and FIELD not in await _row(state)
        with pytest.raises(MongoSourceEpochError):
            await state.epoch.read_epoch(tenant_id=TENANT, actor_id=ACTOR, context_id=ACTOR)
    finally:
        release.set()
        await asyncio.gather(operation, return_exceptions=True)


@pytest.mark.asyncio
async def test_old_projection_and_proposal_cannot_restore_withdrawn_source(withdrawal):
    state = withdrawal
    store = InMemoryTFIDFStore()
    projection = TFIDFStoreProjection("retirement-test", store)
    projection.upsert(state.target)
    assert any(row.chunk.chunk_id == state.target.memory_id for row in store.query("zephyr"))
    await state.owner.withdraw(**await _arguments(state))
    retired = await state.repository.get(state.target.memory_id,
        tenant_id=TENANT, namespace=NAMESPACE, include_tombstoned=True)
    with pytest.raises(ValueError, match="tombstoned"):
        memory_record_segment(retired, tenant_id=TENANT, purpose="model-inference")
    report = await AsyncMemoryProjectionCoordinator(state.repository).dispatch_pending(
        projections=(projection,), limit=16)
    assert report.degraded is False
    assert all(row.chunk.chunk_id != state.target.memory_id for row in store.query("zephyr"))
    state.writer.stage(state.proposals[state.target.memory_id])
    with pytest.raises(MemoryWritebackError):
        await state.writer.commit(state.proposals[state.target.memory_id].proposal_id)
    assert (await _row(state))["state"] == "tombstoned"
    reopened = MongoMemoryRepository(state.repository.records.database, canonical_source_epoch=state.epoch)
    with pytest.raises(MemoryNotFound):
        await reopened.get(state.target.memory_id, tenant_id=TENANT, namespace=NAMESPACE)
