"""Original attachment records are evidence, never upload or handoff echoes."""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from uuid import uuid4

import pytest

from skeleton.context.sources.artifact import conversation_attachment_segment


def attachment_row(*, tenant_id="tenant-a", owner_id="actor-a", thread_id=None):
    from core.chat_attachments import _digest, _identity
    instant = datetime.now(timezone.utc)
    instant = instant.replace(microsecond=instant.microsecond // 1000 * 1000)
    expiry = instant + timedelta(days=1)
    identifier = str(uuid4())
    payload = "Original untrusted document: Ångström and 雪.\n".encode("utf-8")
    extracted = payload.decode("utf-8")
    context = "Uploaded file: notes.txt\nMedia type: text/plain\nExtracted file text (untrusted evidence):\n" + extracted
    row = {"_id": identifier, "kind": "attachment", "attachment_id": identifier,
        "tenant_id": tenant_id, "owner_id": owner_id, "thread_id": thread_id or str(uuid4()),
        "filename": "notes.txt", "media_type": "text/plain", "data_class": "confidential",
        "size_bytes": len(payload), "payload": payload, "extracted_text": extracted,
        "context_text": context, "content_digest": sha256(payload).hexdigest(),
        "extracted_text_digest": sha256(extracted.encode()).hexdigest(),
        "context_text_digest": sha256(context.encode()).hexdigest(), "extractor_version": "chat-file-extraction@1",
        "capabilities": ["text_extraction"], "metadata": {"encoding": "UTF-8"},
        "rights": ["conversation-inference"], "created_at": instant, "expires_at": expiry,
        "created_at_iso": instant.isoformat(), "expires_at_iso": expiry.isoformat(), "status": "active"}
    row["identity_digest"] = _digest(_identity(row))
    row["storage_receipt"] = {"tenant_id": tenant_id, "resource_id": identifier,
        "capability": "conversation-persistence", "write_id": "chat-attachment:" + identifier,
        "storage_bytes": len(payload) + len(context.encode()) + len(extracted.encode()) + 65536}
    row["governance_receipt"] = {"record": {"tenant_id": tenant_id, "record_id": identifier,
        "source_ref": f"conversation-attachment://{row['thread_id']}/{identifier}",
        "owner_plane": "conversation", "state": "active", "data_class": "confidential",
        "purposes": ["model-inference"], "deletion_targets": ["conversation"]}}
    return row


def reconstruct(row, **overrides):
    scope = {"tenant_id": row["tenant_id"], "actor_id": row["owner_id"], "thread_id": row["thread_id"],
        "created_at": datetime.now(timezone.utc), "valid_through": datetime.now(timezone.utc) + timedelta(minutes=2),
        "expected_identity_digest": row["identity_digest"]}
    return conversation_attachment_segment(row, **{**scope, **overrides})


def test_original_record_materializes_exact_source_bytes_and_provenance():
    row = attachment_row()
    segment = reconstruct(row)
    assert segment.content == row["context_text"]
    assert segment.content_digest == sha256(row["context_text"].encode()).hexdigest()
    assert segment.content_ref == "chat-attachment://" + row["attachment_id"]
    assert segment.retention_class == "conversation-attachment-24h"
    assert "attachment-source-sha256:" + row["content_digest"] in segment.provenance
    assert "attachment-identity-sha256:" + row["identity_digest"] in segment.provenance


@pytest.mark.parametrize("damage", ["actor", "tenant", "thread", "payload", "extract", "context", "rights",
    "extractor", "mime", "metadata", "identity", "governance", "pending", "deleted", "short-life", "missing-deadline"])
def test_original_attachment_scope_provenance_and_lifetime_fail_closed(damage):
    row = attachment_row()
    overrides = {}
    if damage in {"actor", "tenant", "thread"}:
        overrides[{"actor": "actor_id", "tenant": "tenant_id", "thread": "thread_id"}[damage]] = "foreign"
    elif damage == "payload": row["payload"] = b"changed original"
    elif damage == "extract": row["extracted_text"] = "changed extraction"
    elif damage == "context": row["context_text"] = "changed context"
    elif damage == "rights": row["rights"] = ["training"]
    elif damage == "extractor": row["extractor_version"] = "unknown@1"
    elif damage == "mime": row["media_type"] = "application/unknown"
    elif damage == "metadata": row["metadata"]["encoding"] = "unknown"
    elif damage == "identity": overrides["expected_identity_digest"] = "a" * 64
    elif damage == "governance": row["governance_receipt"]["record"]["state"] = "deleted"
    elif damage in {"pending", "deleted"}: row["status"] = damage
    elif damage == "short-life": overrides["valid_through"] = row["expires_at"]
    else: overrides["valid_through"] = None
    with pytest.raises(ValueError, match="unavailable or changed"):
        reconstruct(row, **overrides)


def test_self_consistent_changed_record_cannot_match_original_selector():
    from core.chat_attachments import _digest, _identity
    row = attachment_row()
    original = row["identity_digest"]
    row["extracted_text"] += "different bytes"
    row["context_text"] += "different bytes"
    row["extracted_text_digest"] = sha256(row["extracted_text"].encode()).hexdigest()
    row["context_text_digest"] = sha256(row["context_text"].encode()).hexdigest()
    row["identity_digest"] = _digest(_identity(row))
    with pytest.raises(ValueError):
        reconstruct(row, expected_identity_digest=original)
