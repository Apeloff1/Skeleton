"""Authentication and exact guard projection over the canonical retirement owner."""
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from backend.tests.test_guarded_source_custody import real_sources  # noqa: F401
from skeleton.contracts.memory_record import MemoryKind, MemoryWriteProposal


@pytest.mark.parametrize("changed", [{"actor_id": "neighbor"}, {"tenant_id": "neighbor"},
    {"expected_version": True}, {"expected_epoch": True}, {"expected_epoch": 3},
    {"namespace": " assistant"}, {"mode": "erase"}, {"now": "2099-01-01"}, {"plan_id": "forged"}])
def test_memory_withdrawal_body_cannot_supply_authority_or_ambiguous_guards(changed):
    from routes.ai import MemoryWithdrawalRequest
    with pytest.raises(ValidationError):
        MemoryWithdrawalRequest.model_validate({"namespace": "assistant", "expected_version": 1,
            "expected_epoch": 2, **changed})


@pytest.mark.asyncio
async def test_memory_route_uses_authenticated_actor_and_known_canonical_helper(monkeypatch):
    from routes import ai
    from core import canonical_memory
    captured = []
    async def withdrawal(**scope):
        captured.append(scope)
        return {"complete": True, "state": "tombstoned"}
    monkeypatch.setattr(canonical_memory, "withdraw_canonical_memory", withdrawal)
    memory_id = str(uuid4())
    result = await ai.withdraw_memory(memory_id,
        ai.MemoryWithdrawalRequest(namespace="assistant", expected_version=5, expected_epoch=20),
        user={"tenant_id": "tenant", "email": "owner"})
    assert result["complete"] is True
    assert captured == [{"tenant_id": "tenant", "actor_id": "owner", "memory_id": memory_id,
        "namespace": "assistant", "expected_version": 5, "expected_epoch": 20, "mode": "withdraw"}]


@pytest.mark.asyncio
async def test_memory_guard_reads_real_record_without_exposing_retained_content(real_sources, monkeypatch):
    from core import canonical_memory
    from routes import ai
    _, _, epoch, application, _, _ = real_sources
    repository = application.memory
    proposal = MemoryWriteProposal(proposal_id=str(uuid4()), tenant_id="tenant", namespace="assistant",
        subject_id="owner", kind=MemoryKind.SEMANTIC, idempotency_key="retirement-guard",
        proposed_at=datetime.now(timezone.utc), content="private memory payload")
    record = await repository.commit(proposal)
    monkeypatch.setattr(canonical_memory, "canonical_memory_repository", repository)
    guard = await ai.memory_retirement_guard(record.memory_id, namespace="assistant",
        user={"tenant_id": "tenant", "email": "owner"})
    assert guard["version"] == record.version and guard["source_epoch"] == 4
    assert "content" not in guard and "private memory payload" not in str(guard)
    with pytest.raises(HTTPException) as denied:
        await ai.memory_retirement_guard(record.memory_id, namespace="assistant",
            user={"tenant_id": "tenant", "email": "neighbor"})
    # A neighbor with no admitted actor epoch receives no memory projection.
    assert denied.value.status_code in {404, 503}
