"""Real canonical-owner loader: scope, revision, outage and mixed-owner fencing."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from types import SimpleNamespace
from uuid import UUID

import pytest

from skeleton.ai.runtime.inference.canonical_owner_source_loader import (
    CanonicalOwnerSourceCollectionLoader, decode_guarded_chat_source_inputs,
)
from skeleton.ai.runtime.inference.canonical_source_custody import (
    CanonicalSegmentSourceAuthority,
)
from skeleton.context.sealed_sandwich import (
    SealedContextBoundaryError, SealedContextIntegrityError,
)
from skeleton.contracts.conversation import ConversationAuthorType, ConversationThreadState


TENANT = "tenant"
ACTOR = "actor"
CONTEXT = "00000000-0000-4000-8000-000000000001"
THREAD = str(UUID(int=301))
BRANCH = str(UUID(int=302))


def message(number: int = 1, body: str = "canonical payload"):
    return SimpleNamespace(
        thread_id=THREAD, message_id=str(UUID(int=400 + number)),
        branch_id=BRANCH, sequence=number,
        author_type=ConversationAuthorType.USER,
        created_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        content=body, content_ref=None, data_class="confidential",
        operation_id=None, ai_result_id=None, attachment_refs=(),
        tool_receipt_refs=(), citation_refs=(), artifact_refs=(),
    )


class Conversation:
    def __init__(self):
        self.version = 7
        self.state = ConversationThreadState.ACTIVE
        self.owner_id = ACTOR
        self.messages = (message(),)
        self.calls = 0
        self.mutate_on_call = None
        self.unavailable = False

    async def get_thread(self, thread_id, *, tenant_id, owner_id):
        self.calls += 1
        if self.unavailable:
            raise ConnectionError("private credentials and location")
        if self.mutate_on_call == self.calls:
            self.version += 1
        assert (thread_id, tenant_id, owner_id) == (THREAD, TENANT, ACTOR)
        return SimpleNamespace(
            thread_id=THREAD, tenant_id=TENANT, owner_id=self.owner_id,
            state=self.state, version=self.version,
            message_sequence=self.messages[-1].sequence,
            active_branch_id=BRANCH,
        )

    async def active_transcript(self, thread_id, *, tenant_id, owner_id):
        assert (thread_id, tenant_id, owner_id) == (THREAD, TENANT, ACTOR)
        return self.messages


class Memory:
    def __init__(self):
        self.calls = 0
        self.records = ()

    async def list_subject(self, *, tenant_id, namespace, subject_id, include_tombstoned):
        assert (tenant_id, namespace, subject_id, include_tombstoned) == (
            TENANT, "memory", ACTOR, False,
        )
        self.calls += 1
        return self.records


class Epoch:
    def __init__(self):
        self.counter = 10
        self.calls = 0
        self.change_after_first = False

    async def read_epoch(self, *, tenant_id, actor_id, context_id):
        assert (tenant_id, actor_id, context_id) == (TENANT, ACTOR, CONTEXT)
        self.calls += 1
        if self.change_after_first and self.calls > 1:
            self.counter += 1
        return self.counter


def loader(conversation=None, **kwargs):
    return CanonicalOwnerSourceCollectionLoader(
        conversation=conversation or Conversation(),
        tenant_id=TENANT, actor_id=ACTOR, context_id=CONTEXT,
        thread_id=THREAD, **kwargs,
    )


@pytest.mark.asyncio
async def test_actual_conversation_owner_rebuilds_source_bytes_and_rechecks_versions():
    owner = Conversation()
    authority = CanonicalSegmentSourceAuthority(loader=loader(owner))
    current = await authority.inspect(
        tenant_id=TENANT, actor_id=ACTOR, context_id=CONTEXT,
    )
    assert len(current.source_snapshot) == 1
    assert current.source_snapshot[0][1] == sha256(b"canonical payload").hexdigest()
    assert owner.calls == 4
    owner.messages = (message(body="content edited"),)
    owner.version += 1
    later = await authority.inspect(
        tenant_id=TENANT, actor_id=ACTOR, context_id=CONTEXT,
    )
    assert later.source_snapshot != current.source_snapshot
    assert later.version != current.version


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", [
    {"tenant_id": "foreign", "actor_id": ACTOR, "context_id": CONTEXT},
    {"tenant_id": TENANT, "actor_id": "foreign", "context_id": CONTEXT},
    {"tenant_id": TENANT, "actor_id": ACTOR, "context_id": "foreign"},
])
async def test_rejects_unbound_identity(scope):
    with pytest.raises(SealedContextBoundaryError, match="scope"):
        await loader().read_current(**scope)


@pytest.mark.asyncio
async def test_revocation_and_owner_takeover_deny_inference():
    owner = Conversation()
    for field, replacement in (
        ("state", ConversationThreadState.DELETING),
        ("owner_id", "foreign"),
    ):
        original = getattr(owner, field)
        setattr(owner, field, replacement)
        with pytest.raises(SealedContextBoundaryError):
            await loader(owner).read_current(
                tenant_id=TENANT, actor_id=ACTOR, context_id=CONTEXT,
            )
        setattr(owner, field, original)


@pytest.mark.asyncio
async def test_concurrent_writer_during_second_owner_read_denied():
    owner = Conversation()
    owner.mutate_on_call = 3
    with pytest.raises(SealedContextIntegrityError, match="revisions diverged"):
        await loader(owner).read_current(
            tenant_id=TENANT, actor_id=ACTOR, context_id=CONTEXT,
        )


@pytest.mark.asyncio
async def test_missing_owner_or_unavailable_state_is_never_treated_as_empty():
    with pytest.raises(SealedContextBoundaryError):
        loader(object())
    owner = Conversation()
    owner.unavailable = True
    with pytest.raises(SealedContextBoundaryError, match="unavailable") as error:
        await loader(owner).read_current(
            tenant_id=TENANT, actor_id=ACTOR, context_id=CONTEXT,
        )
    assert "private credentials" not in str(error.value)


def test_mixed_owner_requires_independent_writer_epoch():
    with pytest.raises(SealedContextBoundaryError, match="shared writer epoch"):
        loader(memory=Memory(), memory_namespace="memory")
    with pytest.raises(SealedContextBoundaryError):
        loader(memory=Memory(), memory_namespace="memory", shared_epoch=object())


@pytest.mark.asyncio
async def test_cross_owner_epoch_and_full_inventory_are_rechecked_twice():
    owner = Conversation()
    memory = Memory()
    epoch = Epoch()
    instance = loader(
        owner, memory=memory, memory_namespace="memory", shared_epoch=epoch,
    )
    first = await instance.read_current(
        tenant_id=TENANT, actor_id=ACTOR, context_id=CONTEXT,
    )
    assert first.version > 0
    assert memory.calls == 2 and epoch.calls == 2
    epoch.change_after_first = True
    with pytest.raises(SealedContextIntegrityError, match="revisions diverged"):
        await instance.read_current(
            tenant_id=TENANT, actor_id=ACTOR, context_id=CONTEXT,
        )


@pytest.mark.asyncio
async def test_malformed_or_duplicate_live_messages_rejected():
    owner = Conversation()
    owner.messages = (message(1, "first"), message(1, "duplicate"))
    with pytest.raises(SealedContextIntegrityError, match="lineage"):
        await loader(owner).read_current(
            tenant_id=TENANT, actor_id=ACTOR, context_id=CONTEXT,
        )


@pytest.mark.asyncio
async def test_real_owner_inventory_must_match_durable_engine_handoff():
    from skeleton.ai.runtime.inference.engine_submission_snapshot import (
        EngineSubmissionCompiledInputLoader,
    )
    from skeleton.testing.test_engine_submission_snapshot import (
        owner as durable_owner, EXECUTION, REQUEST,
    )

    durable = durable_owner()
    conversation = Conversation()
    authority = CanonicalSegmentSourceAuthority(loader=loader(conversation))
    live = await authority.inspect(
        tenant_id=TENANT, actor_id=ACTOR, context_id=CONTEXT,
    )
    durable.submissions.stored.command.compiled_context.source_snapshot = live.source_snapshot
    bridge = EngineSubmissionCompiledInputLoader(
        service=durable, execution_id=EXECUTION, native_request_digest=REQUEST,
        source_authority=authority,
    )
    assert (await bridge.read(
        tenant_id=TENANT, context_id=CONTEXT, request_digest=REQUEST,
    )).source_version > 0
    conversation.messages = (message(body="new live owner text"),)
    conversation.version += 1
    with pytest.raises(SealedContextIntegrityError, match="custody"):
        await bridge.read(
            tenant_id=TENANT, context_id=CONTEXT, request_digest=REQUEST,
        )


def memory_record(content: str = "owned memory", version: int = 1):
    from skeleton.contracts.memory_record import (
        MemoryKind, MemoryRecord, memory_payload_digest,
    )
    return MemoryRecord(
        memory_id=str(UUID(int=901)), tenant_id=TENANT,
        namespace="memory", subject_id=ACTOR, kind=MemoryKind.SEMANTIC,
        version=version, created_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        updated_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        idempotency_key="canonical-memory-test",
        payload_digest=memory_payload_digest(
            kind=MemoryKind.SEMANTIC, content=content,
            content_ref=None, provenance_refs=(),
        ), content=content,
    )


@pytest.mark.asyncio
async def test_real_memory_records_add_live_owner_content_and_revisions():
    memory = Memory()
    memory.records = (memory_record(),)
    epoch = Epoch()
    bound = loader(
        memory=memory, memory_namespace="memory", shared_epoch=epoch,
    )
    authority = CanonicalSegmentSourceAuthority(loader=bound)
    first = await authority.inspect(
        tenant_id=TENANT, actor_id=ACTOR, context_id=CONTEXT,
    )
    assert len(first.source_snapshot) == 2
    assert sha256(b"owned memory").hexdigest() in dict(
        (digest, identity) for identity, digest in first.source_snapshot
    )
    memory.records = (memory_record("updated memory", version=2),)
    epoch.counter += 1
    after = await authority.inspect(
        tenant_id=TENANT, actor_id=ACTOR, context_id=CONTEXT,
    )
    assert first.source_snapshot != after.source_snapshot
    assert first.version != after.version


@pytest.mark.asyncio
async def test_tombstoned_or_cross_subject_memory_never_becomes_source():
    from skeleton.contracts.memory_record import MemoryState

    memory = Memory()
    epoch = Epoch()
    bound = loader(memory=memory, memory_namespace="memory", shared_epoch=epoch)
    for candidate in (
        replace(memory_record(), state=MemoryState.TOMBSTONED),
        replace(memory_record(), subject_id="different"),
    ):
        memory.records = (candidate,)
        with pytest.raises(SealedContextBoundaryError):
            await bound.read_current(
                tenant_id=TENANT, actor_id=ACTOR, context_id=CONTEXT,
            )


@pytest.mark.asyncio
async def test_invalid_or_ambiguous_epoch_cannot_admit_mixed_sources():
    class InvalidEpoch:
        async def read_epoch(self, **kwargs):
            return True

    bound = loader(
        memory=Memory(), memory_namespace="memory", shared_epoch=InvalidEpoch(),
    )
    with pytest.raises(SealedContextBoundaryError, match="epoch"):
        await bound.read_current(
            tenant_id=TENANT, actor_id=ACTOR, context_id=CONTEXT,
        )


def source_inputs(*records, context=None):
    return {"schema": "skeleton.guarded-chat-source-inputs.v1", "request_context": context,
        "memory": [{"namespace": record.namespace, "memory_id": record.memory_id,
            "version": record.version, "payload_digest": record.payload_digest} for record in records]}


class SelectedMemory(Memory):
    def __init__(self, *records):
        super().__init__()
        self.records = records
        self.reads = []

    async def get(self, memory_id, *, tenant_id, namespace):
        self.reads.append((tenant_id, namespace, memory_id))
        return next(record for record in self.records if record.memory_id == memory_id
                    and record.namespace == namespace)

    async def list_subject(self, **scope):
        pytest.fail("explicit selection must not enumerate unrelated actor memories")


@pytest.mark.asyncio
async def test_explicit_selection_reloads_only_selected_records_across_canonical_namespaces():
    selected = memory_record()
    other_namespace = replace(memory_record("other selected"), namespace="project", memory_id=str(UUID(int=902)))
    unrelated = replace(memory_record("not selected"), memory_id=str(UUID(int=903)))
    memory = SelectedMemory(selected, other_namespace, unrelated)
    owner = loader(memory=memory, memory_namespace="memory", shared_epoch=Epoch(),
                   memory_selection=decode_guarded_chat_source_inputs(source_inputs(selected, other_namespace))[1],
                   valid_through=datetime.now(timezone.utc) + timedelta(minutes=2))
    current = await owner.read_current(tenant_id=TENANT, actor_id=ACTOR, context_id=CONTEXT)
    assert {segment.content for segment in current.segments} == {"canonical payload", "owned memory", "other selected"}
    assert memory.reads == [(TENANT, record.namespace, record.memory_id)
                            for _ in range(2) for record in (selected, other_namespace)]
    empty = loader(memory=memory, memory_namespace="memory", shared_epoch=Epoch(), memory_selection=())
    assert len((await empty.read_current(tenant_id=TENANT, actor_id=ACTOR, context_id=CONTEXT)).segments) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("damage", ["actor", "tenant", "version", "payload", "expired", "tombstoned", "missing"])
async def test_explicit_selection_denies_current_scope_lifecycle_and_revision_drift(damage):
    from datetime import timedelta
    from skeleton.contracts.memory_record import MemoryState
    original = memory_record()
    changes = {"actor": {"subject_id": "foreign"}, "tenant": {"tenant_id": "foreign"},
        "version": {"version": 2}, "expired": {"expires_at": datetime.now(timezone.utc) - timedelta(seconds=1)},
        "tombstoned": {"state": MemoryState.TOMBSTONED}}
    candidate = memory_record("changed payload") if damage == "payload" else replace(original, **changes.get(damage, {}))
    memory = SelectedMemory(*(() if damage == "missing" else (candidate,)))
    owner = loader(memory=memory, memory_namespace="memory", shared_epoch=Epoch(),
        memory_selection=decode_guarded_chat_source_inputs(source_inputs(original))[1],
        valid_through=datetime.now(timezone.utc) + timedelta(minutes=2))
    with pytest.raises((SealedContextBoundaryError, SealedContextIntegrityError)):
        await owner.read_current(tenant_id=TENANT, actor_id=ACTOR, context_id=CONTEXT)


@pytest.mark.parametrize("damage", ["unknown", "extra", "context-type", "context-empty", "duplicate", "bool-version", "digest", "oversized"])
def test_closed_source_inputs_deny_ambiguous_or_undeclared_selectors(damage):
    value = source_inputs(memory_record())
    if damage == "unknown": value["schema"] = "other"
    elif damage == "extra": value["source_snapshot"] = []
    elif damage == "context-type": value["request_context"] = {"text": "untrusted"}
    elif damage == "context-empty": value["request_context"] = ""
    elif damage == "duplicate": value["memory"] *= 2
    elif damage == "bool-version": value["memory"][0]["version"] = True
    elif damage == "digest": value["memory"][0]["payload_digest"] = "A" * 64
    else: value["memory"] *= 9
    with pytest.raises(SealedContextBoundaryError):
        decode_guarded_chat_source_inputs(value)
    assert decode_guarded_chat_source_inputs(None) == (None, (), ())


@pytest.mark.asyncio
async def test_selected_memory_must_survive_entire_durable_execution_window():
    record = replace(memory_record(), expires_at=datetime.now(timezone.utc) + timedelta(seconds=30))
    memory = SelectedMemory(record)
    selectors = decode_guarded_chat_source_inputs(source_inputs(record))[1]
    with pytest.raises(SealedContextBoundaryError, match="deadline"):
        loader(memory=memory, memory_namespace="memory", shared_epoch=Epoch(), memory_selection=selectors)
    bound = loader(memory=memory, memory_namespace="memory", shared_epoch=Epoch(), memory_selection=selectors,
        valid_through=datetime.now(timezone.utc) + timedelta(minutes=2))
    with pytest.raises(SealedContextBoundaryError, match="deadline"):
        await bound.read_current(tenant_id=TENANT, actor_id=ACTOR, context_id=CONTEXT)


@pytest.mark.parametrize('damage', ['duplicate', 'unknown-field', 'missing-attachments', 'foreign-schema', 'digest'])
def test_v2_attachment_selection_is_closed_and_v1_is_preserved(damage):
    value = source_inputs()
    value.update(schema='skeleton.guarded-chat-source-inputs.v2', attachments=[{
        'attachment_id': str(UUID(int=911)), 'identity_digest': 'a' * 64}])
    assert decode_guarded_chat_source_inputs(value)[2] == ((str(UUID(int=911)), 'a' * 64),)
    assert decode_guarded_chat_source_inputs(source_inputs()) == (None, (), ())
    if damage == 'duplicate': value['attachments'] *= 2
    elif damage == 'unknown-field': value['attachments'][0]['path'] = '/untrusted'
    elif damage == 'missing-attachments': value.pop('attachments')
    elif damage == 'foreign-schema': value['schema'] = 'skeleton.guarded-chat-source-inputs.v3'
    else: value['attachments'][0]['identity_digest'] = 'A' * 64
    with pytest.raises(SealedContextBoundaryError):
        decode_guarded_chat_source_inputs(value)
