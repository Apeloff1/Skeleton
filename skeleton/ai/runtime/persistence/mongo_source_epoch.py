"""Majority-durable canonical-source writer epoch (fail-closed seqlock).

This fence protects read *windows* only when installed on ALL canonical writer
paths for the actor. A writer must persist WRITING before mutating any source
and persist STABLE only after every source write is durably acknowledged.
There is deliberately no automatic lease takeover: crash leaves the actor
unavailable until an operator performs separately audited reconciliation.

Readers use a primary-bound linearizable read, not a majority snapshot: a
majority-committed snapshot may lag a writer that has already entered WRITING.
Linearizable reads require a MongoDB replica-set primary. A standalone server
cannot qualify this fence and must not silently fall back to weaker reads.

It is NOT a two-phase commit, distributed transaction or proof that
unregistered external writers cannot modify Mongo. Production activation
must ensure all mutations are routed through the participating owners.
"""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from hashlib import sha256
from uuid import uuid4
from typing import Any

_EPOCH_READ_MAX_TIME_MS = 2000
_EPOCH_READ_DEADLINE_SECONDS = 3.0
# A Mongo write timeout is AMBIGUOUS: never retry or clear a WRITING epoch.
_EPOCH_MUTATION_DEADLINE_SECONDS = 6.0

def _exact_bson_epoch(value: object) -> bool:
    if type(value) is int:
        return True
    # BSON uses an exact Int64 wrapper for large durable counters. Do not
    # equate arbitrary int subclasses with driver-owned scalar evidence.
    try:
        from bson.int64 import Int64
    except ImportError:
        return False
    return type(value) is Int64


class MongoSourceEpochError(RuntimeError):
    """Canonical source epoch is unavailable or violates write fencing."""



@dataclass(slots=True)
class _BoundWriter:
    tenant_id: str
    actor_id: str
    task: asyncio.Task[Any]
    token: str
    poisoned: bool = False


_MAX_DELIVERY_AUTHORIZATIONS = 4096
_DELIVERY_SCHEMA = "skeleton.source-delivery-authorization.v2"


def _digest_field(value: object) -> bool:
    return type(value) is str and len(value) == 64 and all(ch in "0123456789abcdef" for ch in value)


def _delivery_hash(fields: dict) -> str:
    return sha256(("skeleton.source-delivery-authorization.v2\0" + json.dumps(
        fields, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)).encode("ascii")).hexdigest()


@dataclass(frozen=True, slots=True)
class DeliveryAuthorizationReceipt:
    """Immutable logical authorization, never a retractable network-delivery claim."""
    tenant_id: str
    actor_id: str
    source_epoch: int
    binding_sha256: str
    request_sha256: str
    output_sha256: str
    reviewer_generation_sha256: str
    delivery_sequence: int
    authorization_sha256: str

    def to_wire(self) -> dict:
        return {"schema": _DELIVERY_SCHEMA, **{name: getattr(self, name) for name in (
            "tenant_id", "actor_id", "source_epoch", "binding_sha256", "request_sha256", "output_sha256",
            "reviewer_generation_sha256", "delivery_sequence", "authorization_sha256")}}

    @classmethod
    def from_wire(cls, value: object):
        fields = {"schema", "tenant_id", "actor_id", "source_epoch", "binding_sha256", "request_sha256", "output_sha256",
                  "reviewer_generation_sha256", "delivery_sequence", "authorization_sha256"}
        if type(value) is not dict or set(value) != fields or value.get("schema") != _DELIVERY_SCHEMA:
            raise MongoSourceEpochError("delivery receipt schema invalid")
        MongoCanonicalSourceEpoch._key(value["tenant_id"], value["actor_id"])
        if (not _exact_bson_epoch(value["source_epoch"]) or not 2 <= value["source_epoch"] < (1 << 63)
                or value["source_epoch"] % 2 or not _exact_bson_epoch(value["delivery_sequence"])
                or not 1 <= value["delivery_sequence"] < (1 << 63)
                or any(not _digest_field(value[key]) for key in (
                    "binding_sha256", "request_sha256", "output_sha256", "reviewer_generation_sha256", "authorization_sha256"))
                or value["authorization_sha256"] != _delivery_hash({key: item for key, item in value.items() if key != "authorization_sha256"})):
            raise MongoSourceEpochError("delivery receipt binding invalid")
        result = {key: value[key] for key in fields - {"schema"}}
        result["source_epoch"] = int(result["source_epoch"])
        result["delivery_sequence"] = int(result["delivery_sequence"])
        return cls(**result)


class MongoCanonicalSourceEpoch:
    """Tenant/actor scoped durable writer fence shared by source owners."""

    def __init__(
        self, database: Any, *, revocation_authorizer: Any | None = None,
        migration_authorizer: Any | None = None,
        onboarding_authorizer: Any | None = None, source_binding: Any | None = None,
    ) -> None:
        # A memory-only dummy/independently created collection is NOT accepted
        # as the production epoch witness.
        if not callable(getattr(database, "get_collection", None)):
            raise MongoSourceEpochError("canonical Mongo database required")
        try:
            from pymongo.read_concern import ReadConcern
            from pymongo.read_preferences import ReadPreference
            from pymongo.write_concern import WriteConcern
            collection = database.get_collection(
                "canonical_source_epochs",
                read_concern=ReadConcern("majority"),
                write_concern=WriteConcern(w="majority", j=True, wtimeout=10000),
                read_preference=ReadPreference.PRIMARY,
            )
            reader = database.get_collection(
                "canonical_source_epochs",
                read_concern=ReadConcern("linearizable"),
                read_preference=ReadPreference.PRIMARY,
            )
        except Exception as exc:
            raise MongoSourceEpochError("majority-durable source epoch unavailable") from exc
        for method in ("find_one", "find_one_and_update", "insert_one"):
            if not callable(getattr(collection, method, None)):
                raise MongoSourceEpochError("durable source epoch collection unavailable")
        if not callable(getattr(reader, "find_one", None)):
            raise MongoSourceEpochError("linearizable source epoch reader unavailable")
        # Retain the exact database object for fail-closed composition identity.
        # Same-named collections on distinct clients are not the same witness.
        self._database = database
        if source_binding is not None:
            from .source_writer_custody import SourceDeploymentBinding, require_nonretrying_source_driver
            if (type(source_binding) is not SourceDeploymentBinding
                    or database.name != source_binding.epoch_database):
                raise MongoSourceEpochError("declared source epoch database required")
            require_nonretrying_source_driver(database)
        self._source_binding = source_binding
        self._onboarding_authorizer = onboarding_authorizer
        # Only the trusted application root may inject operator authorization.
        # No environment flag or request field can enable revocation.
        self._revocation_authorizer = revocation_authorizer
        # An unconfigured application cannot silently initialize a stable
        # actor epoch. Quiescence and backup evidence remain operator duties.
        self._migration_authorizer = migration_authorizer
        self._collection = collection
        self._reader = reader
        self._active: ContextVar[_BoundWriter | None] = ContextVar(
            "skeleton.canonical_source_writer", default=None,
        )

    @property
    def source_binding(self):
        return self._source_binding

    def _binding_filter(self) -> dict:
        binding = self.source_binding
        return {} if binding is None else {
            "source_binding_sha256": binding.digest,
            "source_writer_protocol": binding.protocol_version,
        }

    def _matches_binding(self, document: dict) -> bool:
        return all(type(document.get(key)) is str and document[key] == value
                   for key, value in self._binding_filter().items())

    @staticmethod
    async def _bounded_mutation(operation: Any) -> Any:
        """Bound a majority-CAS operation without asserting rollback on timeout.

        The driver may commit a write just before cancellation; callers must
        treat timeout as uncertain, preserve the durable phase, and require
        operator reconciliation rather than replaying the mutation.
        """
        async with asyncio.timeout(_EPOCH_MUTATION_DEADLINE_SECONDS):
            return await operation

    @staticmethod
    def _key(tenant_id: str, actor_id: str) -> str:
        try:
            invalid = any(
                type(v) is not str or not v or v != v.strip()
                or len(v.encode("utf-8", "strict")) > 512
                or any(ord(ch) < 32 or ord(ch) == 127 for ch in v)
                for v in (tenant_id, actor_id)
            )
        except UnicodeError as exc:
            raise MongoSourceEpochError("canonical source writer identity invalid") from exc
        if invalid:
            raise MongoSourceEpochError("canonical source writer identity invalid")
        return sha256(
            ("skeleton.canonical-source-epoch.v1\0" + tenant_id + "\0" + actor_id)
            .encode("utf-8")
        ).hexdigest()

    async def read_epoch(self, *, tenant_id: str, actor_id: str, context_id: str) -> int:
        # Scope includes context for callers, but the epoch deliberately fences
        # ALL contexts for one actor: memory mutations affect every conversation.
        self._key(tenant_id, context_id)
        try:
            # Keep cancellation/task identity intact and bound both Mongo's
            # server-side operation and the caller's overall read window.
            async with asyncio.timeout(_EPOCH_READ_DEADLINE_SECONDS):
                doc = await self._reader.find_one({
                    "_id": self._key(tenant_id, actor_id),
                    "tenant_id": tenant_id, "actor_id": actor_id, **self._binding_filter(),
                }, max_time_ms=_EPOCH_READ_MAX_TIME_MS)
        except MongoSourceEpochError:
            raise
        except Exception as exc:
            raise MongoSourceEpochError("linearizable source epoch read unavailable") from exc
        if (type(doc) is not dict or not self._matches_binding(doc) or type(doc.get("_id")) is not str
                or doc["_id"] != self._key(tenant_id, actor_id)
                or type(doc.get("tenant_id")) is not str
                or doc["tenant_id"] != tenant_id
                or type(doc.get("actor_id")) is not str
                or doc["actor_id"] != actor_id
                or type(doc.get("phase")) is not str
                or doc["phase"] != "stable"
                or doc.get("writer_token") is not None
                or not _exact_bson_epoch(doc.get("epoch")) or doc["epoch"] < 2
                or doc["epoch"] >= (1 << 63) or doc["epoch"] % 2):
            raise MongoSourceEpochError("canonical source epoch missing, writing or quarantined")
        return int(doc["epoch"])

    async def provision_migration_epoch(self, *, tenant_id: str, actor_id: str) -> None:
        """ONLY for an operator-controlled migration; never on source reads."""
        await self._provision_epoch(tenant_id=tenant_id, actor_id=actor_id,
            authorizer=self._migration_authorizer,
            purpose="quiescent-initial-epoch-v2" if self.source_binding else "quiescent-initial-epoch-v1")

    async def provision_authenticated_actor(self, *, tenant_id: str, actor_id: str) -> None:
        """Trusted authenticated onboarding owner only; no automatic read repair."""
        if self.source_binding is None:
            raise MongoSourceEpochError("bound authenticated onboarding required")
        await self._provision_epoch(tenant_id=tenant_id, actor_id=actor_id,
            authorizer=self._onboarding_authorizer, purpose="authenticated-new-actor-v2")

    async def _provision_epoch(self, *, tenant_id: str, actor_id: str, authorizer, purpose: str) -> None:
        key = self._key(tenant_id, actor_id)
        # Never create an apparently stable source epoch on standalone Mongo.
        # This is a read-only capability probe, NOT replica-set migration.
        database = getattr(self, "_database", None)
        if not callable(getattr(database, "command", None)):
            raise MongoSourceEpochError("replica-set primary required for epoch migration")
        try:
            async with asyncio.timeout(3.0):
                hello = await database.command("hello")
        except Exception:
            raise MongoSourceEpochError("replica-set primary probe unavailable") from None
        if (type(hello) is not dict
                or type(hello.get("setName")) is not str
                or not hello["setName"]
                or len(hello["setName"]) > 128
                or any(ord(ch) < 33 or ord(ch) > 126 for ch in hello["setName"])
                or hello.get("isWritablePrimary") is not True):
            raise MongoSourceEpochError("replica-set primary required for epoch migration")
        if self.source_binding is not None:
            from .source_writer_custody import verify_authenticated_source_database
            await verify_authenticated_source_database(database, self.source_binding)
        database_name = getattr(getattr(self, "_database", None), "name", None)
        if (not callable(authorizer) or type(database_name) is not str
                or not database_name):
            raise MongoSourceEpochError("operator migration authority required")
        try:
            async with asyncio.timeout(3.0):
                approved = await authorizer(
                    tenant_id=tenant_id, actor_id=actor_id,
                    database_name=database_name,
                    purpose=purpose,
                )
        except Exception:
            raise MongoSourceEpochError("operator migration authorization unavailable") from None
        if approved is not True:
            raise MongoSourceEpochError("operator migration authorization denied")
        try:
            await self._bounded_mutation(self._collection.insert_one({
                "_id": key, "tenant_id": tenant_id, "actor_id": actor_id,
                "phase": "stable", "epoch": 2, "writer_token": None, **self._binding_filter(),
                **({"delivery_sequence": 0, "delivery_window_epoch": 2,
                    "delivery_authorizations": {}} if self.source_binding is not None else {}),
            }))
        except Exception as exc:
            raise MongoSourceEpochError(
                "source epoch already initialized or migration unavailable"
            ) from exc

    async def revoke_actor(
        self, *, tenant_id: str, actor_id: str,
        expected_epoch: int, reason_code: str,
    ) -> int:
        """Operator-authorized, majority-CAS terminal actor quarantine.

        Only a STABLE epoch can be revoked. A currently WRITING actor cannot
        be preempted safely by this protocol: its mutation may already have
        reached Mongo. Such attempts fail closed for operator reconciliation.
        Revocation is never an automatic recovery or migration primitive.
        """
        key = self._key(tenant_id, actor_id)
        if (type(expected_epoch) is not int or expected_epoch < 2
                or expected_epoch % 2 != 0 or expected_epoch >= (1 << 63) - 1):
            raise MongoSourceEpochError("revocation requires a stable expected epoch")
        # Reject hostile scalar subclasses before equality or Mongo encoding.
        # A string subclass can override __eq__ and falsely claim admission.
        if type(reason_code) is not str or reason_code not in (
            "operator-revoke", "credential-rotation", "source-integrity",
            "tenant-deletion",
        ):
            raise MongoSourceEpochError("revocation reason is not admitted")
        authorizer = getattr(self, "_revocation_authorizer", None)
        if not callable(authorizer):
            raise MongoSourceEpochError("independent operator revocation authority missing")
        try:
            async with asyncio.timeout(3.0):
                approved = await authorizer(
                    tenant_id=tenant_id, actor_id=actor_id,
                    expected_epoch=expected_epoch, reason_code=reason_code,
                )
        except Exception:
            raise MongoSourceEpochError("operator revocation authorization unavailable") from None
        if approved is not True:
            raise MongoSourceEpochError("operator revocation not authorized")
        try:
            from pymongo import ReturnDocument
            result = await self._bounded_mutation(self._collection.find_one_and_update(
                {
                    "_id": key, "tenant_id": tenant_id, "actor_id": actor_id,
                    "phase": "stable", "writer_token": None,
                    "epoch": expected_epoch, **self._binding_filter(),
                },
                {
                    "$inc": {"epoch": 1},
                    "$set": {"phase": "revoked", "revoked_reason": reason_code},
                },
                return_document=ReturnDocument.AFTER,
            ))
        except Exception:
            # A timed-out majority write may have committed. Never retry
            # blindly or reset the epoch; operator must read/reconcile.
            raise MongoSourceEpochError("actor revocation outcome uncertain") from None
        if (type(result) is not dict or not self._matches_binding(result)
                or type(result.get("_id")) is not str or result["_id"] != key
                or type(result.get("tenant_id")) is not str
                or result["tenant_id"] != tenant_id
                or type(result.get("actor_id")) is not str
                or result["actor_id"] != actor_id
                or type(result.get("phase")) is not str
                or result["phase"] != "revoked"
                or not _exact_bson_epoch(result.get("epoch"))
                or result["epoch"] != expected_epoch + 1
                or type(result.get("revoked_reason")) is not str
                or result["revoked_reason"] != reason_code
                or result.get("writer_token") is not None):
            raise MongoSourceEpochError("actor revocation CAS rejected or unverified")
        return int(result["epoch"])

    async def authorize_delivery(
        self, *, tenant_id: str, actor_id: str, expected_epoch: int,
        expected_binding_sha256: str, request_sha256: str, output_sha256: str,
        reviewer_generation_sha256: str,
    ) -> DeliveryAuthorizationReceipt:
        """Linearize exact-output authorization against actor writes/revocation.

        Successful majority CAS is the authorization point. Revocation on this
        same row is ordered before or after it. Sent bytes cannot be retracted.
        Any ambiguous mutation denies release and is never automatically retried.
        Only a new explicit exact invocation may recover an observed receipt.
        """
        key = self._key(tenant_id, actor_id)
        binding = self.source_binding
        if (binding is None or type(expected_epoch) is not int or expected_epoch < 2
                or expected_epoch >= (1 << 63) or expected_epoch % 2
                or any(not _digest_field(value) for value in (expected_binding_sha256,
                    request_sha256, output_sha256, reviewer_generation_sha256))
                or expected_binding_sha256 != binding.digest):
            raise MongoSourceEpochError("delivery authorization binding invalid")
        query = {"_id": key, "tenant_id": tenant_id, "actor_id": actor_id,
                 "phase": "stable", "writer_token": None, "epoch": expected_epoch, **self._binding_filter()}
        try:
            async with asyncio.timeout(_EPOCH_READ_DEADLINE_SECONDS):
                row = await self._reader.find_one(query, max_time_ms=_EPOCH_READ_MAX_TIME_MS)
        except Exception:
            raise MongoSourceEpochError("delivery authorization source unavailable") from None
        if type(row) is not dict or not self._matches_binding(row) or row.get("phase") != "stable" or row.get("epoch") != expected_epoch:
            raise MongoSourceEpochError("delivery source writing, changed or revoked")
        records, counter = self._delivery_window(row, expected_epoch)
        expected = {"tenant_id": tenant_id, "actor_id": actor_id, "source_epoch": expected_epoch,
                    "binding_sha256": expected_binding_sha256, "request_sha256": request_sha256,
                    "output_sha256": output_sha256, "reviewer_generation_sha256": reviewer_generation_sha256}
        if request_sha256 in records:
            receipt = DeliveryAuthorizationReceipt.from_wire(records[request_sha256])
            if any(getattr(receipt, name) != value for name, value in expected.items()):
                raise MongoSourceEpochError("delivery request identity conflicts with immutable receipt")
            return receipt
        if len(records) >= _MAX_DELIVERY_AUTHORIZATIONS:
            raise MongoSourceEpochError("delivery authorization inventory capacity reached")
        material = {"schema": _DELIVERY_SCHEMA, **expected, "delivery_sequence": int(counter) + 1}
        receipt = DeliveryAuthorizationReceipt.from_wire({**material, "authorization_sha256": _delivery_hash(material)})
        query["delivery_sequence"] = counter
        query["delivery_window_epoch"] = expected_epoch
        query["delivery_authorizations." + request_sha256] = {"$exists": False}
        try:
            from pymongo import ReturnDocument
            changed = await self._bounded_mutation(self._collection.find_one_and_update(query,
                {"$inc": {"delivery_sequence": 1}, "$set": {"delivery_authorizations." + request_sha256: receipt.to_wire()}},
                return_document=ReturnDocument.AFTER))
        except Exception:
            raise MongoSourceEpochError("delivery authorization outcome uncertain; release denied") from None
        if (type(changed) is not dict or not self._matches_binding(changed)
                or changed.get("phase") != "stable" or changed.get("epoch") != expected_epoch
                or changed.get("delivery_sequence") != receipt.delivery_sequence
                or type(changed.get("delivery_authorizations")) is not dict
                or changed["delivery_authorizations"].get(request_sha256) != receipt.to_wire()):
            raise MongoSourceEpochError("delivery authorization CAS rejected; release denied")
        return receipt

    def _delivery_window(self, row: dict, expected_epoch: int) -> tuple[dict, int]:
        records = row.get("delivery_authorizations")
        counter = row.get("delivery_sequence")
        if (type(records) is not dict or not _exact_bson_epoch(counter) or not 0 <= counter < (1 << 63) - 1
                or len(records) > _MAX_DELIVERY_AUTHORIZATIONS or len(records) > counter
                or not _exact_bson_epoch(row.get("delivery_window_epoch"))
                or row["delivery_window_epoch"] != expected_epoch):
            raise MongoSourceEpochError("delivery authorization inventory malformed or full")
        sequences = []
        for digest, wire in records.items():
            recorded = DeliveryAuthorizationReceipt.from_wire(wire)
            if (not _digest_field(digest) or digest != recorded.request_sha256
                    or recorded.tenant_id != row["tenant_id"] or recorded.actor_id != row["actor_id"]
                    or recorded.binding_sha256 != self.source_binding.digest or recorded.source_epoch != expected_epoch):
                raise MongoSourceEpochError("delivery receipt inventory binding invalid")
            sequences.append(recorded.delivery_sequence)
        if sorted(sequences) != list(range(counter - len(records) + 1, counter + 1)):
            raise MongoSourceEpochError("delivery authorization sequence inventory invalid")
        return records, int(counter)

    def require_actor_writer(self, *, tenant_id: str, actor_id: str) -> None:
        """Guard lower-level mutation paths that cannot acquire own epoch."""
        # Lower-level callers may bypass writer() argument validation. Never
        # compare attacker-controlled string subclasses against the bound
        # scope: their __eq__ can forge a matching actor or tenant.
        self._key(tenant_id, actor_id)
        active = self._active.get()
        if (active is None or active.task is not asyncio.current_task()
                or active.tenant_id != tenant_id or active.actor_id != actor_id):
            raise MongoSourceEpochError("canonical write requires owner-scoped epoch")
        if active.poisoned:
            raise MongoSourceEpochError("canonical writer is poisoned")

    def require_tenant_writer(self, *, tenant_id: str) -> None:
        """Deletion-only boundary; tenant sweeps cannot invent actor custody."""
        # The deletion path has only a tenant argument; validate its exact
        # scalar type before comparison with an authenticated writer binding.
        self._key(tenant_id, tenant_id)
        active = self._active.get()
        if (active is None or active.task is not asyncio.current_task()
                or active.tenant_id != tenant_id):
            raise MongoSourceEpochError("tenant deletion requires canonical actor writer")
        if active.poisoned:
            raise MongoSourceEpochError("canonical writer is poisoned")

    @asynccontextmanager
    async def writer(self, *, tenant_id: str, actor_id: str,
                     expected_epoch: int | None = None,
                     delivery_authorization: DeliveryAuthorizationReceipt | None = None):
        key = self._key(tenant_id, actor_id)
        if expected_epoch is not None and (type(expected_epoch) is not int
                or not 2 <= expected_epoch < (1 << 63) - 2 or expected_epoch % 2):
            raise MongoSourceEpochError("exact stable writer epoch required")
        admission = {}
        if delivery_authorization is not None:
            if (type(delivery_authorization) is not DeliveryAuthorizationReceipt
                    or expected_epoch is None or self.source_binding is None):
                raise MongoSourceEpochError("reviewed writer authorization invalid")
            receipt = DeliveryAuthorizationReceipt.from_wire(delivery_authorization.to_wire())
            if ((receipt.tenant_id, receipt.actor_id, receipt.source_epoch, receipt.binding_sha256)
                    != (tenant_id, actor_id, expected_epoch, self.source_binding.digest)):
                raise MongoSourceEpochError("reviewed writer authorization scope invalid")
            # A public receipt digest is not authority. Match the acknowledged
            # authorization in the same actor-row CAS that acquires the lease.
            admission["delivery_authorizations." + receipt.request_sha256] = receipt.to_wire()
        task = asyncio.current_task()
        if task is None:
            raise MongoSourceEpochError("canonical source writer task required")
        active = self._active.get()
        if active is not None:
            if expected_epoch is not None or delivery_authorization is not None:
                raise MongoSourceEpochError("guarded writer admission cannot be nested")
            if (active.task is not task or active.tenant_id != tenant_id
                    or active.actor_id != actor_id):
                raise MongoSourceEpochError("canonical writer scope cannot be inherited")
            if active.poisoned:
                raise MongoSourceEpochError("canonical writer is poisoned")
            # Reentrant writes share the same physical majority epoch.
            # A nested mutation that raises may have partially committed.
            # Even if its caller catches that exception, the outer writer
            # MUST NOT publish a stable epoch after an uncertain mutation.
            try:
                yield
            except BaseException:
                active.poisoned = True
                raise
            return
        token = str(uuid4())
        try:
            from pymongo import ReturnDocument
            acquired = await self._bounded_mutation(self._collection.find_one_and_update(
                {"_id": key, "tenant_id": tenant_id, "actor_id": actor_id,
                 "phase": "stable", "writer_token": None,
                 "epoch": expected_epoch if expected_epoch is not None else {"$gte": 2, "$lt": (1 << 63) - 2},
                 **self._binding_filter(), **admission},
                {"$inc": {"epoch": 1},
                 "$set": {"phase": "writing", "writer_token": token}},
                return_document=ReturnDocument.AFTER,
            ))
        except Exception as exc:
            raise MongoSourceEpochError("canonical writer admission unavailable") from exc
        if (type(acquired) is not dict or not self._matches_binding(acquired) or type(acquired.get("_id")) is not str
                or acquired["_id"] != key
                or type(acquired.get("tenant_id")) is not str
                or acquired["tenant_id"] != tenant_id
                or type(acquired.get("actor_id")) is not str
                or acquired["actor_id"] != actor_id
                or type(acquired.get("phase")) is not str
                or type(acquired.get("writer_token")) is not str
                or acquired.get("writer_token") != token
                or acquired.get("phase") != "writing"
                or not _exact_bson_epoch(acquired.get("epoch"))
                or acquired["epoch"] < 3 or acquired["epoch"] >= (1 << 63) - 1
                or acquired["epoch"] % 2 != 1):
            raise MongoSourceEpochError("canonical writer epoch not owned")
        if self.source_binding is not None:
            # Never use an ordinary source mutation as unaudited repair of a
            # corrupt receipt inventory. The acquired WRITING state holds it.
            self._delivery_window(acquired, int(acquired["epoch"]) - 1)
        binding = _BoundWriter(tenant_id, actor_id, task, token)
        scope = self._active.set(binding)
        try:
            yield
            if binding.poisoned:
                raise MongoSourceEpochError(
                    "nested canonical mutation failed; actor epoch quarantined"
                )
            try:
                closed = await self._bounded_mutation(self._collection.find_one_and_update(
                    {"_id": key, "tenant_id": tenant_id, "actor_id": actor_id,
                     "phase": "writing", "writer_token": token,
                     "epoch": acquired["epoch"], **self._binding_filter()},
                    {"$inc": {"epoch": 1},
                     "$set": {"phase": "stable", "writer_token": None,
                        **({"delivery_window_epoch": int(acquired["epoch"]) + 1,
                            "delivery_authorizations": {}} if self.source_binding is not None else {})}},
                    return_document=ReturnDocument.AFTER,
                ))
            except Exception as exc:
                raise MongoSourceEpochError(
                    "canonical writer completion unavailable; epoch remains quarantined"
                ) from exc
            if (type(closed) is not dict or not self._matches_binding(closed) or type(closed.get("_id")) is not str
                    or closed["_id"] != key
                    or type(closed.get("tenant_id")) is not str
                    or closed["tenant_id"] != tenant_id
                    or type(closed.get("actor_id")) is not str
                    or closed["actor_id"] != actor_id
                    or type(closed.get("phase")) is not str
                    or closed.get("phase") != "stable"
                    or closed.get("writer_token") is not None
                    or not _exact_bson_epoch(closed.get("epoch"))
                    or closed.get("epoch") != acquired["epoch"] + 1):
                raise MongoSourceEpochError("canonical writer CAS lost; epoch quarantined")
        finally:
            # An exception in the protected mutation intentionally leaves the
            # epoch WRITING: data might be partially committed and cannot be
            # released on the basis of an in-process exception handler.
            self._active.reset(scope)



def durable_source_database(database, epoch, *, source: str):
    """Explicitly bound source handles retain their DB; only concerns change."""
    if epoch is None or getattr(epoch, "source_binding", None) is None:
        return database
    if type(epoch) is not MongoCanonicalSourceEpoch or source not in ("conversation", "memory"):
        raise MongoSourceEpochError("bound canonical source epoch required")
    expected = getattr(epoch.source_binding, source + "_database")
    if database.name != expected or database.client is not epoch._database.client:
        raise MongoSourceEpochError("source deployment database mismatch")
    from pymongo.read_concern import ReadConcern
    from pymongo.read_preferences import ReadPreference
    from pymongo.write_concern import WriteConcern
    return database.with_options(read_concern=ReadConcern("majority"), read_preference=ReadPreference.PRIMARY,
        write_concern=WriteConcern(w="majority", j=True, wtimeout=10000))


class RequiredSourceEpochOwner:
    """Once protected, an owner cannot clear or replace its required epoch."""

    @property
    def canonical_source_epoch(self):
        return getattr(self, "_canonical_source_epoch", None)

    @canonical_source_epoch.setter
    def canonical_source_epoch(self, value):
        current = getattr(self, "_canonical_source_epoch", None)
        if getattr(self, "_source_epoch_required", False) and value is not current:
            raise MongoSourceEpochError("required canonical source epoch is immutable")
        self._canonical_source_epoch = value

    def require_source_epoch(self, epoch: MongoCanonicalSourceEpoch) -> None:
        if type(epoch) is not MongoCanonicalSourceEpoch or epoch.source_binding is None:
            raise MongoSourceEpochError("bound required source epoch expected")
        self.canonical_source_epoch = epoch
        self._source_epoch_required = True


def fence_conversation_write(method):
    """Apply configured writer fencing to real conversation mutation entrypoints."""
    from functools import wraps

    @wraps(method)
    async def guarded(self, *args, **kwargs):
        epoch = getattr(self, "canonical_source_epoch", None)
        if epoch is None:
            return await method(self, *args, **kwargs)
        tenant_id, actor_id = kwargs.get("tenant_id"), kwargs.get("owner_id")
        if type(tenant_id) is not str or type(actor_id) is not str:
            raise MongoSourceEpochError("canonical conversation write actor missing")
        active = epoch._active.get()
        nested = (active is not None and active.task is asyncio.current_task()
                  and active.tenant_id == tenant_id and active.actor_id == actor_id)
        expected = None
        if not nested and method.__name__ not in {"create_thread", "_begin_owned_retirement", "_retire_owned_thread"}:
            # A late finalizer must fail before WRITING after a thread is
            # retired. Bind this read-only preflight to the same actor epoch;
            # a concurrent retirement then fails the acquisition CAS safely.
            expected = await epoch.read_epoch(tenant_id=tenant_id, actor_id=actor_id, context_id=actor_id)
            await self._source_write_preflight(method.__name__, args, kwargs)
        async with epoch.writer(tenant_id=tenant_id, actor_id=actor_id, expected_epoch=expected):
            return await method(self, *args, **kwargs)

    guarded.__canonical_source_writer_fence__ = "conversation"
    return guarded


def fence_memory_commit(method):
    """Admit governed memory mutation before reservation, CAS and publication."""
    from functools import wraps

    @wraps(method)
    async def guarded(self, proposal, *args, **kwargs):
        epoch = getattr(self, "canonical_source_epoch", None)
        if epoch is None:
            return await method(self, proposal, *args, **kwargs)
        from skeleton.contracts.memory_record import MemoryWriteProposal

        if not isinstance(proposal, MemoryWriteProposal):
            raise MongoSourceEpochError("canonical memory write proposal required")
        async with epoch.writer(tenant_id=proposal.tenant_id, actor_id=proposal.subject_id):
            return await method(self, proposal, *args, **kwargs)

    guarded.__canonical_source_writer_fence__ = "memory_commit"
    return guarded


def fence_memory_tombstone(method):
    """Pin current memory subject before tombstone; underlying CAS rechecks it."""
    from functools import wraps

    @wraps(method)
    async def guarded(self, memory_id, *args, **kwargs):
        epoch = getattr(self, "canonical_source_epoch", None)
        if epoch is None:
            return await method(self, memory_id, *args, **kwargs)
        tenant_id = kwargs.get("tenant_id")
        namespace = kwargs.get("namespace")
        current = await self.get(
            memory_id, tenant_id=tenant_id, namespace=namespace,
            include_tombstoned=True,
        )
        # The lookup result is not an authority to select a different actor.
        # Validate exact scalar identities before comparisons or writer CAS:
        # hostile string subclasses can override equality and forge scope.
        if (type(tenant_id) is not str or type(namespace) is not str
                or current is None
                or type(getattr(current, "tenant_id", None)) is not str
                or type(getattr(current, "namespace", None)) is not str
                or type(getattr(current, "subject_id", None)) is not str
                or current.tenant_id != tenant_id or current.namespace != namespace):
            raise MongoSourceEpochError("canonical memory tombstone scope changed")
        async with epoch.writer(tenant_id=tenant_id, actor_id=current.subject_id):
            return await method(self, memory_id, *args, **kwargs)

    guarded.__canonical_source_writer_fence__ = "memory_tombstone"
    return guarded


# A witnessed Mongo primitive may publish only while its own facade holds
# both the canonical actor epoch and the independent-witness handoff. This is
# an in-process routing assertion, not a substitute for external CAS security.
_ACTIVE_WITNESSED_HANDOFF: ContextVar[tuple[Any, Any, str, str, asyncio.Task[Any]] | None] = (
    ContextVar("skeleton.canonical_memento_witness_handoff", default=None)
)


@asynccontextmanager
async def _witnessed_memento_handoff(
    *, mongo: Any, witness: Any, tenant_id: str, actor_id: str,
):
    conversation = getattr(mongo, "conversation", None)
    epoch = getattr(conversation, "canonical_source_epoch", None)
    if epoch is None:
        yield
        return
    if witness is not getattr(conversation, "memento_witness", None):
        raise MongoSourceEpochError("witness handoff does not match canonical owner")
    epoch.require_actor_writer(tenant_id=tenant_id, actor_id=actor_id)
    task = asyncio.current_task()
    if task is None or _ACTIVE_WITNESSED_HANDOFF.get() is not None:
        raise MongoSourceEpochError("witness handoff must be unique to one writer task")
    token = _ACTIVE_WITNESSED_HANDOFF.set(
        (mongo, witness, tenant_id, actor_id, task)
    )
    try:
        yield
    finally:
        _ACTIVE_WITNESSED_HANDOFF.reset(token)


def fence_memento_write(method):
    """Include canonical ciphertext publication/erasure in actor writer custody.

    The memento archive is derivative of the canonical conversation, but its
    frame transaction and retirement mutate that conversation's stored head.
    They must participate in the very same actor-scoped majority-durable epoch.
    """
    from functools import wraps

    @wraps(method)
    async def guarded(self, *args, **kwargs):
        conversation = getattr(self, "conversation", None)
        epoch = getattr(conversation, "canonical_source_epoch", None)
        if epoch is None:
            return await method(self, *args, **kwargs)
        if "archive" in kwargs:
            from skeleton.context.sealed_memento import SealedMementoArchive

            archive = kwargs["archive"]
            if not isinstance(archive, SealedMementoArchive):
                raise MongoSourceEpochError("canonical memento archive binding required")
            tenant_id, actor_id = archive.binding.tenant_id, archive.binding.owner_id
        else:
            tenant_id, actor_id = kwargs.get("tenant_id"), kwargs.get("owner_id")
        if (type(tenant_id) is not str or type(actor_id) is not str
                or not tenant_id or not actor_id):
            raise MongoSourceEpochError("canonical memento mutation actor missing")
        if ("archive" not in kwargs and
                (type(kwargs.get("thread_id")) is not str
                 or not kwargs["thread_id"])):
            # Syntactically invalid no-write denials must not quarantine an
            # otherwise stable actor epoch merely by acquiring it.
            raise MongoSourceEpochError("canonical memento mutation thread missing")
        if "archive" in kwargs and method.__name__ == "publish":
            # A protected Mongo source must NEVER use the legacy independent-
            # witness bypass. Reject policy mistakes before acquiring the
            # majority epoch so a denied no-write call cannot quarantine it.
            if kwargs.get("custody_mode", "legacy") != "witnessed":
                raise MongoSourceEpochError("protected memento requires witnessed custody")
            witness = getattr(conversation, "memento_witness", None)
            if not all(callable(getattr(witness, name, None)) for name in (
                "read", "compare_and_set",
            )):
                raise MongoSourceEpochError("protected memento requires independent witness")
            handoff = _ACTIVE_WITNESSED_HANDOFF.get()
            if (handoff is None or handoff[0] is not self
                    or handoff[1] is not witness or handoff[2] != tenant_id
                    or handoff[3] != actor_id
                    or handoff[4] is not asyncio.current_task()):
                raise MongoSourceEpochError(
                    "protected memento publication requires witnessed handoff"
                )
        async with epoch.writer(tenant_id=tenant_id, actor_id=actor_id):
            return await method(self, *args, **kwargs)

    guarded.__canonical_source_writer_fence__ = "memento"
    return guarded


# This is an IN-PROCESS, versioned inventory of the known canonical source
# mutation surfaces. It is not proof of external deployment writer coverage:
# unregistered services and direct database operations still need operator audit.
_CONVERSATION_WRITER_METHODS = (
    "create_thread", "rename_thread", "append_message",
    "bind_chat_execution", "_mutate_chat_dispatch", "append_user_message",
    "commit_assistant_message", "regenerate_assistant_message",
    "edit_user_message", "bind_user_request_refs",
    "bind_user_engine_command", "bind_regeneration_request",
    "transition_regeneration_dispatch", "set_state",
    "_begin_owned_retirement", "_retire_owned_thread",
)
_MEMORY_WRITER_METHODS = {
    "commit": "memory_commit",
    "tombstone": "memory_tombstone",
}
_MEMORY_INTERNAL_MUTATION_METHODS = (
    "_ensure_revision_and_projection", "_recover_reservation",
    "_reserve", "_release_failed_reservation", "_commit_reservation",
)


def _require_unshadowed_writer(owner: Any, class_method: Any, name: str) -> None:
    """Reject instance-level overrides of otherwise decorated source writers.

    Checking only the class method misses a mutable instance attribute that
    shadows a fenced entrypoint. A protected owner must dispatch the exact
    class descriptor bound to that owner, including internal memory helpers.
    """
    try:
        bound = getattr(owner, name)
    except Exception:
        raise MongoSourceEpochError("canonical writer binding unavailable: " + name) from None
    if (not callable(class_method) or getattr(bound, "__self__", None) is not owner
            or getattr(bound, "__func__", None) is not class_method):
        raise MongoSourceEpochError("canonical writer instance override: " + name)


def verify_canonical_source_writer_inventory(*, conversation: Any, memory: Any, epoch: Any) -> None:
    """Fail closed if an expected production Mongo mutation loses writer custody.

    This detects missing decorators or subclass overrides of the known canonical
    entrypoints. It does not assert that independently deployed readers, other
    owners, backups, restorers or raw Mongo clients have been reconciled.
    """
    from core.conversations import MongoConversationAuthority
    from skeleton.persistence.memory_repository import MongoMemoryRepository

    if not isinstance(epoch, MongoCanonicalSourceEpoch):
        raise MongoSourceEpochError("canonical source requires majority-durable epoch")
    if not isinstance(conversation, MongoConversationAuthority):
        raise MongoSourceEpochError("canonical conversation must be production Mongo authority")
    if type(memory) is not MongoMemoryRepository:
        raise MongoSourceEpochError("canonical memory must be production Mongo repository")
    if (conversation.canonical_source_epoch is not epoch
            or memory.canonical_source_epoch is not epoch):
        raise MongoSourceEpochError("canonical owners must share one installed epoch")

    for name in _CONVERSATION_WRITER_METHODS:
        expected = getattr(MongoConversationAuthority, name, None)
        active = getattr(type(conversation), name, None)
        if (active is not expected
                or getattr(active, "__canonical_source_writer_fence__", None) != "conversation"):
            raise MongoSourceEpochError("unfenced canonical conversation writer: " + name)
        _require_unshadowed_writer(conversation, expected, name)
    for name in ("chat_dispatch", "chat_dispatch_state"):
        expected = getattr(MongoConversationAuthority, name, None)
        if getattr(type(conversation), name, None) is not expected:
            raise MongoSourceEpochError("canonical dispatch read facade override: " + name)
        _require_unshadowed_writer(conversation, expected, name)
    expected = getattr(MongoConversationAuthority, "_source_write_preflight", None)
    _require_unshadowed_writer(conversation, expected, "_source_write_preflight")
    for name, fence in _MEMORY_WRITER_METHODS.items():
        method = getattr(MongoMemoryRepository, name, None)
        if getattr(method, "__canonical_source_writer_fence__", None) != fence:
            raise MongoSourceEpochError("unfenced canonical memory writer: " + name)
        _require_unshadowed_writer(memory, method, name)
    for name in _MEMORY_INTERNAL_MUTATION_METHODS:
        method = getattr(MongoMemoryRepository, name, None)
        if not callable(method):
            raise MongoSourceEpochError("missing fenced Mongo memory mutation helper: " + name)
        _require_unshadowed_writer(memory, method, name)
    method = getattr(MongoMemoryRepository, "_require_canonical_writer", None)
    if not callable(method):
        raise MongoSourceEpochError("missing internal Mongo memory writer guard")
    _require_unshadowed_writer(memory, method, "_require_canonical_writer")
    from skeleton.persistence.mongo_memento_repository import MongoMementoAuthority

    # The ciphertext sidecar edits the canonical conversation's head and
    # physically erases its frames. Keep both operations in the known source
    # inventory: an un-fenced derivative writer breaks source epoch guarantees.
    for name in ("publish", "retire_thread"):
        method = getattr(MongoMementoAuthority, name, None)
        if getattr(method, "__canonical_source_writer_fence__", None) != "memento":
            raise MongoSourceEpochError("unfenced canonical memento writer: " + name)


__all__ = [
    "MongoSourceEpochError", "MongoCanonicalSourceEpoch", "DeliveryAuthorizationReceipt", "fence_conversation_write",
    "fence_memory_commit", "fence_memory_tombstone",
    "verify_canonical_source_writer_inventory", "fence_memento_write",
]
