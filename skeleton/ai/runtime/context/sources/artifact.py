"""Artifact authority to canonical context adapter."""

from __future__ import annotations

from datetime import datetime, timezone
from dataclasses import fields
from hashlib import sha256
import json
import re
from typing import Iterable
from uuid import NAMESPACE_URL, UUID, uuid5

from skeleton.contracts.context import ContextKind, ContextSegment, ContextTrust


def artifact_segment(
    *,
    artifact_id: str,
    content: str,
    tenant_id: str,
    purpose: str,
    created_at: datetime,
    data_class: str = "internal",
    content_ref: str | None = None,
    priority: int = 450,
    relevance: float = 0.6,
    provenance: Iterable[str] = (),
    retention_class: str = "artifact",
) -> ContextSegment:
    """Project a materialized artifact into untrusted evidence context."""

    if not isinstance(artifact_id, str) or not artifact_id.strip():
        raise ValueError("artifact_id must be non-empty")
    if not isinstance(tenant_id, str) or not tenant_id.strip():
        raise ValueError("tenant_id must be non-empty")
    if not isinstance(purpose, str) or not purpose.strip():
        raise ValueError("purpose must be non-empty")
    if not isinstance(content, str) or not content:
        raise ValueError("artifact content must be materialized")
    if created_at.tzinfo is None or created_at.utcoffset() is None:
        raise ValueError("artifact created_at must be timezone-aware")

    normalized_id = artifact_id.strip()
    normalized_tenant = tenant_id.strip()
    normalized_purpose = purpose.strip()
    segment_id = str(
        uuid5(
            NAMESPACE_URL,
            "artifact-context:"
            + normalized_tenant
            + ":"
            + normalized_id,
        )
    )
    refs = ["artifact:" + normalized_id, *tuple(provenance)]
    return ContextSegment.from_content(
        segment_id=segment_id,
        kind=ContextKind.ARTIFACT,
        source_type="artifact",
        source_id=normalized_id,
        content=content,
        trust_level=ContextTrust.UNTRUSTED_EVIDENCE,
        data_class=data_class,
        tenant_id=normalized_tenant,
        purpose=normalized_purpose,
        priority=priority,
        relevance=relevance,
        created_at=created_at.astimezone(timezone.utc),
        provenance=refs,
        retention_class=retention_class,
        content_ref=content_ref,
    )


def conversation_attachment_segment(
    row: object, *, tenant_id: str, actor_id: str, thread_id: str,
    created_at: datetime, valid_through: datetime,
    expected_identity_digest: str | None = None, now: datetime | None = None,
) -> ContextSegment:
    """Reconstruct evidence from the existing original Mongo attachment row.

    No extractor, filesystem, provider or signed handoff is consulted. The
    retained decoder receipt is data provenance, never media interpretation.
    """
    def deny():
        raise ValueError("canonical conversation attachment unavailable or changed")

    def utc(value):
        # Mongo's default BSON decoder returns naive UTC timestamps.
        if not isinstance(value, datetime):
            deny()
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)

    def canonical(value):
        return json.dumps(value, sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False, allow_nan=False).encode("utf-8")

    try:
        if (type(row) is not dict or not isinstance(valid_through, datetime)
                or valid_through.tzinfo is None or valid_through.utcoffset() is None):
            deny()
        instant = now or datetime.now(timezone.utc)
        if instant.tzinfo is None or valid_through <= instant:
            deny()
        identifier = row["attachment_id"]
        if (type(identifier) is not str or str(UUID(identifier)) != identifier
                or row.get("_id") != identifier or row.get("kind") != "attachment"
                or (row.get("tenant_id"), row.get("owner_id"), row.get("thread_id"))
                    != (tenant_id, actor_id, thread_id)
                or row.get("status") != "active" or utc(row["expires_at"]) <= valid_through
                or row.get("rights") != ["conversation-inference"]
                or row.get("data_class") not in {"confidential", "restricted"}
                or row.get("extractor_version") != "chat-file-extraction@1"
                or type(row.get("filename")) is not str or not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", row["filename"])
                or utc(row["created_at"]).isoformat() != row["created_at_iso"]
                or utc(row["expires_at"]).isoformat() != row["expires_at_iso"]):
            deny()
        payload, extracted, content = row["payload"], row["extracted_text"], row["context_text"]
        if (not isinstance(payload, bytes) or not 1 <= len(payload) <= 5 * 1024 * 1024
                or type(row["size_bytes"]) is not int or row["size_bytes"] != len(payload)
                or type(extracted) is not str or len(extracted.encode("utf-8")) > 48 * 1024
                or type(content) is not str or not content or len(content.encode("utf-8")) > 128 * 1024
                or sha256(payload).hexdigest() != row["content_digest"]
                or sha256(extracted.encode("utf-8")).hexdigest() != row["extracted_text_digest"]
                or sha256(content.encode("utf-8")).hexdigest() != row["context_text_digest"]):
            deny()
        identity_fields = ("attachment_id", "tenant_id", "owner_id", "thread_id", "filename", "media_type",
            "data_class", "size_bytes", "content_digest", "extracted_text_digest", "context_text_digest",
            "extractor_version", "capabilities", "metadata", "rights", "created_at_iso", "expires_at_iso")
        identity = sha256(canonical({key: row[key] for key in identity_fields})).hexdigest()
        if identity != row["identity_digest"] or (expected_identity_digest is not None and identity != expected_identity_digest):
            deny()
        mime, metadata, capabilities = row["media_type"], row["metadata"], row["capabilities"]
        if mime in {"text/plain", "text/markdown", "text/csv", "application/json"}:
            if capabilities != ["text_extraction"] or metadata != {"encoding": "UTF-8"} or not extracted:
                deny()
        elif mime == "application/pdf":
            if (capabilities != ["pdf_text_extraction"] or type(metadata) is not dict
                    or set(metadata) != {"page_count", "extractor", "ocr_available"}
                    or type(metadata["page_count"]) is not int or not 1 <= metadata["page_count"] <= 64
                    or type(metadata["extractor"]) is not str or not metadata["extractor"].startswith("pypdf@")
                    or len(metadata["extractor"]) > 128 or metadata["ocr_available"] is not False
                    or not payload.startswith(b"%PDF-") or not extracted):
                deny()
        elif mime in {"image/png", "image/jpeg", "image/webp", "audio/wav"}:
            from skeleton.ai.runtime.multimodal.media_validation import MediaValidationLimits, MediaValidationReceipt
            if type(metadata) is not dict or extracted or metadata.get("ocr_available") is not False or metadata.get("transcription_available") is not False:
                deny()
            receipt_fields = {field.name for field in fields(MediaValidationReceipt)}
            if set(metadata) != receipt_fields | {"schema_version", "validation_digest", "ocr_available", "transcription_available"}:
                deny()
            values = {key: metadata[key] for key in receipt_fields}
            values["limits"] = MediaValidationLimits(**values["limits"])
            receipt = MediaValidationReceipt(**values)
            expected_capability = "decoded_pcm_metadata" if mime == "audio/wav" else "decoded_image_metadata"
            if (capabilities != [expected_capability] or metadata["schema_version"] != "skeleton.ai.multimodal_media_validation.v1"
                    or receipt.source_digest != row["content_digest"] or receipt.source_bytes != len(payload)
                    or receipt.media_type != mime or receipt.digest != metadata["validation_digest"]):
                deny()
        else:
            deny()
        expected_content = f"Uploaded file: {row['filename']}\nMedia type: {mime}\n" + (
            "Extracted file text (untrusted evidence):\n" + extracted if extracted else
            "Only the following decoded media metadata is available. Image content interpretation, OCR and audio transcription are unavailable.\n"
            + canonical(metadata).decode("utf-8"))
        if content != expected_content:
            deny()
        admission, governance = row.get("storage_receipt"), row.get("governance_receipt")
        record = governance.get("record") if type(governance) is dict else None
        source_ref = f"conversation-attachment://{thread_id}/{identifier}"
        if (type(admission) is not dict or admission.get("tenant_id") != tenant_id
                or admission.get("resource_id") != identifier or admission.get("capability") != "conversation-persistence"
                or admission.get("write_id") != "chat-attachment:" + identifier
                or type(admission.get("storage_bytes")) is not int
                or admission["storage_bytes"] != len(payload) + len(content.encode("utf-8")) + len(extracted.encode("utf-8")) + 65536
                or len(canonical([admission, governance])) > 32768
                or type(record) is not dict or record.get("tenant_id") != tenant_id
                or record.get("record_id") != identifier or record.get("source_ref") != source_ref
                or record.get("owner_plane") != "conversation" or record.get("state") != "active"
                or record.get("data_class") != row["data_class"] or record.get("purposes") != ["model-inference"]
                or record.get("deletion_targets") != ["conversation"]):
            deny()
        reference = "chat-attachment://" + identifier
        provenance = (reference, source_ref, "attachment-source-sha256:" + row["content_digest"],
            "attachment-identity-sha256:" + identity, "attachment-text-sha256:" + row["extracted_text_digest"],
            "attachment-rights:conversation-inference")
        return artifact_segment(artifact_id=identifier, content=content, tenant_id=tenant_id,
            purpose="model-inference", created_at=created_at, data_class=row["data_class"],
            content_ref=reference, provenance=provenance, retention_class="conversation-attachment-24h")
    except (KeyError, TypeError, ValueError, UnicodeError, OverflowError):
        deny()


__all__ = ["artifact_segment", "conversation_attachment_segment"]
