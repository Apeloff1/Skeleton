"""Fail-closed activation barrier for Compose-hosted native local inference.

This barrier does not initialize Mongo, migrate existing volumes, manufacture a
reviewer, or turn a standalone mongod into a replica set. It is deliberately
unusable until the operator has supplied a primary-backed canonical source
epoch, fenced owners, and an independently administered reviewer. Inference
remains unavailable on any ambiguous or stale observation.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from enum import Enum
import re
import hashlib
import json
import secrets
import threading
import time
from types import MappingProxyType
from collections.abc import Mapping
from typing import Any

from skeleton.persistence.mongo_source_epoch import (
    MongoCanonicalSourceEpoch,
    MongoSourceEpochError,
    verify_canonical_source_writer_inventory,
)
from skeleton.provider_runtime import ProviderPolicyError
from .reviewer_custody import ReviewerCustodyError, ReviewerCustodyVerifier, ReviewerTrustAnchor

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_MAX_PROBE_SECONDS = 5.0
_MAX_TOTAL_AUTHORITY_SECONDS = 10.0
_SCOPED_AUTHORITY_SECONDS = 30.0
_SCOPED_IDENTITY_DRAIN_SECONDS = 10.0


class ActivationBlocked(ProviderPolicyError):
    """Protected inference cannot establish or retain its startup authority."""


class ActivationPhase(str, Enum):
    BLOCKED = "blocked"
    VERIFYING = "verifying"
    ACTIVE = "active"
    REVOKED = "revoked"


@dataclass(frozen=True, slots=True)
class ActivationPermit:
    """Single-generation evidence, not a bearer token or reusable capability."""

    generation: int
    tenant_id: str
    actor_id: str
    context_id: str
    epoch: int
    model_digest: str
    runtime_digest: str
    tokenizer_digest: str


def _role_custody(auth: object) -> tuple[tuple[str, str], ...]:
    """Bind role rotation without granting authorization from a status probe."""
    if type(auth) is not dict or type(auth.get("authInfo")) is not dict:
        raise ActivationBlocked("Mongo role custody unavailable")
    info = auth["authInfo"]
    # Missing role inventory is not authorization custody: a proxy must not
    # erase role rotation evidence by omitting this field during attestation.
    if "authenticatedUserRoles" not in info:
        raise ActivationBlocked("Mongo role custody unavailable")
    roles = info["authenticatedUserRoles"]
    if type(roles) is not list or len(roles) > 64:
        raise ActivationBlocked("Mongo role custody malformed")
    pairs: list[tuple[str, str]] = []
    for role in roles:
        if type(role) is not dict:
            raise ActivationBlocked("Mongo role custody malformed")
        db, name = role.get("db"), role.get("role")
        if (type(db) is not str or type(name) is not str
                or not db or not name or len(db) > 128 or len(name) > 128
                or not db.isascii() or not name.isascii()
                or any(ord(ch) < 33 or ord(ch) > 126 for ch in db + name)):
            raise ActivationBlocked("Mongo role custody malformed")
        pairs.append((db, name))
    if len(set(pairs)) != len(pairs):
        raise ActivationBlocked("Mongo role custody duplicated")
    return tuple(sorted(pairs))


class MongoGuardedActivation:
    """Owner-scoped barrier with exact native artifact and Mongo epoch binding.

    A production composition root must supply the SAME Mongo database object
    used to construct the epoch and install that epoch on both canonical owners.
    A known-method inventory is checked, but external writers, replica-set
    membership and reviewer independence still require operational assurance.
    This object is not a replacement for the pre-delivery adversarial guard.
    """

    def __init__(
        self, *,
        database: Any,
        epoch: MongoCanonicalSourceEpoch,
        conversation: Any,
        memory: Any,
        backend: Any,
        reviewer: Any,
        reviewer_authority_id: str,
        reviewer_trust_anchor: ReviewerTrustAnchor,
        tenant_id: str,
        actor_id: str,
        context_id: str,
        expected_model_digest: str,
        expected_runtime_digest: str,
        expected_tokenizer_digest: str,
    ) -> None:
        from .native_transformer import NativeTransformerModel

        if type(epoch) is not MongoCanonicalSourceEpoch:
            raise ActivationBlocked("canonical Mongo epoch authority required")
        if getattr(epoch, "_database", None) is not database:
            raise ActivationBlocked("activation must use the canonical epoch database")
        if type(backend) is not NativeTransformerModel:
            raise ActivationBlocked("exact activated native transformer required")
        # A signer-only challenge callback is insufficient: the pre-delivery
        # reviewer verdict must itself use the pinned Ed25519 transport. A
        # callable that signs challenges but approves text locally is unsafe.
        from .signed_reviewer_client import SignedReviewerClient
        if type(reviewer) is not SignedReviewerClient or reviewer is backend:
            raise ActivationBlocked("signed independent reviewer client required")
        # The activation challenge and the actual pre-delivery verdict must
        # verify against one exact app-pinned key, authority and trust domain.
        # Separate anchors could let a challenge signer attest identity while
        # an unrelated verdict signer approves the generated text.
        if (type(reviewer_trust_anchor) is not ReviewerTrustAnchor
                or getattr(reviewer, "_anchor", None) != reviewer_trust_anchor):
            raise ActivationBlocked("signed reviewer verdict trust anchor mismatch")
        if (not isinstance(reviewer_authority_id, str)
                or not 1 <= len(reviewer_authority_id) <= 128
                or reviewer_authority_id != reviewer_authority_id.strip()
                or any(ord(ch) < 33 or ord(ch) > 126 for ch in reviewer_authority_id)):
            raise ActivationBlocked("reviewer authority identity invalid")
        for value in (tenant_id, actor_id, context_id):
            # Strict UTF-8 is part of the persisted Mongo scope contract.
            # Lone surrogates cannot be serialized and must fail as policy
            # denial, not escape as a UnicodeEncodeError during first run.
            if type(value) is not str or not value or value != value.strip():
                raise ActivationBlocked("activation owner scope invalid")
            try:
                encoded = value.encode("utf-8", errors="strict")
            except UnicodeError:
                raise ActivationBlocked("activation owner scope invalid") from None
            if (len(encoded) > 512
                    or any(ord(ch) < 32 or ord(ch) == 127 for ch in value)):
                raise ActivationBlocked("activation owner scope invalid")
        for value in (expected_model_digest, expected_runtime_digest, expected_tokenizer_digest):
            if type(value) is not str or _HEX64.fullmatch(value) is None:
                raise ActivationBlocked("activated artifact digest invalid")
        if not callable(getattr(database, "command", None)):
            raise ActivationBlocked("Mongo replica-set authority unavailable")
        self._database = database
        self._epoch = epoch
        self._conversation = conversation
        self._memory = memory
        self._backend = backend
        self._reviewer = reviewer
        self._reviewer_authority_id = reviewer_authority_id
        self._reviewer_trust_anchor = reviewer_trust_anchor
        try:
            self._reviewer_verifier = ReviewerCustodyVerifier(
                reviewer=reviewer, authority_id=reviewer_authority_id,
                trust_anchor=reviewer_trust_anchor,
            )
        except ReviewerCustodyError:
            raise ActivationBlocked("independent reviewer trust anchor required") from None
        self._tenant_id = tenant_id
        self._actor_id = actor_id
        self._context_id = context_id
        self._identity = (
            expected_model_digest, expected_runtime_digest, expected_tokenizer_digest,
        )
        self._phase = ActivationPhase.BLOCKED
        self._generation = 0
        self._epoch_at_activation: int | None = None
        self._auth_at_activation: tuple[tuple[tuple[str, str], ...], tuple[tuple[str, str], ...]] | None = None
        self._lock = asyncio.Lock()

    @property
    def phase(self) -> ActivationPhase:
        return self._phase

    def _verify_reviewer_binding(self) -> None:
        # A mutable client reconfigured after startup must not switch verdict
        # verification to a different signer while activation challenges
        # continue to be verified against the original pinned public key.
        if (getattr(self._reviewer, "_anchor", None)
                != self._reviewer_trust_anchor):
            raise ActivationBlocked("reviewer trust anchor changed during activation")

    def _verify_backend(self) -> None:
        try:
            backend = self._backend
            backend.assert_identity()
            tokenizer = backend.runtime.tokenizer
            tokenizer.assert_unchanged()
            current = (backend.model_digest, backend.runtime_digest, tokenizer.digest)
            if current != self._identity:
                raise ActivationBlocked("activated model or tokenizer changed")
        except ActivationBlocked:
            raise
        except Exception:
            raise ActivationBlocked("native model/tokenizer identity unavailable") from None

    async def _probe(self) -> tuple[int, tuple[tuple[tuple[str, str], ...], tuple[tuple[str, str], ...]]]:
        try:
            async with asyncio.timeout(_MAX_TOTAL_AUTHORITY_SECONDS):
                return await self._probe_bounded()
        except TimeoutError:
            raise ActivationBlocked("guarded activation authority timed out") from None

    async def _probe_bounded(self) -> tuple[int, tuple[tuple[tuple[str, str], ...], tuple[tuple[str, str], ...]]]:
        try:
            async with asyncio.timeout(_MAX_PROBE_SECONDS):
                hello = await self._database.command("hello")
            if (type(hello) is not dict
                    or type(hello.get("setName")) is not str
                    or not hello["setName"]
                    or hello.get("isWritablePrimary") is not True):
                raise ActivationBlocked("linearizable Mongo replica-set primary required")
            topology_fields = ("setName", "me", "primary", "electionId", "setVersion")
            # Never compare attacker-controlled BSON objects with custom equality.
            # Mongo hello topology identifiers have a narrow primitive contract;
            # ObjectId election identifiers are permitted, but arbitrary Python
            # equality hooks must not decide whether an election occurred.
            def topology_identity(observation: dict) -> tuple:
                from bson.objectid import ObjectId
                values = []
                for field in topology_fields:
                    value = observation.get(field)
                    allowed = (str, type(None)) if field in ("setName", "me", "primary") else (int, type(None))
                    if field == "electionId":
                        allowed = (ObjectId, type(None))
                    if type(value) not in allowed:
                        raise ActivationBlocked("Mongo topology identity malformed")
                    if type(value) is str and (not value or len(value) > 512 or not value.isascii()
                            or any(ord(ch) < 33 or ord(ch) > 126 for ch in value)):
                        raise ActivationBlocked("Mongo topology identity malformed")
                    if type(value) is int and not 0 <= value <= 2147483647:
                        raise ActivationBlocked("Mongo topology identity malformed")
                    values.append(value)
                return tuple(values)
            initial_topology = topology_identity(hello)
            # A replica-set primary can be reachable with authentication
            # disabled. A linearizable epoch on an unauthenticated server
            # cannot establish trusted custody for protected local inference.
            # Inspect the actual connection; never accept an environment
            # flag, client-supplied username or successful ping as identity.
            async with asyncio.timeout(_MAX_PROBE_SECONDS):
                auth = await self._database.command("connectionStatus")
            users = (
                auth.get("authInfo", {}).get("authenticatedUsers")
                if type(auth) is dict and type(auth.get("authInfo")) is dict
                else None
            )
            if (type(users) is not list or not users
                    or any(
                        type(user) is not dict
                        or type(user.get("user")) is not str or not user["user"]
                        or type(user.get("db")) is not str or not user["db"]
                        for user in users
                    )):
                raise ActivationBlocked("authenticated canonical Mongo session required")
            # Duplicate principals and unbounded identity material cannot
            # establish a unique, bounded authenticated authority snapshot.
            # Reject rather than silently normalizing duplicates by sorting.
            if (len(users) > 16 or any(
                    len(user["user"]) > 128 or len(user["db"]) > 128
                    or any(ord(ch) < 33 or ord(ch) > 126
                           for ch in user["user"] + user["db"])
                    for user in users)):
                raise ActivationBlocked("Mongo authenticated principal invalid")
            if len({(user["db"], user["user"]) for user in users}) != len(users):
                raise ActivationBlocked("Mongo authenticated principal duplicated")
            # Pin the exact authenticated Mongo principal set across the
            # entire activation generation. A silent credential or identity
            # swap must require explicit operator reactivation, even if the
            # epoch happens to have the same numeric value.
            auth_identity = tuple(sorted((user["db"], user["user"]) for user in users))
            role_identity = _role_custody(auth)
            # The backend and engine may use different logical databases on
            # the same Mongo server. A seqlock in one database does not fence
            # canonical writes in another database or another client.
            db_name = getattr(self._database, "name", None)
            db_client = getattr(self._database, "client", None)
            if type(db_name) is not str or not db_name or db_client is None:
                raise ActivationBlocked("canonical Mongo database identity missing")
            collections = (
                getattr(self._epoch, "_collection", None),
                getattr(self._epoch, "_reader", None),
                getattr(self._conversation, "threads", None),
                getattr(self._conversation, "messages", None),
                getattr(self._memory, "records", None),
                getattr(self._memory, "idempotency", None),
                getattr(self._memory, "revisions", None),
                getattr(self._memory, "projection_outbox", None),
            )
            for collection in collections:
                owner = getattr(collection, "database", None)
                if (getattr(owner, "name", None) != db_name
                        or getattr(owner, "client", None) is not db_client):
                    raise ActivationBlocked("canonical source database ownership mismatch")
            verify_canonical_source_writer_inventory(
                conversation=self._conversation, memory=self._memory, epoch=self._epoch,
            )
            self._verify_backend()
            self._verify_reviewer_binding()
            first_epoch = await self._epoch.read_epoch(
                tenant_id=self._tenant_id,
                actor_id=self._actor_id,
                context_id=self._context_id,
            )
            await self._reviewer_verifier.verify(
                tenant_id=self._tenant_id, actor_id=self._actor_id,
                context_id=self._context_id, epoch=first_epoch,
                model_digest=self._identity[0],
                runtime_digest=self._identity[1],
                tokenizer_digest=self._identity[2],
            )
            self._verify_reviewer_binding()
            # The reviewer round trip is an await boundary: the Mongo primary
            # or authenticated connection identity could rotate while a
            # signature is in flight. A matching epoch alone is insufficient.
            async with asyncio.timeout(_MAX_PROBE_SECONDS):
                final_hello = await self._database.command("hello")
                final_auth = await self._database.command("connectionStatus")
            if (type(final_hello) is not dict
                    or final_hello.get("isWritablePrimary") is not True
                    or topology_identity(final_hello)
                    != initial_topology):
                raise ActivationBlocked("Mongo primary changed during reviewer attestation")
            final_users = (
                final_auth.get("authInfo", {}).get("authenticatedUsers")
                if type(final_auth) is dict
                and type(final_auth.get("authInfo")) is dict else None
            )
            if (type(final_users) is not list or not final_users
                    or any(type(user) is not dict
                           or type(user.get("user")) is not str or not user["user"]
                           or type(user.get("db")) is not str or not user["db"]
                           for user in final_users)
                    or len(final_users) > 16
                    or any(len(user["user"]) > 128 or len(user["db"]) > 128
                           or any(ord(ch) < 33 or ord(ch) > 126
                                  for ch in user["user"] + user["db"])
                           for user in final_users)
                    or len({(user["db"], user["user"]) for user in final_users}) != len(final_users)
                    or tuple(sorted((user["db"], user["user"]) for user in final_users))
                    != auth_identity or _role_custody(final_auth) != role_identity):
                raise ActivationBlocked("Mongo principal changed during reviewer attestation")
            # A canonical writer may enter WRITING while the reviewer signs.
            # A second linearizable read is required after that await.
            final_epoch = await self._epoch.read_epoch(
                tenant_id=self._tenant_id,
                actor_id=self._actor_id,
                context_id=self._context_id,
            )
            if final_epoch != first_epoch:
                raise ActivationBlocked("canonical source changed during reviewer attestation")
            # The final linearizable read is another await boundary. A primary
            # election or authenticated principal rotation during that read
            # must not turn a previously verified reviewer proof into a permit.
            async with asyncio.timeout(_MAX_PROBE_SECONDS):
                post_epoch_hello = await self._database.command("hello")
                post_epoch_auth = await self._database.command("connectionStatus")
            if (type(post_epoch_hello) is not dict
                    or post_epoch_hello.get("isWritablePrimary") is not True
                    or topology_identity(post_epoch_hello)
                    != initial_topology):
                raise ActivationBlocked("Mongo primary changed during final epoch read")
            post_users = (
                post_epoch_auth.get("authInfo", {}).get("authenticatedUsers")
                if type(post_epoch_auth) is dict
                and type(post_epoch_auth.get("authInfo")) is dict else None
            )
            if (type(post_users) is not list or not post_users
                    or any(type(user) is not dict
                           or type(user.get("user")) is not str or not user["user"]
                           or type(user.get("db")) is not str or not user["db"]
                           for user in post_users)
                    or len(post_users) > 16
                    or any(len(user["user"]) > 128 or len(user["db"]) > 128
                           or any(ord(ch) < 33 or ord(ch) > 126
                                  for ch in user["user"] + user["db"])
                           for user in post_users)
                    or len({(user["db"], user["user"]) for user in post_users}) != len(post_users)
                    or tuple(sorted((user["db"], user["user"]) for user in post_users))
                    != auth_identity or _role_custody(post_epoch_auth) != role_identity):
                raise ActivationBlocked("Mongo principal changed during final epoch read")
            # The final Mongo authority observations await I/O. Re-check the
            # independent verdict trust anchor at the last permit boundary:
            # a mutable reviewer transport must not rotate its verifier while
            # the epoch and primary are being revalidated.
            self._verify_reviewer_binding()
            self._verify_backend()
            return final_epoch, (auth_identity, role_identity)
        except ActivationBlocked:
            raise
        except ReviewerCustodyError:
            raise ActivationBlocked("independent reviewer custody unavailable") from None
        except (MongoSourceEpochError, TimeoutError):
            raise ActivationBlocked("canonical source epoch unavailable") from None
        except Exception:
            raise ActivationBlocked("protected activation authority unavailable") from None

    async def activate(self) -> ActivationPermit:
        """Explicit startup; never provisions an epoch or performs migration."""
        async with self._lock:
            if self._phase is ActivationPhase.REVOKED:
                raise ActivationBlocked("revoked activation cannot restart in place")
            self._phase = ActivationPhase.VERIFYING
            self._generation += 1
            generation = self._generation
            try:
                epoch, auth_identity = await self._probe()
            except BaseException:
                self._phase = ActivationPhase.BLOCKED
                self._epoch_at_activation = None
                self._auth_at_activation = None
                raise
            self._epoch_at_activation = epoch
            self._auth_at_activation = auth_identity
            self._phase = ActivationPhase.ACTIVE
            return ActivationPermit(
                generation, self._tenant_id, self._actor_id, self._context_id,
                epoch, *self._identity,
            )

    async def assert_active(self, permit: ActivationPermit | None = None) -> ActivationPermit:
        """Revalidate before dispatch AND after generation, including revocations.

        A stable epoch change also blocks inference: even a legitimate writer
        changes the canonical source and needs a fresh explicit activation.
        """
        async with self._lock:
            if self._phase is not ActivationPhase.ACTIVE:
                raise ActivationBlocked("guarded local inference is not activated")
            generation = self._generation
            epoch_at_activation = self._epoch_at_activation
            auth_at_activation = self._auth_at_activation
            expected = ActivationPermit(
                generation, self._tenant_id, self._actor_id, self._context_id,
                epoch_at_activation, *self._identity,
            )
            if permit is not None and (type(permit) is not ActivationPermit or permit != expected):
                raise ActivationBlocked("activation permit is stale or mismatched")
        try:
            epoch, auth_identity = await self._probe()
        except BaseException:
            async with self._lock:
                # A failed or cancelled probe belongs only to its captured
                # generation. Another task may have already blocked and
                # explicitly reactivated a newer generation while this probe
                # was awaiting Mongo or the independent reviewer.
                if (self._phase is ActivationPhase.ACTIVE
                        and self._generation == generation):
                    self._phase = ActivationPhase.BLOCKED
                    self._generation += 1
                    self._epoch_at_activation = None
                    self._auth_at_activation = None
            raise
        async with self._lock:
            if (self._phase is not ActivationPhase.ACTIVE
                    or self._generation != generation
                    or self._epoch_at_activation != epoch
                    or epoch != epoch_at_activation
                    or auth_identity != auth_at_activation):
                # A concurrent operator revocation is terminal, not a
                # recoverable BLOCKED state that activate() may later reset.
                if (self._phase is ActivationPhase.ACTIVE
                        and self._generation == generation):
                    self._phase = ActivationPhase.BLOCKED
                    self._generation += 1
                    self._epoch_at_activation = None
                    self._auth_at_activation = None
                raise ActivationBlocked("canonical authority changed during inference")
            return expected

    async def revoke(self) -> None:
        """Local irrevocable hold. Global revocation needs an audited Mongo write."""
        async with self._lock:
            self._phase = ActivationPhase.REVOKED
            self._generation += 1
            self._epoch_at_activation = None
            self._auth_at_activation = None


@dataclass(slots=True)
class _ExecutionActivation:
    metadata: Mapping
    permit: ActivationPermit
    parent_generation: int
    generation_id: str
    owner_task: asyncio.Task
    active: bool = True


class _ScopedNativeIdentityWorker:
    """One owned physical check; cancellation never releases its capacity."""

    def __init__(self, check):
        # Gate construction may run in the already owned native-start thread.
        # Bind no event loop and start no worker until the first async check.
        self._check = check
        self._capacity = asyncio.Lock()
        self._waiters = 0
        self._active = None
        self._thread = None
        self._closed = False

    async def run(self):
        if self._closed or self._waiters >= 8:
            raise ActivationBlocked("native identity check capacity unavailable")
        self._waiters += 1
        try:
            await self._capacity.acquire()
        finally:
            self._waiters -= 1
        if self._closed:
            self._capacity.release()
            raise ActivationBlocked("native identity worker is closed")
        failures = []

        def check():
            try:
                self._check()
            except BaseException as error:
                failures.append(error)

        thread = threading.Thread(target=check, name="guarded-native-identity", daemon=False)
        self._thread = thread
        try:
            thread.start()
        except BaseException:
            self._thread = None
            self._capacity.release()
            raise
        self._active = asyncio.create_task(self._retire(thread), name="guarded-native-identity-drain")
        # The owned retirement task, rather than this waiter, releases capacity.
        # Even repeated timeout/cancellation leaves it attached to the thread.
        await asyncio.shield(self._active)
        if failures:
            raise failures[0]

    async def _retire(self, thread):
        while thread.is_alive():
            try:
                await asyncio.sleep(.005)
            except asyncio.CancelledError:
                continue
        thread.join(timeout=0)
        self._thread = None
        self._active = None
        self._capacity.release()

    async def close(self):
        self._closed = True
        active = self._active
        deadline = time.monotonic() + _SCOPED_IDENTITY_DRAIN_SECONDS
        cancelled = None
        while active is not None and not active.done():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ActivationBlocked("native identity worker drainage unproven")
            try:
                async with asyncio.timeout(remaining):
                    await asyncio.shield(active)
            except asyncio.CancelledError as error:
                cancelled = error
            except TimeoutError:
                raise ActivationBlocked("native identity worker drainage unproven") from None
        if active is not None:
            active.result()
        if self._thread is not None:
            raise ActivationBlocked("native identity physical retirement unproven")
        if cancelled is not None:
            raise cancelled


class ExecutionScopedMongoGuardedActivation(MongoGuardedActivation):
    """Deployment custody with fresh, task-owned authority for each execution.

    The startup actor establishes live deployment custody only. Every actual
    request uses its durable actor/context and current epoch; a previous turn's
    acknowledged write does not invalidate the next turn's fresh admission.
    """

    def __init__(self, *, database, epoch, backend, reviewer,
                 reviewer_authority_id, reviewer_trust_anchor,
                 source_binding, source_verifier, tenant_id, actor_id, context_id,
                 expected_model_digest, expected_runtime_digest, expected_tokenizer_digest,
                 policy_version, policy_sha256):
        from .resident_guarded_gguf import ResidentGuardedGGUF
        from .signed_reviewer_client import SignedReviewerClient
        from skeleton.persistence.source_writer_custody import SourceDeploymentBinding, MongoSourceCustodyVerifier
        if (type(source_binding) is not SourceDeploymentBinding
                or type(source_verifier) is not MongoSourceCustodyVerifier
                or type(epoch) is not MongoCanonicalSourceEpoch
                or epoch._database is not database or epoch.source_binding != source_binding
                or source_verifier.binding != source_binding
                or source_verifier.database.name != database.name
                or source_verifier.database.client is not database.client
                or database.name != source_binding.epoch_database):
            raise ActivationBlocked("exact declared source deployment and live verifier required")
        if type(backend) is not ResidentGuardedGGUF:
            raise ActivationBlocked("exact resident native backend required")
        if (type(reviewer) is not SignedReviewerClient
                or type(reviewer_trust_anchor) is not ReviewerTrustAnchor
                or reviewer._anchor != reviewer_trust_anchor
                or reviewer_authority_id != reviewer_trust_anchor.authority_id
                or reviewer.protocol_version != 2
                or reviewer.review_policy_sha256 is None
                or reviewer.review_policy_sha256 != reviewer_trust_anchor.review_policy_sha256):
            raise ActivationBlocked("exact independently pinned bound reviewer required")
        for value in (expected_model_digest, expected_runtime_digest, expected_tokenizer_digest, policy_sha256):
            if type(value) is not str or _HEX64.fullmatch(value) is None:
                raise ActivationBlocked("independently pinned activation digest required")
        if type(policy_version) is not int or not 1 <= policy_version <= 2**63-1:
            raise ActivationBlocked("bounded instruction policy version required")
        self._validate_scope(tenant_id, actor_id, context_id)
        self._database,self._epoch,self._backend=database,epoch,backend
        self._reviewer,self._reviewer_authority_id=reviewer,reviewer_authority_id
        self._reviewer_trust_anchor=reviewer_trust_anchor
        self._reviewer_verifier=ReviewerCustodyVerifier(reviewer=reviewer,
            authority_id=reviewer_authority_id,trust_anchor=reviewer_trust_anchor)
        self._source_binding,self._source_verifier=source_binding,source_verifier
        from cryptography.hazmat.primitives import serialization
        self._source_public_key=source_verifier._key.public_bytes(
            serialization.Encoding.Raw,serialization.PublicFormat.Raw)
        self._tenant_id,self._actor_id,self._context_id=tenant_id,actor_id,context_id
        self._identity=(expected_model_digest,expected_runtime_digest,expected_tokenizer_digest)
        self._session_digest=backend.session_custody_digest
        self._policy_version,self._policy_sha256=policy_version,policy_sha256
        self._phase=ActivationPhase.BLOCKED;self._generation=0;self._next_execution=0
        self._lock=asyncio.Lock();self._parent_custody=None;self._scope_resolver=None
        self._execution=ContextVar("skeleton.guarded.mongo_execution",default=None)
        self._identity_worker = _ScopedNativeIdentityWorker(self._verify_backend)
        self._verify_backend()

    @staticmethod
    def _validate_scope(tenant,actor,context):
        try:
            MongoCanonicalSourceEpoch._key(tenant,actor)
            MongoCanonicalSourceEpoch._key(tenant,context)
        except Exception:raise ActivationBlocked("bounded canonical activation scope required") from None

    def _verify_backend(self):
        try:
            custody = self._backend.session_custody_digest  # Performs the full current identity check.
            if ((self._backend.model_digest,self._backend.runtime_digest,self._backend.tokenizer_digest)
                    != self._identity or custody != self._session_digest):
                raise ActivationBlocked("activated native artifacts or session changed")
        except ActivationBlocked:raise
        except Exception:raise ActivationBlocked("native artifact/session custody unavailable") from None

    async def _verify_backend_owned(self):
        worker = self._identity_worker
        if (type(worker) is not _ScopedNativeIdentityWorker
                or getattr(worker._check, "__self__", None) is not self
                or getattr(worker._check, "__func__", None) is not type(self)._verify_backend):
            raise ActivationBlocked("exact owned native identity worker required")
        await worker.run()

    @property
    def source_binding(self):return self._source_binding

    @property
    def source_identity(self):
        if self._phase is not ActivationPhase.ACTIVE or self._parent_custody is None:
            raise ActivationBlocked("source deployment is not activated")
        return MappingProxyType({"binding_sha256":self._source_binding.digest,
            "writer_session_id":self._parent_custody[2],
            "deployment_generation":self._source_binding.generation})

    def set_scope_resolver(self,resolver):
        if self._scope_resolver is not None or not callable(resolver) or self._next_execution:
            raise ActivationBlocked("durable execution scope resolver is one-time startup state")
        self._scope_resolver=resolver

    async def resolve_execution_scope(self,**metadata):
        if self._scope_resolver is None:
            raise ActivationBlocked("durable execution scope resolver unavailable")
        try:
            async with asyncio.timeout(_MAX_TOTAL_AUTHORITY_SECONDS):
                return await self._scope_resolver(**metadata)
        except Exception:raise ActivationBlocked("durable execution scope unavailable") from None

    @staticmethod
    def _topology(hello,binding):
        from bson.objectid import ObjectId
        if (type(hello) is not dict or hello.get("setName") != binding.replica_set
                or hello.get("isWritablePrimary") is not True):
            raise ActivationBlocked("declared Mongo replica-set primary required")
        result=[]
        for name in ("setName","me","primary","electionId","setVersion"):
            value=hello.get(name)
            allowed=(ObjectId,type(None)) if name=="electionId" else ((int,type(None)) if name=="setVersion" else (str,type(None)))
            if type(value) not in allowed or (type(value) is int and not 0<=value<=2147483647):
                raise ActivationBlocked("Mongo topology identity malformed")
            if type(value) is str and (not value or len(value)>512 or not value.isascii()
                    or any(ord(c)<33 or ord(c)>126 for c in value)):
                raise ActivationBlocked("Mongo topology identity malformed")
            result.append(value)
        return tuple(result)

    async def _probe_scope(self,scope):
        from skeleton.persistence.source_writer_custody import (
            verify_authenticated_source_database,verify_active_source_migration,source_writer_inventory_digest,
        )
        from cryptography.hazmat.primitives import serialization
        deadline = time.monotonic() + _SCOPED_AUTHORITY_SECONDS
        try:
            async with asyncio.timeout_at(deadline):
                binding=self._source_binding;verifier=self._source_verifier
                if (verifier.binding != binding or self._epoch.source_binding != binding
                        or verifier._key.public_bytes(serialization.Encoding.Raw,
                            serialization.PublicFormat.Raw) != self._source_public_key):
                    raise ActivationBlocked("source verifier identity changed")
                await self._verify_backend_owned();self._verify_reviewer_binding()
                first_topology=self._topology(await self._database.command("hello"),binding)
                principal=await verify_authenticated_source_database(self._database,binding)
                await verify_active_source_migration(self._database,binding)
                first_session=await verifier.sessions.find_one({"_id":verifier.authority_id},max_time_ms=2000)
                def writer_session(row):
                    if (type(row) is not dict or row.get("status")!="active"
                            or row.get("binding_sha256")!=binding.digest
                            or row.get("inventory_sha256")!=source_writer_inventory_digest()
                            or type(row.get("session_id")) is not str or _HEX64.fullmatch(row["session_id"]) is None):
                        raise ActivationBlocked("live inventoried source writer required")
                    return row["session_id"]
                session_id=writer_session(first_session)
                epoch=await self._epoch.read_epoch(**scope)
                await verifier.verify(**scope,epoch=epoch)
                reviewer_started = time.time()
                reviewer_expires = int(reviewer_started) + 30
                reviewer_observed_expiry = await self._reviewer_verifier.verify(**scope,epoch=epoch,
                    model_digest=self._identity[0],runtime_digest=self._identity[1],tokenizer_digest=self._identity[2])
                if type(reviewer_observed_expiry) is not int or not 1 <= reviewer_observed_expiry < 2**63:
                    raise ActivationBlocked("verified reviewer proof expiry unavailable")
                self._verify_reviewer_binding()
                await self._verify_backend_owned()
                source_started = time.time()
                source_expires = int(source_started) + 10
                source_observed_expiry = await verifier.verify(**scope,epoch=epoch)
                if type(source_observed_expiry) is not int or not 1 <= source_observed_expiry < 2**63:
                    raise ActivationBlocked("verified source proof expiry unavailable")
                if await self._epoch.read_epoch(**scope)!=epoch:
                    raise ActivationBlocked("canonical source changed during activation")
                if (await verify_authenticated_source_database(self._database,binding)!=principal
                        or self._topology(await self._database.command("hello"),binding)!=first_topology
                        or writer_session(await verifier.sessions.find_one({"_id":verifier.authority_id},max_time_ms=2000))!=session_id):
                    raise ActivationBlocked("source principal, primary or writer session changed")
                self._verify_reviewer_binding()
                self._backend.assert_live_session(self._session_digest)
                if (self._backend.model_digest,self._backend.runtime_digest,self._backend.tokenizer_digest) != self._identity:
                    raise ActivationBlocked("native artifact pins changed before publication")
                instant = time.time()
                if (time.monotonic() >= deadline or instant < reviewer_started or instant < source_started
                        or instant >= reviewer_expires or instant >= source_expires
                        or instant >= reviewer_observed_expiry or instant >= source_observed_expiry):
                    raise ActivationBlocked("scoped authority proof expired before publication")
                return epoch,(principal,first_topology,session_id,binding.digest)
        except ActivationBlocked:raise
        except Exception:raise ActivationBlocked("live scoped activation authority unavailable") from None

    async def activate(self):
        async with self._lock:
            if self._phase is ActivationPhase.REVOKED:
                raise ActivationBlocked("revoked deployment cannot reactivate in place")
            self._phase=ActivationPhase.VERIFYING;self._generation+=1
            try:
                epoch,custody=await self._probe_scope(dict(tenant_id=self._tenant_id,
                    actor_id=self._actor_id,context_id=self._context_id))
            except BaseException:
                self._phase=ActivationPhase.BLOCKED;self._parent_custody=None;raise
            self._parent_custody=custody;self._phase=ActivationPhase.ACTIVE
            return ActivationPermit(self._generation,self._tenant_id,self._actor_id,
                self._context_id,epoch,*self._identity)

    def _active_execution(self,*,allow_worker=False):
        record=self._execution.get()
        try:task=asyncio.current_task()
        except RuntimeError:task=None
        if (type(record) is not _ExecutionActivation or not record.active
                or record.owner_task.done() or (task is None and not allow_worker)
                or (task is not None and task is not record.owner_task)
                or self._phase is not ActivationPhase.ACTIVE
                or record.parent_generation!=self._generation):
            raise ActivationBlocked("task-owned execution activation required")
        return record

    @asynccontextmanager
    async def execution_scope(self,metadata):
        if self._execution.get() is not None:
            raise ActivationBlocked("nested or inherited execution activation denied")
        if not isinstance(metadata,Mapping) or set(metadata)!={"execution_id","tenant_id","actor_id","context_id","request_digest"}:
            raise ActivationBlocked("closed durable execution scope required")
        values=dict(metadata);self._validate_scope(values["tenant_id"],values["actor_id"],values["context_id"])
        if (type(values["execution_id"]) is not str or not 1<=len(values["execution_id"])<=128
                or not values["execution_id"].isascii() or any(ord(c)<33 or ord(c)>126 for c in values["execution_id"])
                or type(values["request_digest"]) is not str or _HEX64.fullmatch(values["request_digest"]) is None):
            raise ActivationBlocked("durable execution identity invalid")
        async with self._lock:
            if self._phase is not ActivationPhase.ACTIVE:raise ActivationBlocked("deployment is not active")
            generation=self._generation;self._next_execution+=1;sequence=self._next_execution
        scope={key:values[key] for key in ("tenant_id","actor_id","context_id")}
        epoch,custody=await self._probe_scope(scope)
        if self._phase is not ActivationPhase.ACTIVE or self._generation!=generation or custody!=self._parent_custody:
            raise ActivationBlocked("deployment custody changed before execution")
        permit=ActivationPermit(sequence,values["tenant_id"],values["actor_id"],values["context_id"],epoch,*self._identity)
        record=_ExecutionActivation(MappingProxyType(values),permit,generation,secrets.token_hex(24),asyncio.current_task())
        token=self._execution.set(record)
        try:yield permit
        finally:record.active=False;self._execution.reset(token)

    async def assert_active(self,permit=None):
        record=self._active_execution()
        if permit is not None and (type(permit) is not ActivationPermit or permit!=record.permit):
            raise ActivationBlocked("execution permit is stale or mismatched")
        scope={key:record.metadata[key] for key in ("tenant_id","actor_id","context_id")}
        epoch,custody=await self._probe_scope(scope)
        self._active_execution()
        if epoch!=record.permit.epoch or custody!=self._parent_custody:
            record.active=False
            raise ActivationBlocked("execution source or deployment changed")
        return record.permit

    def review_authority(self,request,snapshot):
        from skeleton.context.review_envelope import ReviewAuthority
        record=self._active_execution(allow_worker=True);self._verify_backend();self._verify_reviewer_binding()
        if (request.digest!=record.metadata["request_digest"]
                or snapshot.tenant_id!=record.metadata["tenant_id"]
                or snapshot.context_id!=record.metadata["context_id"] or snapshot.policy_sha256!=self._policy_sha256):
            raise ActivationBlocked("review authority differs from durable execution")
        pins=self._backend.artifact_pins();session=self._backend.execution_session_custody()
        session.update(source_writer_session=self._parent_custody[2],deployment_generation=self._source_binding.generation)
        return ReviewAuthority.from_dict({"generation_id":record.generation_id,
            "request_id":record.metadata["execution_id"],"trusted_scope":{
                key:record.metadata[key] for key in ("tenant_id","actor_id","context_id")},
            "policy_version":self._policy_version,"policy_sha256":self._policy_sha256,
            "source_epoch":record.permit.epoch,"model_artifact_pins":{"model_sha256":self._identity[0]},
            "runtime_artifact_pins":{"runtime_sha256":self._identity[1],"server_sha256":pins["server_sha256"],
                "libraries_sha256":hashlib.sha256(json.dumps(pins["runtime_libraries"],sort_keys=True,separators=(",",":")).encode()).hexdigest()},
            "tokenizer_profile_pins":{"tokenizer_sha256":self._identity[2],
                "renderer_sha256":hashlib.sha256(pins["renderer"].encode()).hexdigest()},
            "execution_session_custody":session})

    async def authorize_delivery(self, permit, *, request, result, receipt):
        """Order exact reviewed output against the backend's actor revocation."""
        from dataclasses import asdict
        from skeleton.context.pre_delivery_guard import PreDeliveryReceipt
        from skeleton.persistence.mongo_source_epoch import DeliveryAuthorizationReceipt
        record = self._active_execution()
        if (type(permit) is not ActivationPermit or permit != record.permit
                or type(receipt) is not PreDeliveryReceipt
                or request.digest != record.metadata["request_digest"]
                or receipt.request_digest != request.digest
                or receipt.review_generation_id != record.generation_id
                or receipt.review_policy_sha256 != self._reviewer_trust_anchor.review_policy_sha256
                or receipt.reviewer_id != self._reviewer_trust_anchor.authority_id
                or type(result.text) is not str
                or receipt.response_sha256 != hashlib.sha256(result.text.encode("utf-8")).hexdigest()
                or any(type(value) is not str or _HEX64.fullmatch(value) is None
                       for value in (receipt.preflight_binding_sha256, receipt.postflight_binding_sha256))
                or receipt.preflight_binding_sha256 == receipt.postflight_binding_sha256):
            raise ActivationBlocked("delivery does not bind the reviewed execution")
        request_identity = {**dict(record.metadata), "source_binding_sha256": self._source_binding.digest}
        canonical = lambda value: json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii")
        request_hash = hashlib.sha256(b"skeleton.execution-delivery-request.v2\0" + canonical(request_identity)).hexdigest()
        review_hash = hashlib.sha256(b"skeleton.execution-delivery-review.v2\0" + canonical(asdict(receipt))).hexdigest()
        authorized = await self._source_verifier.authorize_delivery(
            tenant_id=record.metadata["tenant_id"], actor_id=record.metadata["actor_id"],
            context_id=record.metadata["context_id"], epoch=permit.epoch,
            request_sha256=request_hash, output_sha256=receipt.response_sha256,
            reviewer_generation_sha256=review_hash,
            execution_id=record.metadata["execution_id"], native_request_sha256=request.digest,
        )
        self._active_execution()
        if (type(authorized) is not DeliveryAuthorizationReceipt
                or authorized.binding_sha256 != self._source_binding.digest
                or authorized.source_epoch != permit.epoch
                or authorized.request_sha256 != request_hash
                or authorized.output_sha256 != receipt.response_sha256
                or authorized.reviewer_generation_sha256 != review_hash
                or (authorized.tenant_id, authorized.actor_id)
                   != (record.metadata["tenant_id"], record.metadata["actor_id"])):
            raise ActivationBlocked("backend delivery authorization does not match output")
        await self.assert_active(permit)
        return authorized

    async def revoke(self):
        async with self._lock:
            self._phase=ActivationPhase.REVOKED;self._generation+=1;self._parent_custody=None
            await self._identity_worker.close()


async def compose_mongo_guarded_native_adapter(
    runtime: Any, *,
    database: Any,
    epoch: MongoCanonicalSourceEpoch,
    conversation: Any,
    memory: Any,
    snapshots: Any,
    reviewer: Any,
    reviewer_authority_id: str,
    reviewer_trust_anchor: ReviewerTrustAnchor,
    tenant_id: str,
    actor_id: str,
    context_id: str,
    operator_model_digest: str,
    operator_runtime_digest: str,
    operator_tokenizer_digest: str,
    model_id: str = "skeleton-native-transformer",
    cache_size: int = 128,
    default_seed: int = 0,
    max_concurrency: int = 1,
    max_queue_size: int = 256,
    max_batch_size: int = 256,
):
    """Build an activated, guarded native adapter; never create an unguarded one.

    This is a trusted application composition entrypoint, NOT a client-facing
    API. The caller must already have provisioned Mongo replica-set custody,
    independently reviewed writer coverage and a trusted reviewer. The factory
    refuses to provision epochs, modify Compose or silently select a model.
    """
    from .native_transformer import NativeTransformerModel
    from .native_guard_binding import native_transformer_guard_components
    from .guarded_composition import compose_protected_local_adapter
    from .local import LocalInferenceEngine

    backend = NativeTransformerModel(runtime, model_id=model_id)
    gate = MongoGuardedActivation(
        database=database, epoch=epoch, conversation=conversation, memory=memory,
        backend=backend, reviewer=reviewer,
        reviewer_authority_id=reviewer_authority_id,
        reviewer_trust_anchor=reviewer_trust_anchor,
        tenant_id=tenant_id, actor_id=actor_id, context_id=context_id,
        # Operator pins MUST originate from a trusted, independently reviewed
        # activation manifest. Using backend-derived digests as the expected
        # values is a self-attestation that silently accepts swapped weights
        # or a different tokenizer after restart.
        expected_model_digest=operator_model_digest,
        expected_runtime_digest=operator_runtime_digest,
        expected_tokenizer_digest=operator_tokenizer_digest,
    )
    await gate.activate()
    try:
        components = native_transformer_guard_components(
            backend, snapshots=snapshots, reviewer=reviewer,
        )
        engine = LocalInferenceEngine(
            backend, cache_size=cache_size, max_concurrency=max_concurrency,
            max_queue_size=max_queue_size, max_batch_size=max_batch_size,
            require_guarded_context=True,
        )
        return compose_protected_local_adapter(
            engine, components=components, default_seed=default_seed,
            activation_gate=gate,
            artifact_status={
                "kind": "native_transformer",
                "model_digest": backend.model_digest,
                "runtime_digest": backend.runtime_digest,
                "tokenizer_digest": backend.runtime.tokenizer.digest,
                "architecture_digest": runtime.architecture.digest,
                "device": runtime.device.to_dict(),
                "generation_limits": backend.generation_limits(),
            },
        )
    except BaseException:
        # An incomplete composition must not leave a live activation.
        await gate.revoke()
        raise

__all__ = [
    "ActivationBlocked", "ActivationPhase", "ActivationPermit", "MongoGuardedActivation",
    "ExecutionScopedMongoGuardedActivation",
    "compose_mongo_guarded_native_adapter",
]
