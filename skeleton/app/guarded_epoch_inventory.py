"""Read-only, count-only diagnostics for existing guarded source namespaces.

A scan observes a sequence of primary reads. Concurrent writes can change the
population between collections. Even a complete scan only describes actors
in those sources. It cannot admit a migration, establish writer quiescence,
or authorize inference. The operator separately checks physical set custody.
"""
from __future__ import annotations

from time import monotonic
from typing import Any

from skeleton.app.guarded_migration import GuardedMigrationError, _collection
from skeleton.app.guarded_role_probe import _auth, _primary
from skeleton.persistence.mongo_source_epoch import (
    MongoCanonicalSourceEpoch, MongoSourceEpochError, _exact_bson_epoch,
)
from skeleton.persistence.source_writer_custody import COLLECTIONS, SourceDeploymentBinding


_MAX_ROWS = 10_000
_SECONDS = 30
_EPOCH_FIELDS = {
    "_id": 1, "tenant_id": 1, "actor_id": 1, "phase": 1, "writer_token": 1,
    "epoch": 1, "source_binding_sha256": 1, "source_writer_protocol": 1,
}
_MEMORY_FIELDS = {
    "_id": 0, "tenant_id": 1, "subject_id": 1,
    "record.tenant_id": 1, "record.subject_id": 1,
    "result.tenant_id": 1, "result.subject_id": 1,
}
_MEMORY_SCOPE_FIELD = {
    "canonical_memory_records": "subject_id",
    "canonical_memory_idempotency": "result",
    "canonical_memory_revisions": "record",
    "canonical_memory_projection_outbox": "record",
}
_CONVERSATION_FIELDS = {"_id": 0, "tenant_id": 1, "owner_id": 1, "thread_id": 1}


def _actor(name: str, row: dict, threads: dict) -> tuple[str, str]:
    if type(row) is not dict:
        raise ValueError
    tenant = row.get("tenant_id")
    if name in COLLECTIONS["memory"]:
        # Historical revisions, projection events and committed reservations
        # keep their original subject inside the saved record or result.
        if _MEMORY_SCOPE_FIELD[name] not in row:
            raise ValueError
        if name == "canonical_memory_idempotency" and row.get("status", "committed") != "committed":
            raise ValueError
        actors = [row["subject_id"]] if "subject_id" in row else []
        for key in ("record", "result"):
            if key not in row:
                continue
            sub = row[key]
            if (type(sub) is not dict or type(sub.get("tenant_id")) is not str
                    or sub["tenant_id"] != tenant or "subject_id" not in sub):
                raise ValueError
            actors.append(sub["subject_id"])
        # A pending reservation without an owner cannot be treated as absence.
        if not actors or any(type(v) is not str or v != actors[0] for v in actors):
            raise ValueError
        actor = actors[0]
    elif name == "conversation_messages":
        # Messages carry thread_id. Only the owning thread establishes scope.
        thread = row.get("thread_id")
        if type(thread) is not str or thread not in threads:
            raise ValueError
        tenant, actor = threads[thread]
        if row.get("tenant_id", tenant) != tenant or row.get("owner_id", actor) != actor:
            raise ValueError
    else:
        actor = row.get("owner_id")
    MongoCanonicalSourceEpoch._key(tenant, actor)
    if name == "conversation_threads":
        thread = row.get("_id")
        MongoCanonicalSourceEpoch._key(tenant, thread)
        if thread in threads or row.get("thread_id", thread) != thread:
            raise ValueError
        threads[thread] = (tenant, actor)
    elif name in ("conversation_memento_frames", "chat_attachments") and "thread_id" in row:
        thread = row["thread_id"]
        MongoCanonicalSourceEpoch._key(tenant, thread)
        if thread in threads and (tenant, actor) != threads[thread]:
            raise ValueError
    return tenant, actor


def _epoch_state(row: Any, expected: dict) -> str:
    if row is None:
        return "missing"
    if type(row) is not dict or any(
        type(row.get(k)) is not str or row[k] != value for k, value in expected.items()
    ):
        return "invalid_epochs"
    counter, token, phase = row.get("epoch"), row.get("writer_token"), row.get("phase")
    if type(phase) is not str or not _exact_bson_epoch(counter) or not 2 <= counter < (1 << 63):
        return "invalid_epochs"
    if phase == "stable" and token is None and counter % 2 == 0:
        return "stable"
    if counter % 2 and ((phase == "writing" and type(token) is str and token)
                        or (phase == "revoked" and token is None)):
        return "unstable"
    return "invalid_epochs"


def _scan(client: Any, binding: SourceDeploymentBinding, limit: int) -> dict:
    from pymongo.read_concern import ReadConcern
    from pymongo.read_preferences import ReadPreference

    deadline = monotonic() + _SECONDS

    def budget() -> None:
        if monotonic() >= deadline:
            raise TimeoutError

    start_primary, start_auth = _primary(client, binding), _auth(client)
    scopes: set[tuple[str, str]] = set()
    threads: dict[str, tuple[str, str]] = {}
    counts: dict[str, int] = {}
    scanned = invalid = 0
    truncated = False
    # Threads precede messages so ownership can be resolved without extra
    # per-message database calls. Fetch one sentinel beyond the global limit.
    for group, database_name in (("conversation", binding.conversation_database),
                                 ("memory", binding.memory_database)):
        for name in COLLECTIONS[group]:
            budget()
            counts[name] = 0
            projection = _MEMORY_FIELDS if group == "memory" else _CONVERSATION_FIELDS
            if name == "conversation_threads":
                projection = dict(projection, _id=1)
            elif name == "canonical_memory_idempotency":
                projection = dict(projection, status=1)
            collection = _collection(client[database_name], name)
            with collection.find({}, projection=projection, limit=limit - scanned + 1,
                                 batch_size=64, max_time_ms=5000) as cursor:
                for row in cursor:
                    budget()
                    if scanned == limit:
                        truncated = True
                        break
                    scanned += 1
                    counts[name] += 1
                    try:
                        scopes.add(_actor(name, row, threads))
                    except (ValueError, MongoSourceEpochError):
                        invalid += 1
            if truncated:
                break
        if truncated:
            break

    usable = not truncated and not invalid
    results = dict.fromkeys(("stable", "missing", "unstable", "invalid_epochs"), 0 if usable else None)
    if usable:
        reader = client[binding.epoch_database].get_collection(
            "canonical_source_epochs", read_preference=ReadPreference.PRIMARY,
            read_concern=ReadConcern("linearizable"),
        )
        digest = binding.digest
        for tenant, actor in sorted(scopes):
            budget()
            key = MongoCanonicalSourceEpoch._key(tenant, actor)
            # Query by the unique key alone to distinguish a corrupt or
            # foreign deployment record from a genuinely absent record.
            row = reader.find_one({"_id": key}, projection=_EPOCH_FIELDS, max_time_ms=2000)
            state = _epoch_state(row, {
                "_id": key, "tenant_id": tenant, "actor_id": actor,
                "source_binding_sha256": digest, "source_writer_protocol": binding.protocol_version,
            })
            results[state] += 1
    if _auth(client) != start_auth or _primary(client, binding) != start_primary:
        raise ValueError
    budget()
    return {
        "schema": "skeleton.guarded-actor-epoch-inventory.v1",
        "scope": "source actors observed sequentially, no cross-collection snapshot",
        "limit": limit, "scanned": scanned, "source_rows": counts,
        "actors": len(scopes) if usable else None,
        "invalid_source_rows": invalid, "truncated": truncated,
        "complete": usable and results["invalid_epochs"] == 0,
        **results,
        "writes_performed": False, "writer_quiescence_verified": False,
        "migration_authorized": False, "guarded_local_ai_ready": False,
    }


def inspect_actor_epochs(
    operator_client: Any, binding: SourceDeploymentBinding, *, limit: int = _MAX_ROWS,
) -> dict:
    """Inspect up to limit source rows across all declared collections.

    Count missing, active or revoked, and invalid fences separately. Withhold
    all epoch counts when the population itself is truncated or ambiguous.
    No credentials, source content, actor IDs or driver messages are returned.
    """
    if (type(binding) is not SourceDeploymentBinding
            or binding.epoch_database in (binding.conversation_database, binding.memory_database)
            or type(limit) is not int or not 1 <= limit <= _MAX_ROWS):
        raise GuardedMigrationError("invalid actor inventory binding or limit")
    try:
        from pymongo import timeout

        options = operator_client.options
        if options.retry_reads is not False or options.retry_writes is not False:
            raise ValueError
        with timeout(_SECONDS):
            return _scan(operator_client, binding, limit)
    except Exception:
        # Raise outside the exception handler to discard driver exception
        # context, which may contain hostnames, principals or command bytes.
        pass
    raise GuardedMigrationError("guarded actor inventory unavailable")
