"""Trusted installation of the existing application source owners.

This module is called by application composition, never by source reads. It
retains singleton owner objects already imported by routes and never copies or
merges existing databases. Operator migration authority remains separate.
"""
from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from pymongo.read_concern import ReadConcern
from pymongo.read_preferences import ReadPreference
from pymongo.write_concern import WriteConcern

from skeleton.persistence.mongo_source_epoch import MongoCanonicalSourceEpoch, verify_canonical_source_writer_inventory
from skeleton.persistence.source_writer_custody import (
    SourceCustodyError, SourceDeploymentBinding, MongoSourceWriterCustodian,
    source_writer_inventory_digest, verify_authenticated_source_database,
)

_installed: GuardedApplicationSources | None = None


def _durable(database):
    return database.with_options(read_concern=ReadConcern("majority"),
        read_preference=ReadPreference.PRIMARY, write_concern=WriteConcern(w="majority", j=True, wtimeout=10000))


class GuardedApplicationSources:
    def __init__(self, *, binding, epoch, conversation, memory, custodian,
                 attachment_owner=None, memory_retirement_owner=None):
        self.binding, self.epoch, self.conversation, self.memory, self.custodian = binding, epoch, conversation, memory, custodian
        self.attachment_owner = attachment_owner
        self.memory_retirement_owner = memory_retirement_owner

    def verify_inventory(self) -> str:
        self.binding.assert_owners(conversation=self.conversation, memory=self.memory, epoch=self.epoch)
        verify_canonical_source_writer_inventory(conversation=self.conversation, memory=self.memory, epoch=self.epoch)
        if not self.conversation._source_epoch_required or not self.memory._source_epoch_required:
            raise SourceCustodyError("application source epoch is not required")
        from core.chat_attachments import verify_guarded_attachment_custody
        verify_guarded_attachment_custody(owner=self.attachment_owner, conversation=self.conversation,
            epoch=self.epoch, binding=self.binding)
        if self.memory_retirement_owner is not None:
            self.memory_retirement_owner.verify_inventory()
            self.conversation.verify_retirement_inventory()
        return source_writer_inventory_digest()

    async def start(self) -> None:
        self.verify_inventory()
        if self.attachment_owner is not None:
            await self.attachment_owner.verify_storage()
        await self.custodian.start()

    async def close(self) -> None:
        # Caller must withhold admission and drain application source work first.
        await self.custodian.close()

    async def read_current_context(self, *, tenant_id: str, actor_id: str,
                                   context_id: str, thread_id: str, turn_id: str) -> dict:
        self.verify_inventory()
        await self.attachment_owner.verify_storage()
        if not thread_id:
            document = await self.conversation.messages.find_one({"_id": turn_id, "author_type": "user"}, {"thread_id": 1})
            if type(document) is not dict or type(document.get("thread_id")) is not str:
                raise SourceCustodyError("canonical context user turn missing")
            thread_id = document["thread_id"]
        scope = {"tenant_id": tenant_id, "owner_id": actor_id}
        thread = await self.conversation.get_thread(thread_id, **scope)
        from skeleton.contracts.conversation import ConversationThreadState
        if thread.state is not ConversationThreadState.ACTIVE:
            raise SourceCustodyError("canonical context thread inactive")
        command = await self.conversation.user_engine_command(thread_id, turn_id, **scope)
        if (type(command) is not dict or type(command.get("compiled_context")) is not dict
                or command["compiled_context"].get("context_id") != context_id
                or command["compiled_context"].get("turn_id") != turn_id
                or command["compiled_context"].get("tenant_id") != tenant_id):
            raise SourceCustodyError("canonical context immutable command unavailable")
        messages = await self.conversation.active_transcript(thread_id, **scope)
        if not 1 <= len(messages) <= 256 or not any(m.message_id == turn_id for m in messages):
            raise SourceCustodyError("canonical active context exceeds bound or misses turn")
        from core.chat_sessions import read_prepared
        from skeleton.ai.runtime.inference.canonical_owner_source_loader import decode_guarded_chat_source_inputs
        user_message = next(message for message in messages if message.message_id == turn_id)
        metadata, prepared_command = await read_prepared(
            thread=thread, user_message=user_message, tenant_id=tenant_id,
            owner_id=actor_id, authority=self.conversation,
        )
        source_inputs = None
        if metadata is not None:
            if prepared_command is None or prepared_command.as_dict() != command:
                raise SourceCustodyError("canonical prepared source command differs")
            source_inputs = metadata["dependencies"].get("guarded_source_inputs")
            decode_guarded_chat_source_inputs(source_inputs)
        snapshot = await self.conversation.conversation_snapshot(thread_id, **scope,
            limit=256, expected_thread_version=thread.version)
        return {"schema": "skeleton.signed-current-context.v2", "thread": thread.as_dict(),
            "messages": [message.as_dict() for message in messages], "command": command,
            "snapshot": snapshot, "source_inputs": source_inputs}

    async def provision_authenticated_actor(self, principal: object) -> None:
        if (type(principal) is not dict or principal.get("dev_mode")
                or principal.get("disabled") not in (False, None)):
            raise SourceCustodyError("authenticated source onboarding required")
        tenant, actor = principal.get("tenant_id", "default"), principal.get("email")
        MongoCanonicalSourceEpoch._key(tenant, actor)
        self.verify_inventory()
        async with asyncio.timeout(6):
            account = await self.conversation.database["gameforge_users"].find_one(
                {"email": actor, "tenant_id": tenant, "disabled": {"$ne": True}},
                {"_id": 0, "password_hash": 0})
            if (type(account) is not dict or account.get("email") != actor
                    or account.get("tenant_id", "default") != tenant
                    or account.get("role") not in ("viewer", "editor", "admin")
                    or not isinstance(account.get("created_at"), datetime)):
                raise SourceCustodyError("source onboarding account unavailable")
            # An existing stable epoch is authenticated replay, not initialization.
            current = await self.epoch._reader.find_one({"_id": self.epoch._key(tenant, actor)})
            if current is not None:
                await self.epoch.read_epoch(tenant_id=tenant, actor_id=actor, context_id=actor)
                return
            for name in self.binding.to_wire()["collections"]["conversation"]:
                if await self.conversation.database[name].find_one({"tenant_id": tenant, "owner_id": actor}, {"_id": 1}) is not None:
                    raise SourceCustodyError("existing source requires operator migration")
            for name in self.binding.to_wire()["collections"]["memory"]:
                query = {"tenant_id": tenant, "$or": [{"subject_id": actor}, {"record.subject_id": actor}, {"result.subject_id": actor}]}
                if name.endswith("_idempotency"):
                    query = {"tenant_id": tenant, "$or": [{"subject_id": actor},
                        {"result.subject_id": actor}, {"status": "pending"}]}
                if await self.memory.records.database[name].find_one(query, {"_id": 1}) is not None:
                    raise SourceCustodyError("existing memory requires operator migration")
            await self.epoch.provision_authenticated_actor(tenant_id=tenant, actor_id=actor)


async def install_guarded_sources(*, binding: SourceDeploymentBinding, epoch_database: Any,
    migration_authorizer: Any, onboarding_authorizer: Any, private_key: Ed25519PrivateKey,
    authority_id: str) -> GuardedApplicationSources:
    """Install declared physical namespaces on real existing route singletons.

    Source DB changes are never inferred from Mongo URL or collection names.
    The explicit binding selects the existing memory database. If the legacy
    backend default has any memory state, changing its database is denied.
    """
    global _installed
    if _installed is not None:
        raise SourceCustodyError("guarded application sources already installed")
    if type(binding) is not SourceDeploymentBinding:
        raise SourceCustodyError("source deployment binding required")
    await verify_authenticated_source_database(epoch_database, binding)
    from core.conversations import conversation_authority as conversation
    from core.canonical_memory import canonical_memory_repository as memory
    if (conversation.database.name != binding.conversation_database
            or conversation.database.client is not epoch_database.client):
        raise SourceCustodyError("existing conversation database differs from declared source")
    old_memory_db = memory.records.database
    if old_memory_db.client is not epoch_database.client:
        raise SourceCustodyError("existing memory client differs from declared deployment")
    if old_memory_db.name != binding.memory_database:
        async with asyncio.timeout(6):
            for collection in (memory.records, memory.idempotency, memory.revisions, memory.projection_outbox):
                if await collection.find_one({}, {"_id": 1}) is not None:
                    raise SourceCustodyError("nonempty memory source cannot be relocated")
    epoch = MongoCanonicalSourceEpoch(epoch_database, source_binding=binding,
        migration_authorizer=migration_authorizer, onboarding_authorizer=onboarding_authorizer)
    conversation.database = _durable(conversation.database)
    conversation.threads = conversation.database["conversation_threads"]
    conversation.messages = conversation.database["conversation_messages"]
    memory_db = _durable(epoch_database.client[binding.memory_database])
    for attr, name in (("records", "canonical_memory_records"), ("idempotency", "canonical_memory_idempotency"),
                       ("revisions", "canonical_memory_revisions"), ("projection_outbox", "canonical_memory_projection_outbox")):
        setattr(memory, attr, memory_db[name])
    conversation.require_source_epoch(epoch)
    memory.require_source_epoch(epoch)
    from core.chat_attachments import install_guarded_attachment_custody
    attachment_owner = await install_guarded_attachment_custody(conversation=conversation, epoch=epoch, binding=binding)
    from core.canonical_memory import bind_canonical_memory_withdrawal_owner
    memory_retirement_owner = bind_canonical_memory_withdrawal_owner()
    owner = GuardedApplicationSources(binding=binding, epoch=epoch, conversation=conversation, memory=memory, custodian=None,
        attachment_owner=attachment_owner, memory_retirement_owner=memory_retirement_owner)
    owner.verify_inventory()
    from core.canonical_memory import build_reviewed_memory_writeback
    reviewed_memory_writer = build_reviewed_memory_writeback(
        conversation=conversation, epoch=epoch, binding=binding)
    custodian = MongoSourceWriterCustodian(epoch_database, binding=binding, private_key=private_key,
        authority_id=authority_id, epoch=epoch, inventory_reader=owner.verify_inventory,
        context_reader=owner.read_current_context, memory_writer=reviewed_memory_writer)
    owner.custodian = custodian
    _installed = owner
    return owner


def guarded_sources_required() -> bool:
    return _installed is not None


async def provision_authenticated_actor(principal: object) -> None:
    owner = _installed
    if owner is not None:
        try:
            await owner.provision_authenticated_actor(principal)
        except SourceCustodyError:
            raise
        except Exception:
            raise SourceCustodyError("authenticated source onboarding unavailable") from None
