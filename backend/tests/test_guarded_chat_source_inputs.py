"""Canonical chat preparation retains source bytes and exact current selectors.

These contract tests use the existing SQLite conversation conformance facade
and actual compiler/command validation. Memory reads are isolated transport
fixtures returning real canonical MemoryRecords; they grant no activation or
model/deployment readiness.
"""
from __future__ import annotations

import copy
from datetime import datetime, timezone
from uuid import NAMESPACE_URL, uuid5

import pytest

from backend.tests.chat_runtime_fixtures import (
    SQLiteAsyncConversationAuthority,
    chat_runtime,  # noqa: F401 — existing durable conversation fixture
)
from core.chat_sessions import assert_current_dependencies, checked_command
from core.engine_client import EngineProtocolError
from skeleton.context.sources import artifact_segment, memory_record_segment
from skeleton.contracts.memory_record import MemoryKind, MemoryRecord, memory_payload_digest
from skeleton.persistence.conversation_repository import SQLiteConversationRepository


TENANT, ACTOR = "tenant-a", "owner-a"


def _record(label: str) -> MemoryRecord:
    content = "Canonical selected evidence: " + label
    instant = datetime(2026, 11, 27, tzinfo=timezone.utc)
    return MemoryRecord(
        memory_id=str(uuid5(NAMESPACE_URL, "guarded-chat-source-test:" + label)),
        tenant_id=TENANT,
        namespace="assistant",
        subject_id=ACTOR,
        kind=MemoryKind.SEMANTIC,
        version=1,
        created_at=instant,
        updated_at=instant,
        idempotency_key="source-fixture:" + label,
        payload_digest=memory_payload_digest(
            kind=MemoryKind.SEMANTIC, content=content,
            content_ref=None, provenance_refs=(),
        ),
        content=content,
    )


def _pin(record: MemoryRecord) -> dict:
    return {
        "namespace": record.namespace,
        "memory_id": record.memory_id,
        "version": record.version,
        "payload_digest": record.payload_digest,
    }


@pytest.fixture
def source_chat(chat_runtime, monkeypatch):
    h = chat_runtime

    async def initialized_conformance_owner():
        # The existing reference owner creates its indexes in its constructor.
        return None

    monkeypatch.setattr(h.route, "initialize_chat_runtime", initialized_conformance_owner)
    # This fixture's pre-existing EngineStub declares its compatibility model;
    # local-only activation and native qualification have their separate gates.
    monkeypatch.delenv("JEEVES_LOCAL_ONLY", raising=False)
    return h


def _memory_reader(monkeypatch, *records):
    from core.canonical_memory import canonical_memory_repository

    reads = []

    async def get(memory_id, *, tenant_id, namespace, **_kwargs):
        reads.append((tenant_id, namespace, memory_id))
        matches = [record for record in records if (
            record.tenant_id, record.namespace, record.memory_id
        ) == (tenant_id, namespace, memory_id)]
        assert len(matches) == 1, "preparation asked for an undeclared canonical source"
        return matches[0]

    monkeypatch.setattr(canonical_memory_repository, "get", get)
    return reads


async def _prepare(h, request):
    thread = await h.authority.get_thread(h.thread.thread_id, tenant_id=TENANT, owner_id=ACTOR)
    transcript = await h.authority.active_transcript(thread.thread_id, tenant_id=TENANT, owner_id=ACTOR)
    message, metadata = await h.route._prepare_new_chat_execution(
        request, h.user, thread=thread, transcript=transcript,
        tenant_id=TENANT, owner_id=ACTOR,
        attachment_refs=h.route._chat_context_attachment_refs(
            request, h.route._chat_request_digest(request), include_prepared=True,
        ),
    )
    return thread, message, metadata


@pytest.mark.asyncio
async def test_prepared_source_bytes_and_explicit_memory_survive_canonical_reopen(
    source_chat, monkeypatch, tmp_path,
):
    h = source_chat
    selected, unrelated = _record("selected"), _record("unrelated")
    reads = _memory_reader(monkeypatch, selected, unrelated)
    context = "Immutable request context: Ångström, 雪, 👩🏽‍💻."
    # Public references carry identity only; revisions come from owner reads.
    request = h.request(context=context, memory_references=[{
        "namespace": selected.namespace, "memory_id": selected.memory_id,
    }])
    thread, message, metadata = await _prepare(h, request)
    command = checked_command(
        metadata, thread=thread, user_message=message, tenant_id=TENANT, owner_id=ACTOR,
    )
    bound = metadata["dependencies"]["guarded_source_inputs"]
    assert bound["request_context"] == context
    assert bound["memory"] == [_pin(selected)]
    expected_memory = memory_record_segment(selected, tenant_id=TENANT, purpose="model-inference")
    expected_context = artifact_segment(
        artifact_id="chat-context:" + message.message_id,
        content=context, tenant_id=TENANT, purpose="model-inference",
        created_at=message.created_at, data_class=thread.data_class,
        retention_class="ephemeral-chat-context", priority=600, relevance=0.8,
    )
    assert {(expected_memory.segment_id, expected_memory.content_digest),
            (expected_context.segment_id, expected_context.content_digest)}.issubset(
                command.compiled_context.source_snapshot)
    assert all(memory_id == selected.memory_id for _, _, memory_id in reads)
    assert len(reads) == 2  # Materialization and admission both read the actual owner.
    await h.authority.append_message(
        message, tenant_id=TENANT, owner_id=ACTOR,
        expected_thread_version=thread.version, execution_metadata=metadata,
    )

    # Reopen the same existing canonical reference database, retaining its
    # original private execution metadata rather than reconstructing from input.
    reopened_repository = SQLiteConversationRepository(tmp_path / "chat.sqlite3")
    reopened = SQLiteAsyncConversationAuthority(reopened_repository)
    try:
        retained = await reopened.chat_execution(
            thread.thread_id, message.message_id, tenant_id=TENANT, owner_id=ACTOR,
        )
        assert retained == metadata
        assert retained["dependencies"]["guarded_source_inputs"]["request_context"] == context
        assert await reopened.user_engine_command(
            thread.thread_id, message.message_id, tenant_id=TENANT, owner_id=ACTOR,
        ) == command.as_dict()
    finally:
        reopened_repository.close()


@pytest.mark.asyncio
async def test_history_preserves_causal_memory_without_inheriting_optional_source_inputs(
    source_chat, monkeypatch,
):
    h = source_chat
    earlier, current = _record("earlier-turn"), _record("current-turn")
    _memory_reader(monkeypatch, earlier, current)
    first_request = h.request(context="Earlier turn context.", memory_references=[{
        "namespace": earlier.namespace, "memory_id": earlier.memory_id,
    }])
    thread, first, first_metadata = await _prepare(h, first_request)
    committed_thread, first = await h.authority.append_message(
        first, tenant_id=TENANT, owner_id=ACTOR,
        expected_thread_version=thread.version, execution_metadata=first_metadata,
    )
    first_command = checked_command(
        first_metadata, thread=committed_thread, user_message=first,
        tenant_id=TENANT, owner_id=ACTOR,
    )
    handoff = first_command.compiled_context
    next_thread, _assistant = await h.authority.commit_assistant_message(
        thread.thread_id, tenant_id=TENANT, owner_id=ACTOR,
        content="Canonical earlier assistant response.",
        idempotency_key="assistant:first-turn", expected_thread_version=committed_thread.version,
        causal_user_message_id=first.message_id,
        operation_id=first_command.operation.operation_id, ai_result_id="fixture:earlier-result",
        context_id=handoff.context_id, context_digest=handoff.context_digest,
        context_source_snapshot=handoff.source_snapshot,
        context_compiler_version=handoff.compiler_version,
    )
    second_request = h.request(
        idempotency_key="turn-2", expected_thread_version=next_thread.version,
        context="Current turn context.", memory_references=[{
            "namespace": current.namespace, "memory_id": current.memory_id,
        }],
    )
    thread, second, metadata = await _prepare(h, second_request)
    assert metadata["dependencies"]["memory"] == [_pin(earlier), _pin(current)]
    assert metadata["dependencies"]["guarded_source_inputs"] == {
        "schema": "skeleton.guarded-chat-source-inputs.v1",
        "request_context": "Current turn context.",
        "memory": [_pin(current)],
    }
    command = checked_command(
        metadata, thread=thread, user_message=second, tenant_id=TENANT, owner_id=ACTOR,
    )
    earlier_segment = memory_record_segment(earlier, tenant_id=TENANT, purpose="model-inference")
    current_segment = memory_record_segment(current, tenant_id=TENANT, purpose="model-inference")
    assert (earlier_segment.segment_id, earlier_segment.content_digest) not in command.compiled_context.source_snapshot
    assert (current_segment.segment_id, current_segment.content_digest) in command.compiled_context.source_snapshot


@pytest.mark.asyncio
@pytest.mark.parametrize("damage", ["schema", "unknown-field", "bool-version", "duplicate", "unbound-memory"])
async def test_prepared_admission_rejects_invalid_or_unbound_source_inputs_before_owner_reads(
    source_chat, monkeypatch, damage,
):
    h = source_chat
    selected = _record("admission")
    reads = _memory_reader(monkeypatch, selected)
    request = h.request(memory_references=[{
        "namespace": selected.namespace, "memory_id": selected.memory_id,
    }])
    _thread, _message, prepared = await _prepare(h, request)
    metadata = copy.deepcopy(prepared)
    bound = metadata["dependencies"]["guarded_source_inputs"]
    if damage == "schema":
        bound["schema"] = "undeclared-source-binding"
    elif damage == "unknown-field":
        bound["authority"] = "client-supplied"
    elif damage == "bool-version":
        bound["memory"][0]["version"] = True
    elif damage == "duplicate":
        bound["memory"].append(copy.deepcopy(bound["memory"][0]))
    else:
        metadata["dependencies"]["memory"] = []
    reads.clear()
    with pytest.raises(EngineProtocolError):
        await assert_current_dependencies(
            metadata, user=h.user, tenant_id=TENANT, owner_id=ACTOR, authority=h.authority,
        )
    assert reads == []
