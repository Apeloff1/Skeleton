"""Live local source-writer custody through the existing authenticated Mongo authority.

Signatures prove a running, inventoried writer answered one exact challenge.
They do not prove retirement of old credentials/processes; the separate audited
migration authority must establish that before any source epoch is initialized.
"""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
import re
import secrets
import time
from typing import Any, Callable

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from .mongo_source_epoch import (
    DeliveryAuthorizationReceipt, MongoCanonicalSourceEpoch, MongoSourceEpochError, _digest_field,
)

PROTOCOL_VERSION = "source-writer-v2"
SOURCE_SCHEMA = "skeleton.canonical-source-binding.v2"
COLLECTIONS = {
    "conversation": ("conversation_threads", "conversation_messages", "conversation_memento_frames", "chat_attachments"),
    "memory": ("canonical_memory_records", "canonical_memory_idempotency", "canonical_memory_revisions", "canonical_memory_projection_outbox"),
    "epoch": ("canonical_source_epochs", "canonical_source_writer_sessions", "canonical_source_custody_challenges", "canonical_source_custody_responses", "canonical_source_migrations"),
}
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,62}$")
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_HEX = re.compile(r"^[0-9a-f]{64}$")
_DOMAIN = b"skeleton.source-writer-custody.v2\0"
_MAX_BYTES = 16384
_TTL = 10
_MEMORY_BYTES = 1024 * 1024 - 16384


class SourceCustodyError(MongoSourceEpochError):
    """Source custody is absent, stale, mismatched or unverified."""


def _canonical(value: object, *, limit: int = _MAX_BYTES) -> bytes:
    try:
        raw = json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")
    except (TypeError, ValueError, RecursionError):
        raise SourceCustodyError("source custody data invalid") from None
    if len(raw) > limit:
        raise SourceCustodyError("source custody data exceeds bound")
    return raw


def _scope(tenant_id: object, actor_id: object, context_id: object) -> None:
    MongoCanonicalSourceEpoch._key(tenant_id, actor_id)
    MongoCanonicalSourceEpoch._key(tenant_id, context_id)


def reviewed_memory_request(value: object) -> dict:
    """Closed exact-byte write intent; never accepts caller proposal authority."""
    fields = {"schema", "execution_id", "operation_id", "turn_id", "command_sha256",
              "native_request_sha256", "output", "output_sha256", "intent", "intent_sha256",
              "delivery_authorization"}
    if (type(value) is not dict or set(value) != fields
            or value.get("schema") != "skeleton.reviewed-memory-request.v2"
            or any(type(value.get(key)) is not str or not value[key] or len(value[key]) > 512
                   for key in ("execution_id", "operation_id", "turn_id"))
            or any(not _digest_field(value.get(key)) for key in (
                "command_sha256", "native_request_sha256", "output_sha256", "intent_sha256"))
            or type(value.get("output")) is not str or not value["output"].strip()
            or len(value["output"]) > 100000 or type(value.get("intent")) is not dict
            or sha256(value["output"].encode("utf-8")).hexdigest() != value["output_sha256"]
            or sha256(_canonical(value["intent"], limit=_MEMORY_BYTES)).hexdigest() != value["intent_sha256"]):
        raise SourceCustodyError("exact reviewed memory request invalid")
    DeliveryAuthorizationReceipt.from_wire(value["delivery_authorization"])
    # Detach mutable caller data before the first await.
    return json.loads(_canonical(value, limit=_MEMORY_BYTES))


@dataclass(frozen=True, slots=True)
class ReviewedMemoryWritebackReceipt:
    tenant_id: str
    actor_id: str
    context_id: str
    execution_id: str
    challenge_nonce: str
    source_epoch_before: int
    source_epoch_after: int
    binding_sha256: str
    request_sha256: str
    output_sha256: str
    intent_sha256: str
    delivery_authorization_sha256: str
    memory_id: str
    memory_version: int

    def to_wire(self) -> dict:
        return {"schema": "skeleton.reviewed-memory-receipt.v2", **{
            name: getattr(self, name) for name in self.__dataclass_fields__}}

    @classmethod
    def from_wire(cls, value: object):
        if (type(value) is not dict or set(value) != {"schema", *cls.__dataclass_fields__}
                or value.get("schema") != "skeleton.reviewed-memory-receipt.v2"):
            raise SourceCustodyError("reviewed memory receipt schema invalid")
        _scope(value["tenant_id"], value["actor_id"], value["context_id"])
        if (any(not _digest_field(value[key]) for key in (
                    "challenge_nonce", "binding_sha256", "request_sha256", "output_sha256",
                    "intent_sha256", "delivery_authorization_sha256"))
                or any(type(value[key]) is not str or not value[key] or len(value[key]) > 512
                       for key in ("execution_id", "memory_id"))
                or type(value["source_epoch_before"]) is not int
                or not 2 <= value["source_epoch_before"] < (1 << 63) - 2
                or value["source_epoch_before"] % 2
                or type(value["source_epoch_after"]) is not int
                or value["source_epoch_after"] != value["source_epoch_before"] + 2
                or type(value["memory_version"]) is not int or value["memory_version"] < 1):
            raise SourceCustodyError("reviewed memory receipt binding invalid")
        return cls(**{key: value[key] for key in cls.__dataclass_fields__})


def _validate_memory_receipt(value: object, *, request: dict, scope: dict,
                             nonce: str, binding: SourceDeploymentBinding):
    receipt = ReviewedMemoryWritebackReceipt.from_wire(value)
    authorization = DeliveryAuthorizationReceipt.from_wire(request["delivery_authorization"])
    if ((receipt.tenant_id, receipt.actor_id, receipt.context_id, receipt.execution_id,
            receipt.challenge_nonce, receipt.source_epoch_before, receipt.binding_sha256,
            receipt.output_sha256, receipt.intent_sha256, receipt.delivery_authorization_sha256,
            receipt.request_sha256) != (scope["tenant_id"], scope["actor_id"], scope["context_id"],
            request["execution_id"], nonce, scope["epoch"], binding.digest, request["output_sha256"],
            request["intent_sha256"], authorization.authorization_sha256,
            sha256(_canonical(request, limit=_MEMORY_BYTES)).hexdigest())):
        raise SourceCustodyError("signed memory transition differs from reviewed intent")
    return receipt


@dataclass(frozen=True, slots=True)
class SourceDeploymentBinding:
    deployment_id: str
    generation: int
    replica_set: str
    conversation_database: str
    memory_database: str
    epoch_database: str
    release_sha256: str
    protocol_version: str = PROTOCOL_VERSION
    source_schema: str = SOURCE_SCHEMA

    def __post_init__(self) -> None:
        if (type(self.deployment_id) is not str or not _ID.fullmatch(self.deployment_id)
                or type(self.replica_set) is not str or not _ID.fullmatch(self.replica_set)
                or type(self.generation) is not int or not 1 <= self.generation < (1 << 31)
                or type(self.release_sha256) is not str or not _HEX.fullmatch(self.release_sha256)
                or type(self.protocol_version) is not str or self.protocol_version != PROTOCOL_VERSION
                or type(self.source_schema) is not str or self.source_schema != SOURCE_SCHEMA
                or any(type(name) is not str or not _NAME.fullmatch(name) for name in (
                    self.conversation_database, self.memory_database, self.epoch_database))):
            raise SourceCustodyError("source deployment binding invalid")

    def to_wire(self) -> dict[str, Any]:
        return {name: getattr(self, name) for name in (
            "deployment_id", "generation", "replica_set", "conversation_database",
            "memory_database", "epoch_database", "release_sha256", "protocol_version", "source_schema")
        } | {"collections": {key: list(names) for key, names in COLLECTIONS.items()}}

    @classmethod
    def from_wire(cls, value: object) -> SourceDeploymentBinding:
        names = {"deployment_id", "generation", "replica_set", "conversation_database", "memory_database", "epoch_database", "release_sha256", "protocol_version", "source_schema", "collections"}
        if (type(value) is not dict or set(value) != names
                or value.get("collections") != {key: list(items) for key, items in COLLECTIONS.items()}):
            raise SourceCustodyError("closed source deployment binding required")
        return cls(**{key: value[key] for key in names - {"collections"}})

    @property
    def digest(self) -> str:
        return sha256(_canonical(self.to_wire())).hexdigest()

    def assert_owners(self, *, conversation: Any, memory: Any, epoch: Any) -> None:
        """Check physical binding only; signed live custody certifies writers."""
        if (type(epoch) is not MongoCanonicalSourceEpoch or epoch.source_binding != self
                or conversation.canonical_source_epoch is not epoch
                or memory.canonical_source_epoch is not epoch):
            raise SourceCustodyError("source owners do not share the declared epoch")
        database = epoch._database
        if database.name != self.epoch_database:
            raise SourceCustodyError("source epoch database mismatch")
        expected = (
            (conversation.threads, self.conversation_database, "conversation_threads"),
            (conversation.messages, self.conversation_database, "conversation_messages"),
            (memory.records, self.memory_database, "canonical_memory_records"),
            (memory.idempotency, self.memory_database, "canonical_memory_idempotency"),
            (memory.revisions, self.memory_database, "canonical_memory_revisions"),
            (memory.projection_outbox, self.memory_database, "canonical_memory_projection_outbox"),
        )
        for collection, name, fixed in expected:
            if (collection.name != fixed or collection.database.name != name
                    or collection.database.client is not database.client
                    or collection.write_concern.document.get("w") != "majority"
                    or collection.write_concern.document.get("j") is not True):
                raise SourceCustodyError("source collection deployment or durability mismatch")


def source_writer_inventory() -> dict[str, Any]:
    # Actual descriptor/decorator checks run in the application custodian before
    # signing. This public descriptor lets the engine pin the expected protocol
    # without importing the backend application or its database globals.
    from .mongo_source_epoch import _CONVERSATION_WRITER_METHODS, _MEMORY_INTERNAL_MUTATION_METHODS
    return {"schema": "skeleton.canonical-source-writer-inventory.v2",
            "conversation": list(_CONVERSATION_WRITER_METHODS),
            "memory": ["commit", "tombstone", *_MEMORY_INTERNAL_MUTATION_METHODS],
            "memento": ["publish", "retire_thread"],
            "attachments": ["upload_attachment", "_publish_attachment", "_recover_attachment_pending",
                            "_commit_attachment", "_cleanup_owner", "delete_attachment",
                            "retire_attachment_record", "_retire_attachment_record_owned", "retire_conversation_attachments"],
            "memory_retirement": {"schema": "skeleton.canonical-memory-withdrawal-writer.v1",
                "owner": "backend/core/canonical_memory.py",
                "methods": ["withdraw", "_withdraw_owned", "_publish_receipt", "verify_inventory"],
                "modes": ["withdraw", "expiry"]},
            "derived_only": ["mark_projection_published", "_reserve_quota", "_release_quota"],
            "held": ["execute_due_retention", "execute_governed_deletion"],
            "driver_retry_policy": {"retry_writes": False, "retry_reads": False},
            "collections": {key: list(names) for key, names in COLLECTIONS.items()}}


def source_writer_inventory_digest() -> str:
    return sha256(_canonical(source_writer_inventory())).hexdigest()


def _collection(database: Any, name: str, *, linearizable: bool = False) -> Any:
    from pymongo.read_concern import ReadConcern
    from pymongo.read_preferences import ReadPreference
    from pymongo.write_concern import WriteConcern
    return database.get_collection(name, read_concern=ReadConcern("linearizable" if linearizable else "majority"),
        read_preference=ReadPreference.PRIMARY, write_concern=WriteConcern(w="majority", j=True, wtimeout=5000))


def require_nonretrying_source_driver(database: Any) -> None:
    """Reject automatic driver replays before the first protected operation."""
    from motor.motor_asyncio import AsyncIOMotorClient
    client = getattr(database, "client", None)
    if not isinstance(client, AsyncIOMotorClient):
        raise SourceCustodyError("canonical source driver required")
    options = client.delegate.options
    if options.retry_writes is not False or options.retry_reads is not False:
        raise SourceCustodyError("automatic source driver retries forbidden")


async def verify_authenticated_source_database(database: Any, binding: SourceDeploymentBinding) -> str:
    if type(binding) is not SourceDeploymentBinding or database.name != binding.epoch_database:
        raise SourceCustodyError("source custody database mismatch")
    try:
        require_nonretrying_source_driver(database)
        async with asyncio.timeout(3):
            hello = await database.command("hello")
            auth = await database.command("connectionStatus")
        if (type(hello) is not dict or hello.get("setName") != binding.replica_set
                or hello.get("isWritablePrimary") is not True):
            raise SourceCustodyError("authenticated source replica-set primary required")
        info = auth.get("authInfo") if type(auth) is dict else None
        if type(info) is not dict:
            raise SourceCustodyError("source database authentication unavailable")
        users, roles = info.get("authenticatedUsers"), info.get("authenticatedUserRoles")
        if (type(users) is not list or not 1 <= len(users) <= 16
                or type(roles) is not list or not 1 <= len(roles) <= 64):
            raise SourceCustodyError("source database principal and roles required")
        for entries, key in ((users, "user"), (roles, "role")):
            for entry in entries:
                if (type(entry) is not dict or set(entry) != {key, "db"}
                        or any(type(entry[field]) is not str or not _ID.fullmatch(entry[field]) for field in (key, "db"))):
                    raise SourceCustodyError("source database authenticated identity invalid")
        return sha256(_canonical({"users": sorted(users, key=lambda v: (v["db"], v["user"])),
                                  "roles": sorted(roles, key=lambda v: (v["db"], v["role"]))})).hexdigest()
    except SourceCustodyError:
        raise
    except Exception:
        raise SourceCustodyError("source database authority unavailable") from None


async def verify_active_source_migration(database: Any, binding: SourceDeploymentBinding) -> None:
    """Read operator-only deployment custody; never publish self-approval."""
    async with asyncio.timeout(3):
        row = await _collection(database, "canonical_source_migrations", linearizable=True).find_one(
            {"_id": binding.digest}, max_time_ms=2000)
    if (type(row) is not dict or row.get("schema") != "skeleton.guarded-source-migration.v2"
            or row.get("binding_sha256") != binding.digest or row.get("deployment_id") != binding.deployment_id
            or type(row.get("generation")) is not int or row["generation"] != binding.generation
            or row.get("release_sha256") != binding.release_sha256
            or row.get("protocol_version") != binding.protocol_version or row.get("phase") != "active"
            or any(type(row.get(field)) is not str or not _HEX.fullmatch(row[field])
                   for field in ("authorization_sha256", "source_scope_inventory_sha256"))):
        raise SourceCustodyError("active operator source migration required")


class MongoSourceWriterCustodian:
    """Bounded application-side responder; never owns or clears source epochs."""

    def __init__(self, database: Any, *, binding: SourceDeploymentBinding,
                 private_key: Ed25519PrivateKey, authority_id: str,
                 epoch: MongoCanonicalSourceEpoch, inventory_reader: Callable[[], str],
                 context_reader: Callable | None = None,
                 memory_writer: Callable | None = None) -> None:
        if (type(binding) is not SourceDeploymentBinding or not isinstance(private_key, Ed25519PrivateKey)
                or type(authority_id) is not str or not _ID.fullmatch(authority_id)
                or type(epoch) is not MongoCanonicalSourceEpoch or epoch.source_binding != binding
                or epoch._database is not database or not callable(inventory_reader)):
            raise SourceCustodyError("source writer custodian configuration invalid")
        self.database, self.binding, self.epoch = database, binding, epoch
        self._key, self.authority_id, self._inventory = private_key, authority_id, inventory_reader
        self._context_reader = context_reader
        if memory_writer is not None and not callable(memory_writer):
            raise SourceCustodyError("known reviewed memory writer required")
        self._memory_writer = memory_writer
        self.sessions = _collection(database, "canonical_source_writer_sessions")
        self.challenges = _collection(database, "canonical_source_custody_challenges")
        self.responses = _collection(database, "canonical_source_custody_responses")
        self.session_id = secrets.token_hex(32)
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self._principal: str | None = None
        self._closed = False
        self.last_error_code: str | None = None

    def _inventory_digest(self) -> str:
        digest = self._inventory()
        if type(digest) is not str or digest != source_writer_inventory_digest():
            raise SourceCustodyError("installed writer inventory mismatch")
        return digest

    async def start(self) -> None:
        if self._task is not None or self._closed:
            raise SourceCustodyError("source writer custodian already started or closed")
        self._inventory_digest()
        self._principal = await verify_authenticated_source_database(self.database, self.binding)
        await verify_active_source_migration(self.database, self.binding)
        row = {"_id": self.authority_id, "schema": "skeleton.source-writer-session.v2",
               "session_id": self.session_id, "binding_sha256": self.binding.digest,
               "inventory_sha256": source_writer_inventory_digest(), "sequence": 0, "status": "active", "created_at": int(time.time())}
        try:
            async with asyncio.timeout(6):
                existing = await self.sessions.find_one({"_id": self.authority_id})
                if existing is None:
                    await self.sessions.insert_one(row)
                else:
                    if existing.get("status") != "closed" or existing.get("binding_sha256") != self.binding.digest:
                        raise SourceCustodyError("previous writer session requires audited retirement")
                    changed = await self.sessions.replace_one({"_id": self.authority_id, "session_id": existing["session_id"],
                        "status": "closed", "binding_sha256": self.binding.digest}, row)
                    if changed.modified_count != 1:
                        raise SourceCustodyError("writer session replacement lost custody")
        except SourceCustodyError:
            raise
        except Exception:
            raise SourceCustodyError("source writer session publication uncertain") from None
        self._task = asyncio.create_task(self._serve(), name="canonical-source-writer-custody")

    async def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                await self.respond_pending()
                self.last_error_code = None
            except asyncio.CancelledError:
                raise
            except Exception:
                self.last_error_code = "source_custody_unavailable"
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=.05)
            except TimeoutError:
                pass

    async def respond_pending(self) -> int:
        now = int(time.time())
        async with asyncio.timeout(6):
            rows = await self.challenges.find({"authority_id": self.authority_id, "session_id": self.session_id,
                "binding_sha256": self.binding.digest, "state": "queued", "expires_at": {"$gte": now},
                "$expr": {"$lte": [{"$bsonSize": "$$ROOT"}, 1024 * 1024]}}).sort("issued_at", 1).limit(8).to_list(length=8)
        count = 0
        async with asyncio.timeout(6):
            for row in rows:
                try:
                    await self._respond(row)
                    count += 1
                except (SourceCustodyError, ValueError, TypeError, KeyError):
                    # A malformed record never becomes a generic signing oracle.
                    continue
        return count

    async def _respond(self, row: dict) -> None:
        if type(row) is not dict or "purge_at" not in row:
            raise SourceCustodyError("source challenge expiry required")
        row = {key: value for key, value in row.items() if key != "purge_at"}
        fields = {"_id", "schema", "authority_id", "session_id", "binding_sha256", "nonce", "tenant_id", "actor_id", "context_id", "epoch", "issued_at", "expires_at", "state", "operation", "thread_id", "turn_id", "delivery_request"}
        if row.get("operation") == "memory_commit":
            fields.add("memory_request")
        if (type(row) is not dict or set(row) != fields or row["schema"] != "skeleton.source-custody-challenge.v2"
                or row["authority_id"] != self.authority_id or row["session_id"] != self.session_id
                or row["binding_sha256"] != self.binding.digest or row["state"] != "queued"
                or type(row["nonce"]) is not str or not _HEX.fullmatch(row["nonce"])
                or row["_id"] != row["nonce"] or type(row["epoch"]) is not int or row["epoch"] < 2 or row["epoch"] % 2
                or type(row["issued_at"]) is not int or type(row["expires_at"]) is not int
                or not row["issued_at"] <= int(time.time()) <= row["expires_at"]
                or row["expires_at"] - row["issued_at"] != _TTL):
            raise SourceCustodyError("source custody challenge invalid")
        _scope(row["tenant_id"], row["actor_id"], row["context_id"])
        if row["operation"] not in ("attest", "context", "delivery_authorize", "memory_commit"):
            raise SourceCustodyError("unknown source custody operation")
        if row["operation"] in ("attest", "delivery_authorize", "memory_commit"):
            if row["thread_id"] != "" or row["turn_id"] != "":
                raise SourceCustodyError("source authorization does not read context")
        elif (not callable(self._context_reader) or type(row["thread_id"]) is not str
                or len(row["thread_id"]) > 512 or type(row["turn_id"]) is not str
                or not row["turn_id"] or len(row["turn_id"]) > 512):
            raise SourceCustodyError("source context request invalid")
        if row["operation"] == "delivery_authorize":
            request = row["delivery_request"]
            if (type(request) is not dict or set(request) != {"request_sha256", "output_sha256", "reviewer_generation_sha256"}
                    or any(not _digest_field(value) for value in request.values())):
                raise SourceCustodyError("exact bounded delivery request required")
        elif row["delivery_request"] is not None:
            raise SourceCustodyError("unexpected source delivery request")
        if row["operation"] == "memory_commit":
            if not callable(self._memory_writer):
                raise SourceCustodyError("reviewed memory backend is unavailable")
            reviewed_memory_request(row["memory_request"])
        self._inventory_digest()
        await verify_active_source_migration(self.database, self.binding)
        if await verify_authenticated_source_database(self.database, self.binding) != self._principal:
            raise SourceCustodyError("source writer principal changed")
        async with asyncio.timeout(6):
            session = await self.sessions.find_one({"_id": self.authority_id, "session_id": self.session_id, "status": "active"})
            if session is None:
                raise SourceCustodyError("source writer session retired")
            current = await self.epoch.read_epoch(tenant_id=row["tenant_id"], actor_id=row["actor_id"], context_id=row["context_id"])
            if current != row["epoch"]:
                raise SourceCustodyError("source writer challenge epoch changed")
            # Claim once before signing; uncertain publication is never retried.
            claimed = await self.challenges.update_one({"_id": row["_id"], "state": "queued", "session_id": self.session_id}, {"$set": {"state": "claimed"}})
            if claimed.modified_count != 1:
                return
            context = None
            delivery_receipt = None
            memory_receipt = None
            if row["operation"] == "delivery_authorize":
                delivery_receipt = (await self.epoch.authorize_delivery(
                    tenant_id=row["tenant_id"], actor_id=row["actor_id"], expected_epoch=row["epoch"],
                    expected_binding_sha256=self.binding.digest, **row["delivery_request"])).to_wire()
            if row["operation"] == "context":
                context = await self._context_reader(tenant_id=row["tenant_id"], actor_id=row["actor_id"],
                    context_id=row["context_id"], thread_id=row["thread_id"], turn_id=row["turn_id"])
                _canonical(context, limit=1024 * 1024 - 8192)
            if row["operation"] == "memory_commit":
                memory_receipt = await self._memory_writer(tenant_id=row["tenant_id"], actor_id=row["actor_id"],
                    context_id=row["context_id"], expected_epoch=current, challenge_nonce=row["nonce"],
                    request=row["memory_request"])
                transition = _validate_memory_receipt(memory_receipt, request=row["memory_request"],
                    scope=row, nonce=row["nonce"], binding=self.binding)
                current = transition.source_epoch_after
            if await self.epoch.read_epoch(tenant_id=row["tenant_id"], actor_id=row["actor_id"], context_id=row["context_id"]) != current:
                raise SourceCustodyError("source epoch changed during custody response")
            from pymongo import ReturnDocument
            sequenced = await self.sessions.find_one_and_update({"_id": self.authority_id,
                "session_id": self.session_id, "status": "active", "sequence": {"$lt": (1 << 31) - 1}},
                {"$inc": {"sequence": 1}}, return_document=ReturnDocument.AFTER)
            if sequenced is None:
                raise SourceCustodyError("source writer sequence unavailable")
            payload = {"schema": "skeleton.source-custody-response.v2", "challenge": row,
                       "sequence": sequenced["sequence"], "context": context, "delivery_receipt": delivery_receipt,
                       "inventory_sha256": self._inventory_digest(), "principal_sha256": self._principal,
                       "release_sha256": self.binding.release_sha256, "protocol_version": self.binding.protocol_version}
            if row["operation"] == "memory_commit":
                payload["memory_receipt"] = memory_receipt
            signature = self._key.sign(_DOMAIN + _canonical(payload, limit=1024 * 1024)).hex()
            await self.responses.insert_one({"_id": row["_id"], "payload": payload, "signature": signature,
                "purge_at": datetime.fromtimestamp(row["expires_at"] + 30, timezone.utc)})

    async def close(self) -> None:
        if self._closed:
            return
        self._stop.set()
        if self._task is not None:
            async with asyncio.timeout(12):
                await asyncio.shield(self._task)
            async with asyncio.timeout(6):
                result = await self.sessions.update_one({"_id": self.authority_id, "session_id": self.session_id,
                    "status": "active"}, {"$set": {"status": "closed", "closed_at": int(time.time())}})
                if result.modified_count != 1:
                    raise SourceCustodyError("source writer close custody uncertain")
        self._closed = True


class MongoSourceCustodyVerifier:
    def __init__(self, database: Any, *, binding: SourceDeploymentBinding,
                 public_key: Ed25519PublicKey, authority_id: str) -> None:
        if (type(binding) is not SourceDeploymentBinding or not isinstance(public_key, Ed25519PublicKey)
                or type(authority_id) is not str or not _ID.fullmatch(authority_id)
                or database.name != binding.epoch_database):
            raise SourceCustodyError("source custody verifier configuration invalid")
        self.database, self.binding, self.authority_id, self._key = database, binding, authority_id, public_key
        self.sessions = _collection(database, "canonical_source_writer_sessions", linearizable=True)
        self.challenges = _collection(database, "canonical_source_custody_challenges")
        self.responses = _collection(database, "canonical_source_custody_responses", linearizable=True)
        self._slot = asyncio.Lock()
        self._sequences: dict[str, int] = {}
        self._reviewed_deliveries: OrderedDict[str, tuple] = OrderedDict()

    async def verify(self, *, tenant_id: str, actor_id: str, context_id: str, epoch: int) -> int:
        _scope(tenant_id, actor_id, context_id)
        if type(epoch) is not int or epoch < 2 or epoch % 2:
            raise SourceCustodyError("source custody stable epoch required")
        if self._slot.locked():
            raise SourceCustodyError("source custody verifier capacity occupied")
        async with self._slot:
            try:
                async with asyncio.timeout(6):
                    return await self._verify(tenant_id=tenant_id, actor_id=actor_id, context_id=context_id, epoch=epoch,
                        operation="attest", thread_id="", turn_id="", delivery_request=None)
            except SourceCustodyError:
                raise
            except Exception:
                raise SourceCustodyError("source writer custody unavailable") from None

    async def read_current_context(self, *, tenant_id: str, actor_id: str, context_id: str,
                                   epoch: int, turn_id: str, thread_id: str = "") -> dict:
        _scope(tenant_id, actor_id, context_id)
        if (type(epoch) is not int or epoch < 2 or epoch % 2 or type(turn_id) is not str
                or not turn_id or len(turn_id) > 512 or type(thread_id) is not str or len(thread_id) > 512):
            raise SourceCustodyError("source context request invalid")
        if self._slot.locked():
            raise SourceCustodyError("source custody verifier capacity occupied")
        async with self._slot:
            try:
                async with asyncio.timeout(6):
                    result = await self._verify(tenant_id=tenant_id, actor_id=actor_id, context_id=context_id,
                        epoch=epoch, operation="context", thread_id=thread_id, turn_id=turn_id, delivery_request=None)
                if type(result) is not dict:
                    raise SourceCustodyError("signed current context missing")
                return result
            except SourceCustodyError:
                raise
            except Exception:
                raise SourceCustodyError("signed current context unavailable") from None

    async def authorize_delivery(self, *, tenant_id: str, actor_id: str, context_id: str,
        epoch: int, request_sha256: str, output_sha256: str,
        reviewer_generation_sha256: str, execution_id: str | None = None,
        native_request_sha256: str | None = None) -> DeliveryAuthorizationReceipt:
        """Ask the actual backend writer to authorize exact reviewed output once."""
        _scope(tenant_id, actor_id, context_id)
        request = {"request_sha256": request_sha256, "output_sha256": output_sha256,
                   "reviewer_generation_sha256": reviewer_generation_sha256}
        if (type(epoch) is not int or epoch < 2 or epoch % 2
                or any(not _digest_field(value) for value in request.values())):
            raise SourceCustodyError("source delivery request invalid")
        if execution_id is not None or native_request_sha256 is not None:
            identity = dict(execution_id=execution_id, tenant_id=tenant_id, actor_id=actor_id,
                context_id=context_id, request_digest=native_request_sha256, source_binding_sha256=self.binding.digest)
            if (type(execution_id) is not str or not execution_id or len(execution_id) > 512
                    or not _digest_field(native_request_sha256)
                    or request_sha256 != sha256(b"skeleton.execution-delivery-request.v2\0" + _canonical(identity)).hexdigest()):
                raise SourceCustodyError("delivery execution identity invalid")
        if self._slot.locked():
            raise SourceCustodyError("source custody verifier capacity occupied")
        async with self._slot:
            try:
                async with asyncio.timeout(6):
                    result = await self._verify(tenant_id=tenant_id, actor_id=actor_id,
                        context_id=context_id, epoch=epoch, operation="delivery_authorize",
                        thread_id="", turn_id="", delivery_request=request)
                receipt = DeliveryAuthorizationReceipt.from_wire(result)
                if execution_id is not None:
                    self._reviewed_deliveries[execution_id] = (receipt, context_id, native_request_sha256)
                    self._reviewed_deliveries.move_to_end(execution_id)
                    while len(self._reviewed_deliveries) > 128:
                        self._reviewed_deliveries.popitem(last=False)
                return receipt
            except SourceCustodyError:
                raise
            except Exception:
                # In particular never retry the claimed challenge/CAS after
                # a transport timeout or ambiguous backend publication.
                raise SourceCustodyError("source delivery authorization unavailable") from None

    async def commit_reviewed_memory(self, *, tenant_id: str, actor_id: str, context_id: str,
                                     epoch: int, request: dict) -> ReviewedMemoryWritebackReceipt:
        _scope(tenant_id, actor_id, context_id)
        request = reviewed_memory_request(request)
        authorization = DeliveryAuthorizationReceipt.from_wire(request["delivery_authorization"])
        if ((authorization.tenant_id, authorization.actor_id, authorization.source_epoch,
                authorization.binding_sha256, authorization.output_sha256)
                != (tenant_id, actor_id, epoch, self.binding.digest, request["output_sha256"])):
            raise SourceCustodyError("reviewed memory authorization scope invalid")
        if self._slot.locked():
            raise SourceCustodyError("source custody verifier capacity occupied")
        async with self._slot:
            try:
                async with asyncio.timeout(6):
                    result = await self._verify(tenant_id=tenant_id, actor_id=actor_id, context_id=context_id,
                        epoch=epoch, operation="memory_commit", thread_id="", turn_id="",
                        delivery_request=None, memory_request=request)
                return ReviewedMemoryWritebackReceipt.from_wire(result)
            except SourceCustodyError:
                raise
            except Exception:
                raise SourceCustodyError("reviewed memory acknowledgement unavailable; no replay permitted") from None

    async def _verify(self, **scope: Any):
        principal = await verify_authenticated_source_database(self.database, self.binding)
        await verify_active_source_migration(self.database, self.binding)
        session = await self.sessions.find_one({"_id": self.authority_id}, max_time_ms=2000)
        if (type(session) is not dict or session.get("status") != "active"
                or session.get("schema") != "skeleton.source-writer-session.v2"
                or session.get("binding_sha256") != self.binding.digest
                or session.get("inventory_sha256") != source_writer_inventory_digest()
                or type(session.get("session_id")) is not str or not _HEX.fullmatch(session["session_id"])):
            raise SourceCustodyError("source writer session missing or mismatched")
        now = int(time.time())
        nonce = secrets.token_hex(32)
        challenge = {"_id": nonce, "schema": "skeleton.source-custody-challenge.v2", "authority_id": self.authority_id,
            "session_id": session["session_id"], "binding_sha256": self.binding.digest, "nonce": nonce,
            **scope, "issued_at": now, "expires_at": now + _TTL, "state": "queued"}
        await self.challenges.insert_one({**challenge, "purge_at": datetime.fromtimestamp(now + _TTL + 30, timezone.utc)})
        response = None
        for _ in range(60):
            response = await self.responses.find_one({"_id": nonce, "$expr": {"$lte": [{"$bsonSize": "$$ROOT"}, 1024 * 1024]}}, max_time_ms=1000)
            if response is not None:
                break
            await asyncio.sleep(.05)
        if type(response) is not dict or set(response) != {"_id", "payload", "signature", "purge_at"}:
            raise SourceCustodyError("live source writer response unavailable")
        payload = response["payload"]
        expected_fields = {"schema", "challenge", "inventory_sha256", "principal_sha256", "release_sha256", "protocol_version", "sequence", "context", "delivery_receipt"}
        if scope["operation"] == "memory_commit":
            expected_fields.add("memory_receipt")
        if (type(payload) is not dict or set(payload) != expected_fields
                or payload["schema"] != "skeleton.source-custody-response.v2"
                or payload["challenge"] != challenge or int(time.time()) > challenge["expires_at"]
                or payload["inventory_sha256"] != source_writer_inventory_digest()
                or payload["release_sha256"] != self.binding.release_sha256
                or payload["protocol_version"] != self.binding.protocol_version
                or type(payload["sequence"]) is not int or payload["sequence"] <= self._sequences.get(session["session_id"], 0)
                or (scope["operation"] != "context" and payload["context"] is not None)
                or (scope["operation"] != "delivery_authorize" and payload["delivery_receipt"] is not None)
                or type(payload["principal_sha256"]) is not str or not _HEX.fullmatch(payload["principal_sha256"])
                or type(response["signature"]) is not str or len(response["signature"]) != 128):
            raise SourceCustodyError("source writer response binding invalid")
        if scope["operation"] == "delivery_authorize":
            receipt = DeliveryAuthorizationReceipt.from_wire(payload["delivery_receipt"])
            if (receipt.tenant_id != scope["tenant_id"] or receipt.actor_id != scope["actor_id"]
                    or receipt.source_epoch != scope["epoch"] or receipt.binding_sha256 != self.binding.digest
                    or any(getattr(receipt, key) != value for key, value in scope["delivery_request"].items())):
                raise SourceCustodyError("signed delivery authorization binding invalid")
        if scope["operation"] == "memory_commit":
            _validate_memory_receipt(payload["memory_receipt"], request=scope["memory_request"],
                scope=scope, nonce=nonce, binding=self.binding)
        if scope["operation"] == "context":
            context = payload["context"]
            if (type(context) is not dict or set(context) != {"schema", "thread", "messages", "command", "snapshot", "source_inputs"}
                    or context["schema"] != "skeleton.signed-current-context.v2"
                    or type(context["thread"]) is not dict or context["thread"].get("tenant_id") != scope["tenant_id"]
                    or context["thread"].get("owner_id") != scope["actor_id"]
                    or (scope["thread_id"] and context["thread"].get("thread_id") != scope["thread_id"])
                    or type(context["messages"]) is not list or not 1 <= len(context["messages"]) <= 256
                    or not any(type(m) is dict and m.get("message_id") == scope["turn_id"] for m in context["messages"])
                    or type(context["command"]) is not dict or type(context["snapshot"]) is not dict
                    or context["source_inputs"] is not None and type(context["source_inputs"]) is not dict):
                raise SourceCustodyError("signed source context projection invalid")
        try:
            self._key.verify(bytes.fromhex(response["signature"]), _DOMAIN + _canonical(payload, limit=1024 * 1024))
        except (InvalidSignature, ValueError):
            raise SourceCustodyError("source writer signature invalid") from None
        current = await self.sessions.find_one({"_id": self.authority_id}, max_time_ms=2000)
        if (type(current) is not dict or {k: v for k, v in current.items() if k != "sequence"}
                != {k: v for k, v in session.items() if k != "sequence"}
                or type(current.get("sequence")) is not int or current["sequence"] < payload["sequence"]):
            raise SourceCustodyError("source writer session changed during challenge")
        await verify_active_source_migration(self.database, self.binding)
        if await verify_authenticated_source_database(self.database, self.binding) != principal:
            raise SourceCustodyError("source verifier principal changed during challenge")
        consumed = await self.challenges.update_one({"_id": nonce, "state": "claimed", "session_id": session["session_id"]}, {"$set": {"state": "consumed"}})
        if consumed.modified_count != 1:
            raise SourceCustodyError("source custody challenge replay or uncertain consumption")
        self._sequences[session["session_id"]] = payload["sequence"]
        # A process has one current source session; do not retain unbounded old
        # session metadata across operator-authorized restarts.
        self._sequences = {session["session_id"]: payload["sequence"]}
        if scope["operation"] == "attest":
            # Return only this consumed, verified challenge's original expiry.
            # Later authority checks must not infer it from their own clocks.
            if time.time() >= challenge["expires_at"]:
                raise SourceCustodyError("source custody proof expired")
            return challenge["expires_at"]
        if scope["operation"] == "memory_commit":
            return payload["memory_receipt"]
        return payload["delivery_receipt"] if scope["operation"] == "delivery_authorize" else payload["context"]


class DelegatedCanonicalMemoryWriter:
    """Read-only engine consumer of the backend's exact reviewed write owner."""
    def __init__(self, *, verifier: MongoSourceCustodyVerifier, service: Any,
                 epoch: MongoCanonicalSourceEpoch):
        start = getattr(service, "execution_start_allowed", None)
        descriptor = getattr(type(service), "execution_start_allowed", None)
        if (type(verifier) is not MongoSourceCustodyVerifier
                or type(epoch) is not MongoCanonicalSourceEpoch
                or verifier.database is not epoch._database or verifier.binding != epoch.source_binding
                or getattr(service, "require_explicit_start", None) is not True
                or not callable(descriptor) or getattr(start, "__self__", None) is not service
                or getattr(start, "__func__", None) is not descriptor
                or not callable(getattr(getattr(service, "submissions", None), "get_by_execution_id", None))
                or not callable(getattr(getattr(service, "repository", None), "get", None))):
            raise SourceCustodyError("known held execution memory delegate required")
        self.verifier, self.service, self.epoch = verifier, service, epoch
        self._start = descriptor
        self._submissions, self._repository = service.submissions, service.repository
        self._commit = type(verifier).commit_reviewed_memory

    def _owned(self, request):
        from skeleton.contracts.ai_execution import AIExecutionRequest
        start = getattr(self.service, "execution_start_allowed", None)
        if (type(request) is not AIExecutionRequest
                or getattr(self.service, "require_explicit_start", None) is not True
                or getattr(start, "__self__", None) is not self.service
                or getattr(start, "__func__", None) is not self._start
                or self.service.submissions is not self._submissions or self.service.repository is not self._repository
                or getattr(self.verifier.commit_reviewed_memory, "__func__", None) is not self._commit):
            raise SourceCustodyError("memory delegate execution authority changed")
        stored = self._submissions.get_by_execution_id(request.execution_id)
        execution = self._repository.get(request.execution_id)
        if stored is None or execution is None:
            raise SourceCustodyError("memory delegate durable execution missing")
        command = stored.command
        authority = command.delegated_authority
        intent = command.execution_request.context_policy.get("memory_write_intent")
        if (self._start(self.service, command) is not True
                or command.execution_request.as_dict() != request.as_dict()
                or execution.request.as_dict() != request.as_dict()
                or execution.terminal or execution.cancellation_requested
                or "engine:memory" not in authority.scopes or authority.expired()
                or type(intent) is not dict or intent.get("subject_id") != command.operation.actor_id
                or intent.get("content_from") != "verified_final_output"):
            raise SourceCustodyError("memory delegate scope or lifecycle denied")
        return command, (execution.version, getattr(execution, "checkpoint_version", None), command.command_digest)

    async def finalize(self, request, candidate, payload):
        from skeleton.intelligence.execution_runtime import ExecutionFinalizationBindings
        command, before = await asyncio.to_thread(self._owned, request)
        proof = self.verifier._reviewed_deliveries.pop(request.execution_id, None)
        if proof is None:
            raise SourceCustodyError("exact live reviewed output custody required")
        authorization, context_id, native_digest = proof
        tenant_id, actor_id = command.operation.tenant_id, command.operation.actor_id
        if (type(candidate) is not str or not candidate.strip()
                or (authorization.tenant_id, authorization.actor_id, context_id)
                != (tenant_id, actor_id, command.compiled_context.context_id)
                or authorization.output_sha256 != sha256(candidate.encode("utf-8")).hexdigest()):
            raise SourceCustodyError("final memory bytes differ from reviewed output")
        intent = dict(command.execution_request.context_policy["memory_write_intent"])
        wire = reviewed_memory_request({"schema": "skeleton.reviewed-memory-request.v2",
            "execution_id": request.execution_id, "operation_id": command.operation.operation_id,
            "turn_id": command.compiled_context.turn_id, "command_sha256": command.command_digest,
            "native_request_sha256": native_digest, "output": candidate,
            "output_sha256": authorization.output_sha256, "intent": intent,
            "intent_sha256": sha256(_canonical(intent, limit=_MEMORY_BYTES)).hexdigest(),
            "delivery_authorization": authorization.to_wire()})
        scope = dict(tenant_id=tenant_id, actor_id=actor_id, context_id=context_id)
        if await self.epoch.read_epoch(**scope) != authorization.source_epoch:
            raise SourceCustodyError("reviewed memory source epoch changed")
        receipt = await self.verifier.commit_reviewed_memory(**scope,
            epoch=authorization.source_epoch, request=wire)
        _, after = await asyncio.to_thread(self._owned, request)
        if (before != after or await self.epoch.read_epoch(**scope) != receipt.source_epoch_after):
            raise SourceCustodyError("memory transition or execution changed before finalization")
        return ExecutionFinalizationBindings(memory_refs=("memory:" + receipt.memory_id,))
