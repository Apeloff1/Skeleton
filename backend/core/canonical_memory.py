"""Production canonical Mongo memory authority.

The backend owns the Mongo transport, while the Skeleton engine owns resource
admission and lifecycle governance. This module binds those two process
boundaries without creating a second quota or governance registry.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
from typing import Any
from uuid import UUID

from core.databases import core_db
from core.engine_client import EngineClient
from skeleton.contracts.memory_record import MemoryRecord, MemoryState, MemoryWriteProposal
from skeleton.memory.writeback import AsyncGovernedMemoryWriter
from skeleton.persistence.memory_repository import MemoryConflict, MongoMemoryRepository
from skeleton.persistence.mongo_source_epoch import MongoCanonicalSourceEpoch
from skeleton.persistence.source_writer_custody import SourceCustodyError, require_nonretrying_source_driver
from skeleton.vault.lifecycle_adapters import MongoMemoryLifecycleAdapter


class CanonicalMemoryUnavailable(RuntimeError):
    """Canonical memory writes cannot proceed without the engine boundary."""


class CanonicalMemoryWithdrawalError(CanonicalMemoryUnavailable):
    """One-record retirement is denied or its acknowledgement remains held."""


_RETIREMENT_FIELD = "_canonical_memory_retirement"
_WITHDRAWAL_METHODS = ("withdraw", "_withdraw_owned", "_publish_receipt", "verify_inventory")


def canonical_memory_withdrawal_inventory() -> dict:
    return {"schema": "skeleton.canonical-memory-withdrawal-writer.v1",
        "owner": "backend/core/canonical_memory.py", "methods": list(_WITHDRAWAL_METHODS),
        "modes": ["withdraw", "expiry"]}


def _withdrawal_bytes(value: object) -> bytes:
    try:
        encoded = json.dumps(value, sort_keys=True, separators=(",", ":"),
            ensure_ascii=True, allow_nan=False).encode("ascii")
    except (TypeError, ValueError, RecursionError):
        raise CanonicalMemoryWithdrawalError("memory retirement receipt is malformed") from None
    if len(encoded) > 16384:
        raise CanonicalMemoryWithdrawalError("memory retirement receipt exceeds bound")
    return encoded


def _retirement_text(value: object) -> bool:
    return type(value) is str and bool(value) and value == value.strip() and len(value) <= 512


def _retirement_timestamp(value: object) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


class CanonicalMemoryWithdrawalOwner:
    """Known backend owner of exact actor memory retirement, with no sweep API."""

    def __init__(self, *, repository, writer, engine_client):
        self.repository, self.writer, self.engine_client = repository, writer, engine_client
        self.epoch = getattr(repository, "canonical_source_epoch", None)
        self.verify_inventory()

    def verify_inventory(self) -> str:
        repository, writer, client, epoch = self.repository, self.writer, self.engine_client, self.epoch
        if (type(self) is not CanonicalMemoryWithdrawalOwner
                or type(repository) is not MongoMemoryRepository
                or type(writer) is not AsyncGovernedMemoryWriter or writer.repository is not repository
                or type(client) is not EngineClient or not client.config.service_token
                or type(epoch) is not MongoCanonicalSourceEpoch or epoch.source_binding is None
                or repository.canonical_source_epoch is not epoch
                or repository._source_epoch_required is not True):
            raise CanonicalMemoryWithdrawalError("known fenced canonical memory withdrawal owner required")
        for name in _WITHDRAWAL_METHODS:
            bound = getattr(self, name, None)
            if (getattr(bound, "__self__", None) is not self
                    or getattr(bound, "__func__", None) is not getattr(CanonicalMemoryWithdrawalOwner, name)):
                raise CanonicalMemoryWithdrawalError("memory withdrawal writer inventory changed")
        for name in ("get", "tombstone", "_ensure_revision_and_projection"):
            method = getattr(repository, name, None)
            if (getattr(method, "__self__", None) is not repository
                    or getattr(method, "__func__", None) is not getattr(MongoMemoryRepository, name)):
                raise CanonicalMemoryWithdrawalError("canonical memory writer binding changed")
        for name, callback in (("admit_storage_write", writer.storage_admitter),
                               ("reconcile_governed_write", writer.governance_reconciler)):
            if (getattr(callback, "__self__", None) is not client
                    or getattr(callback, "__func__", None) is not getattr(EngineClient, name)):
                raise CanonicalMemoryWithdrawalError("canonical memory governance binding changed")
        for name in ("request_governance_deletion", "acknowledge_governance_deletion"):
            method = getattr(client, name, None)
            if (getattr(method, "__self__", None) is not client
                    or getattr(method, "__func__", None) is not getattr(EngineClient, name)):
                raise CanonicalMemoryWithdrawalError("memory retirement governance owner changed")
        for collection, fixed in ((repository.records, "canonical_memory_records"),
                (repository.revisions, "canonical_memory_revisions"),
                (repository.projection_outbox, "canonical_memory_projection_outbox")):
            if (collection.name != fixed or collection.database.name != epoch.source_binding.memory_database
                    or collection.database.client is not epoch._database.client
                    or collection.write_concern.document.get("w") != "majority"
                    or collection.write_concern.document.get("j") is not True):
                raise CanonicalMemoryWithdrawalError("canonical memory withdrawal durability changed")
        require_nonretrying_source_driver(epoch._database)
        return sha256(_withdrawal_bytes(canonical_memory_withdrawal_inventory())).hexdigest()

    async def withdraw(self, *, tenant_id, actor_id, namespace, memory_id,
                       expected_version, expected_epoch, mode, now=None) -> dict:
        self.verify_inventory()
        MongoCanonicalSourceEpoch._key(tenant_id, actor_id)
        if (not _retirement_text(namespace) or "/" in namespace
                or type(memory_id) is not str or type(expected_version) is not int or expected_version < 1
                or type(expected_epoch) is not int or not 2 <= expected_epoch < (1 << 63) - 2
                or expected_epoch % 2 or type(mode) is not str or mode not in ("withdraw", "expiry")):
            raise CanonicalMemoryWithdrawalError("exact memory retirement scope and guards required")
        try:
            if str(UUID(memory_id)) != memory_id:
                raise ValueError
        except (ValueError, AttributeError):
            raise CanonicalMemoryWithdrawalError("canonical memory identity required") from None
        instant = datetime.now(timezone.utc) if now is None else now
        if type(instant) is not datetime or instant.tzinfo is None or instant.utcoffset() is None:
            raise CanonicalMemoryWithdrawalError("memory retirement time must be timezone-aware")
        instant = instant.astimezone(timezone.utc)
        uncertain = asyncio.Event()
        task = asyncio.create_task(self._withdraw_owned(tenant_id=tenant_id, actor_id=actor_id,
            namespace=namespace, memory_id=memory_id, expected_version=expected_version,
            expected_epoch=expected_epoch, mode=mode, now=instant, uncertain=uncertain),
            name="canonical-memory-retirement")
        cancelled = False
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                cancelled = True
                uncertain.set()
            except Exception:
                if not cancelled:
                    raise
                break
        if cancelled:
            task.exception()
            raise asyncio.CancelledError
        return task.result()

    async def _read_owned(self, *, tenant_id, actor_id, namespace, memory_id):
        current = await self.repository.get(memory_id, tenant_id=tenant_id,
            namespace=namespace, include_tombstoned=True)
        if (current.tenant_id, current.subject_id, current.namespace, current.memory_id) != (
                tenant_id, actor_id, namespace, memory_id):
            raise CanonicalMemoryWithdrawalError("memory retirement actor scope denied")
        document = await self.repository.records.find_one({
            "repository_namespace": self.repository.repository_namespace,
            "tenant_id": tenant_id, "subject_id": actor_id, "namespace": namespace,
            "memory_id": memory_id, "version": current.version, "state": current.state.value},
            {_RETIREMENT_FIELD: 1})
        if type(document) is not dict:
            raise MemoryConflict("memory changed during retirement read")
        return current, document.get(_RETIREMENT_FIELD)

    def _validate_plan(self, plan, *, tenant_id, memory_id, namespace, reason):
        fields = {"schema_version", "plan_id", "tenant_id", "reason", "created_at", "actions"}
        action = {"record_id": memory_id, "tenant_id": tenant_id, "target": "memory",
            "source_ref": MongoMemoryLifecycleAdapter.source_ref(namespace, memory_id), "reason": reason}
        if (type(plan) is not dict or set(plan) != fields or type(plan["schema_version"]) is not int
                or plan["schema_version"] != 1 or not _retirement_text(plan["plan_id"])
                or plan["tenant_id"] != tenant_id or plan["reason"] != reason
                or not _retirement_timestamp(plan["created_at"])
                or type(plan["actions"]) is not list or plan["actions"] != [action]):
            raise CanonicalMemoryWithdrawalError("exact one-record memory governance plan required")
        return json.loads(_withdrawal_bytes(plan))

    def _validate_ack(self, ack, *, plan_id, memory_id):
        fields = {"schema_version", "receipt_id", "plan_id", "record_id", "target", "state", "completed_at"}
        if (type(ack) is not dict or set(ack) != fields or type(ack["schema_version"]) is not int
                or ack["schema_version"] != 1 or not _retirement_text(ack["receipt_id"])
                or not _retirement_text(ack["plan_id"])
                or (ack["plan_id"], ack["record_id"], ack["target"], ack["state"])
                != (plan_id, memory_id, "memory", "deleted")
                or not _retirement_timestamp(ack["completed_at"])):
            raise CanonicalMemoryWithdrawalError("memory governance acknowledgement mismatch")
        return json.loads(_withdrawal_bytes(ack))

    def _observed_receipt(self, marker, *, current, epoch, expected_version, expected_epoch, mode):
        names = {"schema", "tenant_id", "actor_id", "namespace", "memory_id", "mode",
            "source_version", "memory_version", "source_epoch_before", "source_epoch_after",
            "governance_receipt", "receipt_sha256"}
        if (type(marker) is not dict or set(marker) != names
                or marker["schema"] != "skeleton.canonical-memory-retirement.v1"
                or (marker["tenant_id"], marker["actor_id"], marker["namespace"], marker["memory_id"], marker["mode"])
                != (current.tenant_id, current.subject_id, current.namespace, current.memory_id, mode)
                or type(marker["source_version"]) is not int or marker["source_version"] < 1
                or type(marker["memory_version"]) is not int or marker["memory_version"] != current.version
                or current.version != marker["source_version"] + 1
                or type(marker["source_epoch_before"]) is not int or marker["source_epoch_before"] < 2
                or marker["source_epoch_before"] % 2
                or type(marker["source_epoch_after"]) is not int
                or marker["source_epoch_after"] != marker["source_epoch_before"] + 2
                or epoch != marker["source_epoch_after"] or current.state is not MemoryState.TOMBSTONED
                or (expected_version, expected_epoch) not in (
                    (marker["source_version"], marker["source_epoch_before"]), (current.version, epoch))
                or marker["receipt_sha256"] != sha256(_withdrawal_bytes({
                    key: value for key, value in marker.items() if key != "receipt_sha256"})).hexdigest()):
            raise CanonicalMemoryWithdrawalError("existing memory retirement is unverified or source changed")
        acknowledgement = marker["governance_receipt"]
        if type(acknowledgement) is not dict:
            raise CanonicalMemoryWithdrawalError("existing memory acknowledgement is malformed")
        self._validate_ack(acknowledgement,
            plan_id=acknowledgement.get("plan_id"), memory_id=current.memory_id)
        return {"schema": "skeleton.canonical-memory-withdrawal.v1",
            "tenant_id": current.tenant_id, "actor_id": current.subject_id, "namespace": current.namespace,
            "memory_id": current.memory_id, "memory_version": current.version, "mode": mode,
            "state": "tombstoned", "source_epoch": epoch, "complete": True,
            "canonical_tombstone": True, "projection_cleanup": "pending", "retained_history": True,
            "governance_receipt": dict(marker["governance_receipt"])}

    async def _withdraw_owned(self, *, tenant_id, actor_id, namespace, memory_id,
                              expected_version, expected_epoch, mode, now, uncertain):
        scope = dict(tenant_id=tenant_id, actor_id=actor_id, context_id=actor_id)
        epoch = await self.epoch.read_epoch(**scope)
        current, marker = await self._read_owned(tenant_id=tenant_id, actor_id=actor_id,
            namespace=namespace, memory_id=memory_id)
        if await self.epoch.read_epoch(**scope) != epoch:
            raise MemoryConflict("memory source changed during retirement")
        if current.state is MemoryState.TOMBSTONED:
            return self._observed_receipt(marker, current=current, epoch=epoch,
                expected_version=expected_version, expected_epoch=expected_epoch, mode=mode)
        if marker is not None or current.version != expected_version or epoch != expected_epoch:
            raise MemoryConflict("memory retirement version or epoch conflict")
        if mode == "expiry" and (current.expires_at is None or current.expires_at > now):
            raise CanonicalMemoryWithdrawalError("canonical memory has not expired")
        reason = "retention-expired" if mode == "expiry" else "user-memory-withdrawal"
        plan = self._validate_plan(await self.engine_client.request_governance_deletion(
            tenant_id=tenant_id, record_ids=(memory_id,), reason=reason),
            tenant_id=tenant_id, namespace=namespace, memory_id=memory_id, reason=reason)
        if uncertain.is_set():
            raise CanonicalMemoryWithdrawalError("memory retirement cancelled before source admission")
        async with self.epoch.writer(tenant_id=tenant_id, actor_id=actor_id, expected_epoch=expected_epoch):
            self.verify_inventory()
            fresh, marker = await self._read_owned(tenant_id=tenant_id, actor_id=actor_id,
                namespace=namespace, memory_id=memory_id)
            if (fresh != current or marker is not None
                    or mode == "expiry" and (fresh.expires_at is None or fresh.expires_at > now)):
                raise MemoryConflict("memory changed before retirement mutation")
            confirmed = self._validate_plan(await self.engine_client.request_governance_deletion(
                tenant_id=tenant_id, record_ids=(memory_id,), reason=reason),
                tenant_id=tenant_id, namespace=namespace, memory_id=memory_id, reason=reason)
            if confirmed != plan or uncertain.is_set():
                raise CanonicalMemoryWithdrawalError("memory governance plan changed or cancellation pending")
            retired = await self.repository.tombstone(memory_id, tenant_id=tenant_id,
                namespace=namespace, expected_version=expected_version, now=now,
                _mutation="expire" if mode == "expiry" else "tombstone")
            acknowledgement = self._validate_ack(await self.engine_client.acknowledge_governance_deletion(
                tenant_id=tenant_id, plan_id=plan["plan_id"], record_id=memory_id, target="memory"),
                plan_id=plan["plan_id"], memory_id=memory_id)
            if uncertain.is_set():
                raise CanonicalMemoryWithdrawalError("memory retirement acknowledgement uncertain; actor held")
            marker = {"schema": "skeleton.canonical-memory-retirement.v1", "tenant_id": tenant_id,
                "actor_id": actor_id, "namespace": namespace, "memory_id": memory_id, "mode": mode,
                "source_version": expected_version, "memory_version": retired.version,
                "source_epoch_before": expected_epoch, "source_epoch_after": expected_epoch + 2,
                "governance_receipt": acknowledgement}
            marker["receipt_sha256"] = sha256(_withdrawal_bytes(marker)).hexdigest()
            await self._publish_receipt(retired, marker)
            if uncertain.is_set():
                raise CanonicalMemoryWithdrawalError("memory retirement receipt uncertain; actor held")
        observed = await self.epoch.read_epoch(**scope)
        return self._observed_receipt(marker, current=retired, epoch=observed,
            expected_version=expected_version, expected_epoch=expected_epoch, mode=mode)

    async def _publish_receipt(self, record: MemoryRecord, marker: dict) -> None:
        if type(record) is not MemoryRecord or type(marker) is not dict:
            raise CanonicalMemoryWithdrawalError("exact canonical retirement receipt required")
        self.epoch.require_actor_writer(tenant_id=record.tenant_id, actor_id=record.subject_id)
        if record.state is not MemoryState.TOMBSTONED:
            raise CanonicalMemoryWithdrawalError("only a canonical tombstone may acknowledge retirement")
        self._observed_receipt(marker, current=record, epoch=marker.get("source_epoch_after"),
            expected_version=marker.get("source_version"), expected_epoch=marker.get("source_epoch_before"),
            mode=marker.get("mode"))
        changed = await self.repository.records.update_one({
            "repository_namespace": self.repository.repository_namespace,
            "tenant_id": record.tenant_id, "subject_id": record.subject_id,
            "namespace": record.namespace, "memory_id": record.memory_id,
            "version": record.version, "state": MemoryState.TOMBSTONED.value,
            _RETIREMENT_FIELD: {"$exists": False}}, {"$set": {_RETIREMENT_FIELD: marker}})
        if changed.matched_count != 1 or changed.modified_count != 1:
            raise CanonicalMemoryWithdrawalError("memory retirement receipt publication uncertain")


def build_canonical_memory_authority(
    database: Any,
    engine_client: EngineClient | None,
    *, canonical_source_epoch=None,
) -> tuple[
    MongoMemoryRepository,
    AsyncGovernedMemoryWriter | None,
]:
    repository = MongoMemoryRepository(database, canonical_source_epoch=canonical_source_epoch)
    writer = (
        None
        if engine_client is None
        else AsyncGovernedMemoryWriter(
            repository,
            storage_admitter=engine_client.admit_storage_write,
            governance_reconciler=engine_client.reconcile_governed_write,
        )
    )
    return repository, writer


_engine_client = EngineClient.from_env()
canonical_memory_repository, canonical_memory_writer = (
    build_canonical_memory_authority(
        core_db,
        _engine_client,
    )
)
_canonical_memory_withdrawal_owner: CanonicalMemoryWithdrawalOwner | None = None


def bind_canonical_memory_withdrawal_owner() -> CanonicalMemoryWithdrawalOwner:
    """Bind once during trusted source startup, never from a request factory."""
    global _canonical_memory_withdrawal_owner
    if _canonical_memory_withdrawal_owner is None:
        _canonical_memory_withdrawal_owner = CanonicalMemoryWithdrawalOwner(
            repository=canonical_memory_repository, writer=canonical_memory_writer,
            engine_client=_engine_client)
    owner = _canonical_memory_withdrawal_owner
    if (type(owner) is not CanonicalMemoryWithdrawalOwner
            or owner.repository is not canonical_memory_repository
            or owner.writer is not canonical_memory_writer or owner.engine_client is not _engine_client):
        raise CanonicalMemoryWithdrawalError("canonical memory withdrawal binding changed")
    owner.verify_inventory()
    return owner


async def withdraw_canonical_memory(*, tenant_id: str, actor_id: str, namespace: str,
    memory_id: str, expected_version: int, expected_epoch: int, mode: str,
    now: datetime | None = None) -> dict:
    owner = _canonical_memory_withdrawal_owner
    if (type(owner) is not CanonicalMemoryWithdrawalOwner
            or owner.repository is not canonical_memory_repository
            or owner.writer is not canonical_memory_writer or owner.engine_client is not _engine_client):
        raise CanonicalMemoryWithdrawalError("canonical memory withdrawal is not bound")
    return await owner.withdraw(tenant_id=tenant_id, actor_id=actor_id, namespace=namespace,
        memory_id=memory_id, expected_version=expected_version, expected_epoch=expected_epoch,
        mode=mode, now=now)


async def ensure_canonical_memory_indexes() -> None:
    """Create canonical Mongo memory/revision/outbox indexes idempotently."""

    await canonical_memory_repository.ensure_indexes()


def build_reviewed_memory_writeback(*, conversation, epoch, binding):
    """Bind guarded delegation to these existing governed writer singletons."""
    from core.source_writer_custody import ReviewedMemoryWriteback
    if canonical_memory_writer is None:
        raise CanonicalMemoryUnavailable("guarded memory requires authenticated engine governance")
    return ReviewedMemoryWriteback(conversation=conversation,
        repository=canonical_memory_repository, writer=canonical_memory_writer,
        epoch=epoch, binding=binding)


async def commit_canonical_memory(
    proposal: MemoryWriteProposal,
    *,
    review_approved: bool = False,
    now: datetime | None = None,
) -> MemoryRecord:
    """Stage and commit one policy-governed canonical memory write.

    Production writes fail closed when the engine boundary is unconfigured;
    there is intentionally no direct Mongo fallback.
    """

    if not isinstance(proposal, MemoryWriteProposal):
        raise TypeError("proposal must be MemoryWriteProposal")
    writer = canonical_memory_writer
    if writer is None:
        raise CanonicalMemoryUnavailable(
            "canonical memory engine boundary is unavailable"
        )
    writer.stage(proposal)
    return await writer.commit(
        proposal.proposal_id,
        review_approved=review_approved,
        now=now,
    )


__all__ = [
    "CanonicalMemoryUnavailable",
    "CanonicalMemoryWithdrawalError",
    "CanonicalMemoryWithdrawalOwner",
    "bind_canonical_memory_withdrawal_owner",
    "canonical_memory_withdrawal_inventory",
    "build_canonical_memory_authority",
    "build_reviewed_memory_writeback",
    "canonical_memory_repository",
    "canonical_memory_writer",
    "commit_canonical_memory",
    "ensure_canonical_memory_indexes",
    "withdraw_canonical_memory",
]
