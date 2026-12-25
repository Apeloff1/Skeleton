"""Owner-backed, fail-closed source reloading for guarded local inference.

The bound conversation ID is supplied by trusted application dispatch, NOT
the provider request. It is never inferred from a compiled handoff. This
loader reads the existing MongoConversationAuthority's current active lineage
and MongoMemoryRepository's actual records. Protected dispatch binds an exact
persisted memory selection; the general loader can also enumerate an explicitly
configured subject inventory. No archive,
provider transcript, supplied source_snapshot or model output is an authority.

Mixed-owner mode REQUIRES an independent monotonic epoch fence maintained by
the application's mutation paths. Reads alone cannot manufacture an atomic
snapshot across two stores: deployments without that writer protocol must not
enable mixed-owner mode. Other source classes (tools, retrieval, skills,
artifacts, policies) require their own canonical adapters and must not be
silently represented by the conversation/memory inventory.
"""

from __future__ import annotations

from hashlib import sha256
from datetime import datetime, timezone
import json
from typing import Any, Protocol
from uuid import UUID

from skeleton.context.sources.conversation import conversation_message_segment
from skeleton.context.sources.memory import memory_record_segment
from skeleton.context.sources.artifact import conversation_attachment_segment
from skeleton.contracts.conversation import ConversationThreadState
from skeleton.context.sealed_sandwich import (
    SealedContextBoundaryError, SealedContextIntegrityError, SealedContextLimitError,
)
from .canonical_source_custody import CurrentSourceCollection

_MAX_ITEMS = 2000
_MAX_BYTES = 16 * 1024 * 1024


def decode_guarded_chat_source_inputs(value: object) -> tuple[str | None, tuple[tuple[str, str, int, str], ...], tuple[tuple[str, str], ...]]:
    """Validate data retained on the canonical USER row, never a handoff.

    Missing legacy data grants no optional inventory. The tuple result is
    detached from the signed wire object before any awaited owner reads.
    """
    if value is None:
        return None, (), ()
    v2 = type(value) is dict and value.get("schema") == "skeleton.guarded-chat-source-inputs.v2"
    if (type(value) is not dict or set(value) != {"schema", "request_context", "memory"} | ({"attachments"} if v2 else set())
            or value["schema"] not in {"skeleton.guarded-chat-source-inputs.v1", "skeleton.guarded-chat-source-inputs.v2"}):
        raise SealedContextBoundaryError("canonical request source input schema invalid")
    context = value["request_context"]
    if context is not None:
        if type(context) is not str or not context or len(context) > 100_000:
            raise SealedContextBoundaryError("canonical request context invalid")
        try:
            context.encode("utf-8", "strict")
        except UnicodeError:
            raise SealedContextBoundaryError("canonical request context Unicode invalid") from None
    pins = value["memory"]
    if type(pins) is not list or len(pins) > 8:
        raise SealedContextBoundaryError("canonical memory selection exceeds bounds")
    result, seen = [], set()
    for pin in pins:
        if type(pin) is not dict or set(pin) != {"namespace", "memory_id", "version", "payload_digest"}:
            raise SealedContextBoundaryError("canonical memory selection schema invalid")
        namespace, memory_id, version, digest = (pin[name] for name in
            ("namespace", "memory_id", "version", "payload_digest"))
        if (any(type(item) is not str or not item or item != item.strip() or len(item) > 256
                for item in (namespace, memory_id))
                or type(version) is not int or version < 1
                or type(digest) is not str or len(digest) != 64
                or any(char not in "0123456789abcdef" for char in digest)
                or (namespace, memory_id) in seen):
            raise SealedContextBoundaryError("canonical memory selection identity invalid")
        seen.add((namespace, memory_id))
        result.append((namespace, memory_id, version, digest))
    attachments, seen = [], set()
    candidates = value.get("attachments", [])
    if type(candidates) is not list or len(candidates) > 4:
        raise SealedContextBoundaryError("canonical attachment selection exceeds bounds")
    for pin in candidates:
        if type(pin) is not dict or set(pin) != {"attachment_id", "identity_digest"}:
            raise SealedContextBoundaryError("canonical attachment selection schema invalid")
        identifier, digest = pin["attachment_id"], pin["identity_digest"]
        try:
            canonical_id = str(UUID(identifier))
        except (ValueError, TypeError, AttributeError):
            raise SealedContextBoundaryError("canonical attachment identifier invalid") from None
        if (type(identifier) is not str or canonical_id != identifier or identifier in seen
                or type(digest) is not str or len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest)):
            raise SealedContextBoundaryError("canonical attachment selection identity invalid")
        seen.add(identifier)
        attachments.append((identifier, digest))
    return context, tuple(result), tuple(attachments)


class SharedSourceEpoch(Protocol):
    """Operator-governed epoch advanced by EVERY relevant canonical write.

    This protocol only verifies reads. Its implementer must provide the
    cross-owner commit/visibility invariant; an arbitrary callback, constant
    counter or in-process mutex does NOT constitute a durable writer fence.
    """

    async def read_epoch(
        self, *, tenant_id: str, actor_id: str, context_id: str,
    ) -> int: ...


def _identity(thread: Any, *, tenant_id: str, actor_id: str, thread_id: str) -> tuple:
    if (
        thread.thread_id != thread_id
        or thread.tenant_id != tenant_id
        or thread.owner_id != actor_id
        or thread.state != ConversationThreadState.ACTIVE
        or type(thread.version) is not int or thread.version < 1
        or type(thread.message_sequence) is not int or thread.message_sequence < 1
        or not isinstance(thread.active_branch_id, str)
        or not thread.active_branch_id
    ):
        raise SealedContextBoundaryError("canonical conversation scope or lifecycle revoked")
    return (thread.version, thread.message_sequence, thread.active_branch_id)


class CanonicalOwnerSourceCollectionLoader:
    """Rebuild all configured context candidates from their actual owners.

    A trusted dispatch binds the exact actor, tenant, context and conversation
    thread. A second full read detects in-flight edits and owner-version drift;
    the existing engine bridge ALSO rereads this loader on postflight. For a
    multi-owner deployment the writer-maintained shared epoch is mandatory.
    Unsupported source types fail downstream snapshot-equality admission.
    """

    def __init__(
        self, *, conversation: Any, tenant_id: str, actor_id: str,
        context_id: str, thread_id: str, purpose: str = "model-inference",
        memory: Any | None = None, memory_namespace: str | None = None,
        shared_epoch: SharedSourceEpoch | None = None,
        memory_selection: tuple[tuple[str, str, int, str], ...] | None = None,
        attachments: Any | None = None, attachment_selection: tuple[tuple[str, str], ...] = (),
        valid_through: datetime | None = None,
    ) -> None:
        for value in (tenant_id, actor_id, context_id, thread_id, purpose):
            if (not isinstance(value, str) or not value or value != value.strip()
                    or len(value.encode("utf-8", "strict")) > 512):
                raise SealedContextBoundaryError("trusted source owner binding invalid")
        if (not callable(getattr(conversation, "get_thread", None))
                or not callable(getattr(conversation, "active_transcript", None))):
            raise SealedContextBoundaryError("canonical conversation authority required")
        if memory is not None:
            if (not isinstance(memory_namespace, str) or not memory_namespace
                    or not callable(getattr(memory, "list_subject", None))
                    or not callable(getattr(shared_epoch, "read_epoch", None))):
                raise SealedContextBoundaryError(
                    "memory owner requires namespace and shared writer epoch"
                )
            if memory_selection is not None:
                if type(memory_selection) is not tuple:
                    raise SealedContextBoundaryError("canonical memory selectors must be immutable")
                # Reuse the closed wire validator, including duplicate/bounds
                # checks, without deriving a selector from compiled hashes.
                try:
                    checked = decode_guarded_chat_source_inputs({
                        "schema": "skeleton.guarded-chat-source-inputs.v1", "request_context": None,
                        "memory": [dict(zip(("namespace", "memory_id", "version", "payload_digest"), pin))
                                   for pin in memory_selection if type(pin) is tuple and len(pin) == 4],
                    })[1]
                except (TypeError, ValueError):
                    raise SealedContextBoundaryError("canonical memory selectors invalid") from None
                if checked != memory_selection or not callable(getattr(memory, "get", None)):
                    raise SealedContextBoundaryError("canonical selected memory owner required")
        elif memory_namespace is not None:
            raise SealedContextBoundaryError("memory namespace requires a canonical memory owner")
        elif memory_selection is not None:
            raise SealedContextBoundaryError("memory selection requires a canonical memory owner")
        if shared_epoch is not None and not callable(getattr(shared_epoch, "read_epoch", None)):
            raise SealedContextBoundaryError("canonical writer epoch reader required")
        if valid_through is not None and (not isinstance(valid_through, datetime)
                or valid_through.tzinfo is None or valid_through.utcoffset() is None
                or valid_through <= datetime.now(timezone.utc)):
            raise SealedContextBoundaryError("durable source deadline unavailable")
        if (memory_selection or attachment_selection) and valid_through is None:
            raise SealedContextBoundaryError("optional canonical source requires durable deadline")
        if type(attachment_selection) is not tuple:
            raise SealedContextBoundaryError("canonical attachment selectors must be immutable")
        try:
            checked = decode_guarded_chat_source_inputs({"schema": "skeleton.guarded-chat-source-inputs.v2",
                "request_context": None, "memory": [], "attachments": [
                    dict(zip(("attachment_id", "identity_digest"), pin))
                    for pin in attachment_selection if type(pin) is tuple and len(pin) == 2]})[2]
        except (TypeError, ValueError):
            raise SealedContextBoundaryError("canonical attachment selectors invalid") from None
        if (checked != attachment_selection or attachment_selection and (
                not callable(getattr(attachments, "find_one", None))
                or not callable(getattr(shared_epoch, "read_epoch", None)))):
            raise SealedContextBoundaryError("canonical attachment owner and writer epoch required")
        self._conversation = conversation
        self._memory = memory
        self._memory_namespace = memory_namespace
        self._memory_selection = memory_selection
        self._epoch = shared_epoch
        self._tenant_id = tenant_id
        self._actor_id = actor_id
        self._context_id = context_id
        self._thread_id = thread_id
        self._purpose = purpose
        self._attachments, self._attachment_selection = attachments, attachment_selection
        self._valid_through = valid_through

    async def _epoch_read(self) -> int | None:
        if self._epoch is None:
            return None
        epoch = await self._epoch.read_epoch(
            tenant_id=self._tenant_id, actor_id=self._actor_id,
            context_id=self._context_id,
        )
        if type(epoch) is not int or epoch < 1:
            raise SealedContextBoundaryError("shared canonical owner epoch unavailable")
        return epoch

    async def _read_once(self) -> tuple[tuple, tuple]:
        scope = dict(tenant_id=self._tenant_id, owner_id=self._actor_id)
        thread = await self._conversation.get_thread(self._thread_id, **scope)
        before = _identity(
            thread, tenant_id=self._tenant_id,
            actor_id=self._actor_id, thread_id=self._thread_id,
        )
        messages = await self._conversation.active_transcript(self._thread_id, **scope)
        if not isinstance(messages, tuple) or not 1 <= len(messages) <= _MAX_ITEMS:
            raise SealedContextLimitError("canonical conversation inventory incomplete or unbounded")
        segments = []
        previous_sequence = 0
        for message in messages:
            if (message.thread_id != self._thread_id
                    or type(message.sequence) is not int
                    or message.sequence <= previous_sequence
                    or message.sequence > before[1]):
                raise SealedContextIntegrityError("canonical conversation lineage invalid")
            previous_sequence = message.sequence
            segments.append(conversation_message_segment(
                thread, message, purpose=self._purpose,
            ))
        revisions: list[tuple[str, int]] = []
        if self._memory is not None:
            bounded_reader = getattr(self._memory, "list_subject_for_context", None)
            if self._memory_selection is not None:
                selected_records = []
                for namespace, memory_id, _version, _digest in self._memory_selection:
                    selected_records.append(await self._memory.get(
                        memory_id, tenant_id=self._tenant_id, namespace=namespace,
                    ))
                records = tuple(selected_records)
            elif callable(bounded_reader):
                records = await bounded_reader(
                    tenant_id=self._tenant_id, namespace=self._memory_namespace,
                    subject_id=self._actor_id, limit=_MAX_ITEMS - len(segments),
                )
            else:
                records = await self._memory.list_subject(
                    tenant_id=self._tenant_id, namespace=self._memory_namespace,
                    subject_id=self._actor_id, include_tombstoned=False,
                )
            if not isinstance(records, tuple) or len(records) + len(segments) > _MAX_ITEMS:
                raise SealedContextLimitError("canonical memory inventory incomplete or unbounded")
            for index, record in enumerate(records):
                if (record.tenant_id != self._tenant_id
                        or (self._memory_selection is None and record.namespace != self._memory_namespace)
                        or record.subject_id != self._actor_id
                        or type(record.version) is not int or record.version < 1):
                    raise SealedContextBoundaryError("canonical memory scope or revision invalid")
                if self._memory_selection is not None and self._memory_selection[index] != (
                    record.namespace, record.memory_id, record.version, record.payload_digest,
                ):
                    raise SealedContextIntegrityError("selected canonical memory revision changed")
                if (self._memory_selection is not None and record.expires_at is not None
                        and record.expires_at <= self._valid_through):
                    raise SealedContextBoundaryError("selected memory expires before durable deadline")
                revisions.append((record.memory_id, record.version))
                segments.append(memory_record_segment(
                    record, tenant_id=self._tenant_id, purpose=self._purpose,
                ))
        attachment_bytes = 0
        for attachment_id, identity_digest in self._attachment_selection:
            row = await self._attachments.find_one({"_id": attachment_id, "kind": "attachment",
                "thread_id": self._thread_id, "tenant_id": self._tenant_id, "owner_id": self._actor_id,
                "$expr": {"$lte": [{"$bsonSize": "$$ROOT"}, 6 * 1024 * 1024]}}, max_time_ms=2000)
            segment = conversation_attachment_segment(row, tenant_id=self._tenant_id, actor_id=self._actor_id,
                thread_id=self._thread_id, created_at=self._turn_created_at(messages),
                valid_through=self._valid_through, expected_identity_digest=identity_digest)
            attachment_bytes += len(segment.content.encode("utf-8"))
            if attachment_bytes > 128 * 1024:
                raise SealedContextLimitError("canonical attachment inventory exceeds byte budget")
            segments.append(segment)
        after_thread = await self._conversation.get_thread(self._thread_id, **scope)
        after = _identity(
            after_thread, tenant_id=self._tenant_id,
            actor_id=self._actor_id, thread_id=self._thread_id,
        )
        if after != before:
            raise SealedContextIntegrityError("conversation owner changed during source load")
        if len(segments) > _MAX_ITEMS or len({
            segment.segment_id for segment in segments
        }) != len(segments):
            raise SealedContextIntegrityError("canonical source identities are incomplete or duplicated")
        total = 0
        for segment in segments:
            if segment.content is None:
                raise SealedContextBoundaryError("canonical source plaintext unavailable")
            body = segment.content.encode("utf-8", "strict")
            if len(body) > 4 * 1024 * 1024:
                raise SealedContextLimitError("canonical candidate is too large")
            total += len(body)
            if total > _MAX_BYTES:
                raise SealedContextLimitError("canonical source inventory exceeds byte budget")
        # Compare detached scalar identities, not mutable owner objects.
        identity = (before, tuple(sorted(revisions)), tuple(sorted(
            (s.segment_id, s.content_digest) for s in segments
        )))
        return identity, tuple(segments)

    def _turn_created_at(self, messages):
        # Protected dispatch binds the actual current USER tip. It is the
        # same timestamp supplied to the application artifact adapter.
        from skeleton.contracts.conversation import ConversationAuthorType
        turn = messages[-1]
        if turn.author_type is not ConversationAuthorType.USER:
            raise SealedContextBoundaryError("canonical attachment user tip unavailable")
        return turn.created_at

    async def read_current(
        self, *, tenant_id: str, actor_id: str, context_id: str,
    ) -> CurrentSourceCollection:
        if (tenant_id, actor_id, context_id) != (
            self._tenant_id, self._actor_id, self._context_id,
        ):
            raise SealedContextBoundaryError("canonical source scope is not dispatched owner scope")
        try:
            epoch_before = await self._epoch_read()
            first_identity, first_segments = await self._read_once()
            second_identity, second_segments = await self._read_once()
            epoch_after = await self._epoch_read()
        except (SealedContextBoundaryError, SealedContextIntegrityError,
                SealedContextLimitError):
            raise
        except Exception as exc:
            raise SealedContextBoundaryError("canonical source owners unavailable") from exc
        if first_identity != second_identity or epoch_before != epoch_after:
            raise SealedContextIntegrityError("canonical source owner revisions diverged")
        material = json.dumps(
            [epoch_after, second_identity],
            separators=(",", ":"), ensure_ascii=True, allow_nan=False,
        ).encode("ascii")
        version = int.from_bytes(sha256(material).digest()[:16], "big") or 1
        return CurrentSourceCollection(
            tenant_id=tenant_id, actor_id=actor_id, context_id=context_id,
            version=version, segments=second_segments,
        )


__all__ = ["CanonicalOwnerSourceCollectionLoader", "SharedSourceEpoch", "decode_guarded_chat_source_inputs"]
