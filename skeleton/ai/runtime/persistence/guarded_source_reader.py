"""Read-only engine custody over live, signed application source projections.

The application retains decryption and mutation authority. This consumer binds
its durable execution to that application's exact committed command and current
active lineage. A source epoch is a read witness here, never proof that this
process owns or fences the remote writers.
"""
from __future__ import annotations

import asyncio
from dataclasses import fields, replace
from datetime import datetime
from typing import Any

from skeleton.ai.runtime.inference.canonical_owner_source_loader import (
    CanonicalOwnerSourceCollectionLoader, decode_guarded_chat_source_inputs,
)
from skeleton.ai.runtime.inference.canonical_source_custody import CanonicalSegmentSourceAuthority
from skeleton.context.sealed_sandwich import SealedContextBoundaryError, SealedContextIntegrityError
from skeleton.contracts.conversation import ConversationMessage, ConversationThread
from skeleton.contracts.conversation import ConversationAuthorType
from skeleton.context.instruction_policy import CHAT_EVIDENCE_POLICY, InstructionPolicy
from skeleton.context.sources.artifact import artifact_segment
from skeleton.persistence.memory_repository import MongoMemoryRepository
from skeleton.persistence.mongo_source_epoch import MongoCanonicalSourceEpoch
from skeleton.persistence.source_writer_custody import MongoSourceCustodyVerifier, SourceDeploymentBinding


def _decode_record(cls: type, value: object):
    if type(value) is not dict or set(value) != {field.name for field in fields(cls)}:
        raise SealedContextBoundaryError("closed canonical conversation projection required")
    data = dict(value)
    for name in ("created_at", "updated_at"):
        if name in data:
            if type(data[name]) is not str or len(data[name]) > 40:
                raise SealedContextBoundaryError("canonical source timestamp invalid")
            data[name] = datetime.fromisoformat(data[name])
    if cls is ConversationMessage:
        for name in ("attachment_refs", "tool_receipt_refs", "provider_receipt_refs", "memory_refs", "citation_refs", "artifact_refs"):
            if type(data[name]) is not list:
                raise SealedContextBoundaryError("canonical source references invalid")
            data[name] = tuple(data[name])
        if type(data["context_source_snapshot"]) is not list or any(type(row) is not list or len(row) != 2 for row in data["context_source_snapshot"]):
            raise SealedContextBoundaryError("canonical source snapshot invalid")
        data["context_source_snapshot"] = tuple(tuple(row) for row in data["context_source_snapshot"])
    try:
        return cls(**data)
    except (TypeError, ValueError):
        raise SealedContextBoundaryError("canonical source contract invalid") from None


class _SignedProjection:
    """Detached verified read result, intentionally exposing no writer API."""
    def __init__(self, payload: dict):
        self.thread = _decode_record(ConversationThread, payload["thread"])
        self.messages = tuple(_decode_record(ConversationMessage, row) for row in payload["messages"])
        terminal = tuple(message for message in self.messages
                         if message.author_type is ConversationAuthorType.SYSTEM_DERIVED
                         and message.parent_message_id is not None
                         and any(ref.startswith("chat-terminal:") for ref in message.artifact_refs))
        excluded = {message.message_id for message in terminal} | {message.parent_message_id for message in terminal}
        self.messages = tuple(message for message in self.messages if message.message_id not in excluded)

    def _scope(self, thread_id: str, tenant_id: str, owner_id: str) -> None:
        if (thread_id, tenant_id, owner_id) != (self.thread.thread_id, self.thread.tenant_id, self.thread.owner_id):
            raise SealedContextBoundaryError("signed conversation scope mismatch")

    async def get_thread(self, thread_id: str, *, tenant_id: str, owner_id: str):
        self._scope(thread_id, tenant_id, owner_id)
        return self.thread

    async def active_transcript(self, thread_id: str, *, tenant_id: str, owner_id: str):
        self._scope(thread_id, tenant_id, owner_id)
        return self.messages


class SignedExecutionSourceFactory:
    """Exact startup-owned consumer of remote writers and real memory reads."""
    def __init__(self, *, service: Any, binding: SourceDeploymentBinding,
                 verifier: MongoSourceCustodyVerifier, epoch: MongoCanonicalSourceEpoch,
                 memory: MongoMemoryRepository, memory_namespace: str,
                 instruction_policies: tuple[InstructionPolicy, ...] = ()):
        start_allowed = getattr(service, "execution_start_allowed", None)
        start_descriptor = getattr(type(service), "execution_start_allowed", None)
        if (type(binding) is not SourceDeploymentBinding or type(verifier) is not MongoSourceCustodyVerifier
                or getattr(service, "require_explicit_start", None) is not True
                or not callable(start_descriptor)
                or getattr(start_allowed, "__self__", None) is not service
                or getattr(start_allowed, "__func__", None) is not start_descriptor
                or type(epoch) is not MongoCanonicalSourceEpoch or type(memory) is not MongoMemoryRepository
                or verifier.binding != binding or epoch.source_binding != binding
                or verifier.database is not epoch._database
                or memory.canonical_source_epoch is not epoch
                or memory.records.database.name != binding.memory_database
                or memory.records.database.client is not epoch._database.client
                or type(memory_namespace) is not str or not memory_namespace
                or len(memory_namespace) > 128
                or not callable(getattr(getattr(service, "submissions", None), "get_by_execution_id", None))
                or not callable(getattr(getattr(service, "repository", None), "get", None))):
            raise SealedContextBoundaryError("trusted signed source composition invalid")
        if (type(instruction_policies) is not tuple or len(instruction_policies) > 16
                or any(type(policy) is not InstructionPolicy for policy in instruction_policies)
                or len({policy.identity for policy in instruction_policies}) != len(instruction_policies)):
            raise SealedContextBoundaryError("trusted instruction policy inventory invalid")
        self.service, self.binding, self.verifier, self.epoch = service, binding, verifier, epoch
        self.memory, self.memory_namespace = memory, memory_namespace
        from pymongo.read_concern import ReadConcern
        from pymongo.read_preferences import ReadPreference
        self.attachments = epoch._database.client[binding.conversation_database].get_collection(
            "chat_attachments", read_concern=ReadConcern("majority"), read_preference=ReadPreference.PRIMARY)
        self.instruction_policies = instruction_policies
        self._start_allowed = start_descriptor

    def bind_execution(self, execution_id: str):
        if type(execution_id) is not str or not execution_id or len(execution_id) > 512:
            raise SealedContextBoundaryError("durable execution identity required")
        return CanonicalSegmentSourceAuthority(loader=_BoundSignedSources(self, execution_id))


class _BoundSignedSources:
    def __init__(self, factory: SignedExecutionSourceFactory, execution_id: str):
        self.factory, self.execution_id = factory, execution_id

    def _owned(self, tenant_id: str, actor_id: str, context_id: str):
        stored = self.factory.service.submissions.get_by_execution_id(self.execution_id)
        execution = self.factory.service.repository.get(self.execution_id)
        if stored is None or execution is None:
            raise SealedContextBoundaryError("durable execution missing")
        command = stored.command
        start_allowed = getattr(self.factory.service, "execution_start_allowed", None)
        if (getattr(self.factory.service, "require_explicit_start", None) is not True
                or getattr(start_allowed, "__self__", None) is not self.factory.service
                or getattr(start_allowed, "__func__", None) is not self.factory._start_allowed
                or self.factory._start_allowed(self.factory.service, command) is not True):
            raise SealedContextBoundaryError("durable execution has not been explicitly started")
        handoff, operation = command.compiled_context, command.operation
        if (handoff.execution_id != self.execution_id or execution.request.execution_id != self.execution_id
                or handoff.tenant_id != tenant_id or operation.tenant_id != tenant_id
                or operation.actor_id != actor_id or handoff.context_id != context_id
                or handoff.operation_id != operation.operation_id or execution.operation_id != operation.operation_id
                or command.execution_request.identity_digest != execution.request.identity_digest
                or execution.cancellation_requested or execution.terminal
                or type(execution.version) is not int or execution.version < 1
                or type(handoff.turn_id) is not str or not handoff.turn_id):
            raise SealedContextBoundaryError("durable execution scope revoked")
        return (execution.version, getattr(execution, "checkpoint_version", None), command.as_dict(), handoff.turn_id,
                operation.deadline)

    async def read_current(self, *, tenant_id: str, actor_id: str, context_id: str):
        try:
            scope = dict(tenant_id=tenant_id, actor_id=actor_id, context_id=context_id)
            first = await asyncio.to_thread(self._owned, **scope)
            epoch = await self.factory.epoch.read_epoch(**scope)
            projection = await self.factory.verifier.read_current_context(**scope, epoch=epoch, turn_id=first[3])
            if projection["command"] != first[2]:
                raise SealedContextIntegrityError("application and engine command differ")
            request_context, memory_selection, attachment_selection = decode_guarded_chat_source_inputs(projection["source_inputs"])
            view = _SignedProjection(projection)
            loader = CanonicalOwnerSourceCollectionLoader(
                conversation=view, **scope, thread_id=view.thread.thread_id,
                memory=self.factory.memory, memory_namespace=self.factory.memory_namespace,
                shared_epoch=self.factory.epoch,
                memory_selection=memory_selection,
                attachments=self.factory.attachments, attachment_selection=attachment_selection,
                valid_through=first[4],
            )
            current = await loader.read_current(**scope)
            if request_context is not None:
                turns = tuple(message for message in view.messages if message.message_id == first[3]
                              and message.author_type is ConversationAuthorType.USER)
                if len(turns) != 1:
                    raise SealedContextBoundaryError("canonical context user turn missing")
                context_segment = artifact_segment(
                    artifact_id="chat-context:" + turns[0].message_id, content=request_context,
                    tenant_id=tenant_id, purpose="model-inference", created_at=turns[0].created_at,
                    data_class=view.thread.data_class, retention_class="ephemeral-chat-context",
                    priority=600, relevance=0.8,
                )
                current = replace(current, segments=current.segments + (context_segment,))
            active_policies = ()
            if self.factory.instruction_policies:
                active_policies = tuple(policy for policy in self.factory.instruction_policies
                    if policy.policy_id != CHAT_EVIDENCE_POLICY.policy_id or (
                        policy == CHAT_EVIDENCE_POLICY and (memory_selection or attachment_selection)))
                policies = tuple(policy.to_segment(
                    tenant_id=tenant_id, purpose="model-inference",
                    created_at=view.thread.created_at, mandatory=True,
                ) for policy in active_policies)
                current = replace(current, segments=current.segments + policies)
            if request_context is not None or active_policies:
                # Actual retained context bytes and operator policy identities
                # contribute to the version, never handoff-supplied hashes.
                from hashlib import sha256
                import json
                version_material = json.dumps([current.version, request_context,
                    [policy.identity for policy in active_policies]], separators=(",", ":"), ensure_ascii=True).encode()
                current = replace(current, version=int.from_bytes(sha256(version_material).digest()[:16], "big") or 1)
            # Fresh remote custody, rather than a second read of the detached
            # projection, closes edits/deletion during actual memory/source I/O.
            confirmed = await self.factory.verifier.read_current_context(**scope, epoch=epoch, turn_id=first[3], thread_id=view.thread.thread_id)
            second = await asyncio.to_thread(self._owned, **scope)
            final_epoch = await self.factory.epoch.read_epoch(**scope)
            if confirmed != projection or first != second or final_epoch != epoch:
                raise SealedContextIntegrityError("canonical source custody changed")
            return current
        except (SealedContextBoundaryError, SealedContextIntegrityError):
            raise
        except Exception:
            raise SealedContextBoundaryError("signed canonical source unavailable") from None


__all__ = ["SignedExecutionSourceFactory"]
