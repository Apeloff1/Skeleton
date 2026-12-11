"""Known backend delegate for one reviewed, explicitly requested memory write.

The application retains the canonical writer. The engine can request only the
exact output already authorized in this actor's source epoch, under the memory
intent in the application's immutable execution command.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from hashlib import sha256
from uuid import NAMESPACE_URL, UUID, uuid5

from skeleton.api.engine_service import EngineExecutionCommand
from skeleton.contracts.memory_record import MemoryKind, MemoryWriteProposal
from skeleton.memory.policy import MemoryWriteDecision
from skeleton.memory.writeback import AsyncGovernedMemoryWriter, MemoryWriteDenied
from skeleton.persistence.memory_repository import MongoMemoryRepository
from skeleton.persistence.mongo_source_epoch import DeliveryAuthorizationReceipt, MongoCanonicalSourceEpoch
from skeleton.persistence.source_writer_custody import (
    ReviewedMemoryWritebackReceipt, SourceCustodyError, SourceDeploymentBinding,
    _canonical, _MEMORY_BYTES, reviewed_memory_request,
)


class ReviewedMemoryWriteback:
    def __init__(self, *, conversation, repository, writer, epoch, binding):
        from core.conversations import MongoConversationAuthority
        if (type(conversation) is not MongoConversationAuthority
                or type(repository) is not MongoMemoryRepository
                or type(writer) is not AsyncGovernedMemoryWriter
                or writer.repository is not repository
                or type(epoch) is not MongoCanonicalSourceEpoch
                or type(binding) is not SourceDeploymentBinding
                or epoch.source_binding != binding
                or conversation.canonical_source_epoch is not epoch
                or repository.canonical_source_epoch is not epoch):
            raise SourceCustodyError("known fenced governed memory owner required")
        self.conversation, self.repository, self.writer = conversation, repository, writer
        self.epoch, self.binding = epoch, binding

    async def __call__(self, *, tenant_id, actor_id, context_id, expected_epoch, challenge_nonce, request):
        request = reviewed_memory_request(request)
        uncertain = asyncio.Event()
        # Motor and the outer writer remain on this event loop. Cancellation
        # withholds acknowledgement and waits for actual owned work; it cannot
        # release the lease while a source mutation is still in flight.
        task = asyncio.create_task(self._commit(tenant_id=tenant_id, actor_id=actor_id,
            context_id=context_id, expected_epoch=expected_epoch, challenge_nonce=challenge_nonce,
            request=request, uncertain=uncertain), name="reviewed-canonical-memory-write")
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
            # Observe failures without exposing a successful receipt to a
            # caller that lost acknowledgement of the source mutation.
            task.exception()
            raise asyncio.CancelledError
        return task.result()

    async def _commit(self, *, tenant_id, actor_id, context_id, expected_epoch,
                      challenge_nonce, request, uncertain):
        from skeleton.contracts.conversation import ConversationThreadState
        document = await self.conversation.messages.find_one(
            {"_id": request["turn_id"], "author_type": "user"}, {"thread_id": 1, "_chat_dispatch": 1})
        dispatch = document.get("_chat_dispatch") if type(document) is dict else None
        if (type(document) is not dict or type(document.get("thread_id")) is not str
                or type(dispatch) is not dict or dispatch.get("state") != "admitted"
                or dispatch.get("cancel_requested") is not False):
            raise SourceCustodyError("memory source user turn unavailable")
        thread_id = document["thread_id"]
        thread = await self.conversation.get_thread(thread_id, tenant_id=tenant_id, owner_id=actor_id)
        raw = await self.conversation.user_engine_command(thread_id, request["turn_id"],
            tenant_id=tenant_id, owner_id=actor_id)
        command = EngineExecutionCommand.from_dict(raw)
        authority, handoff = command.delegated_authority, command.compiled_context
        policy = command.execution_request.context_policy
        intent = request["intent"]
        if (thread.state is not ConversationThreadState.ACTIVE or command.as_dict() != raw
                or command.command_digest != request["command_sha256"]
                or (command.operation.tenant_id, command.operation.actor_id, handoff.context_id,
                    handoff.execution_id, command.operation.operation_id, handoff.turn_id)
                != (tenant_id, actor_id, context_id, request["execution_id"], request["operation_id"], request["turn_id"])
                or authority.tenant_id != tenant_id or authority.actor_id != actor_id
                or "engine:memory" not in authority.scopes or authority.expired()
                or policy.get("memory_write_intent") != intent
                or intent.get("subject_id") != actor_id
                or intent.get("content_from") != "verified_final_output"):
            raise SourceCustodyError("memory intent differs from immutable actor command")
        authorization = DeliveryAuthorizationReceipt.from_wire(request["delivery_authorization"])
        identity = dict(execution_id=request["execution_id"], tenant_id=tenant_id, actor_id=actor_id,
            context_id=context_id, request_digest=request["native_request_sha256"], source_binding_sha256=self.binding.digest)
        expected_request = sha256(b"skeleton.execution-delivery-request.v2\0" + _canonical(identity)).hexdigest()
        if ((authorization.tenant_id, authorization.actor_id, authorization.source_epoch,
                authorization.binding_sha256, authorization.request_sha256, authorization.output_sha256)
                != (tenant_id, actor_id, expected_epoch, self.binding.digest, expected_request, request["output_sha256"])):
            raise SourceCustodyError("memory output lacks matching reviewed delivery authority")
        now = datetime.now(timezone.utc)
        expires = None
        if intent.get("expires_at") is not None:
            expires = datetime.fromisoformat(intent["expires_at"])
            if expires.tzinfo is None or expires.utcoffset() is None or expires <= now:
                raise SourceCustodyError("memory intent expiry invalid")
        operation_id = request["operation_id"]
        try:
            operation_id = str(UUID(operation_id))
        except ValueError:
            operation_id = str(uuid5(NAMESPACE_URL, "skeleton-operation:" + operation_id))
        idempotency = intent.get("idempotency_key") or "execution-memory:" + request["execution_id"] + ":verified-final-output"
        proposal = MemoryWriteProposal(
            proposal_id=str(uuid5(NAMESPACE_URL, "skeleton-memory-finalization:" + request["execution_id"] + ":" + idempotency)),
            tenant_id=tenant_id, namespace=intent["namespace"], subject_id=actor_id,
            kind=MemoryKind(intent["kind"]), idempotency_key=idempotency, proposed_at=now,
            content=request["output"], source_operation_id=operation_id, expires_at=expires,
            data_class=intent.get("data_class") or policy.get("data_class") or "confidential",
            provenance_refs=tuple(dict.fromkeys((
                "execution:" + request["execution_id"], "context:" + str(policy["context_digest"]),
                "verified-final-output", "reviewed-delivery:" + authorization.authorization_sha256,
                "memory-intent:" + request["intent_sha256"], "source-custody-challenge:" + challenge_nonce,
                *intent.get("provenance_refs", []))))
        )
        staged = self.writer.stage(proposal)
        if staged.policy.decision is not MemoryWriteDecision.ALLOW:
            self.writer.discard(proposal.proposal_id)
            raise MemoryWriteDenied(staged.policy.reason)
        if uncertain.is_set() or authority.expired():
            self.writer.discard(proposal.proposal_id)
            raise SourceCustodyError("memory request cancelled or expired before writer admission")
        # The acquisition CAS proves the receipt was actually acknowledged;
        # knowing its public digest cannot authorize a new source mutation.
        try:
            async with self.epoch.writer(tenant_id=tenant_id, actor_id=actor_id,
                    expected_epoch=expected_epoch, delivery_authorization=authorization):
                if uncertain.is_set() or authority.expired():
                    raise SourceCustodyError("memory request cancelled or expired during writer admission")
                record = await self.writer.commit(proposal.proposal_id, now=now)
                if uncertain.is_set():
                    raise SourceCustodyError("memory write acknowledgement uncertain; actor held")
        finally:
            # Physical work has settled. Canonical records and the durable
            # actor hold retain uncertainty; a transient proposal is no ledger.
            self.writer.discard(proposal.proposal_id)
        current = await self.epoch.read_epoch(tenant_id=tenant_id, actor_id=actor_id, context_id=context_id)
        if current != expected_epoch + 2 or uncertain.is_set():
            raise SourceCustodyError("memory write transition unavailable")
        return ReviewedMemoryWritebackReceipt(
            tenant_id=tenant_id, actor_id=actor_id, context_id=context_id,
            execution_id=request["execution_id"], challenge_nonce=challenge_nonce,
            source_epoch_before=expected_epoch, source_epoch_after=current, binding_sha256=self.binding.digest,
            request_sha256=sha256(_canonical(request, limit=_MEMORY_BYTES)).hexdigest(),
            output_sha256=request["output_sha256"], intent_sha256=request["intent_sha256"],
            delivery_authorization_sha256=authorization.authorization_sha256,
            memory_id=record.memory_id, memory_version=record.version).to_wire()
