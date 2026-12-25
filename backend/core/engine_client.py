"""Backend client for the canonical Skeleton cognitive-execution engine.

This module is an application-boundary client only.  It does not own provider
credentials, provider transports, execution persistence, or tool authority.

The backend may construct a request-bound delegated capability and submit a
fully compiled immutable ContextEnvelope to the engine service.  Once an engine
URL is configured, transport failures are fail-closed: callers must not execute
a second local provider request as a fallback because doing so would violate
idempotency, budget and credential-ownership guarantees.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import ipaddress
import json
import math
import os
import re
from skeleton.contracts.runtime_optimization import validate_runtime_policy_patch
from time import monotonic
from typing import Any, Mapping, Sequence
from urllib.parse import quote

import httpx

from skeleton.api.engine_authority import DelegatedAuthority, engine_request_binding
from skeleton.api.engine_service import (
    EngineContextHandoff,
    EngineExecutionCommand,
)
from skeleton.contracts.ai_execution import AIExecutionRequest, execution_failure_code
from skeleton.contracts.context import ContextEnvelope
from skeleton.contracts.memory_record import MemoryKind
from skeleton.context.compiler import project_provider_context
from skeleton.contracts.operation import OperationEnvelope
from skeleton.provider_contract import ProviderToolDefinition


class EngineClientError(RuntimeError):
    """Base application-side engine boundary failure."""


class EngineUnavailableError(EngineClientError):
    """The engine boundary could not be reached safely."""


class EngineProtocolError(EngineClientError):
    """The engine returned a malformed or incompatible payload."""


class EngineConflictError(EngineClientError):
    """The engine rejected an idempotency or state conflict."""


class EngineNotFoundError(EngineProtocolError):
    """The requested engine resource does not exist."""


class EngineAuthorizationError(EngineClientError):
    """The engine rejected delegated authority."""


class EngineRequestRejectedError(EngineProtocolError):
    """A bounded control update failed canonical engine policy validation."""


def _bounded_engine_json(content: bytearray) -> dict[str, Any]:
    """Decode one bounded engine envelope without ambiguous scalar identities."""

    def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        value: dict[str, Any] = {}
        for key, item in pairs:
            if not key.isascii() and any(0xD800 <= ord(character) <= 0xDFFF for character in key):
                raise ValueError("invalid Unicode engine envelope key")
            if key in value:
                raise ValueError("duplicate engine envelope key")
            value[key] = item
        return value

    def reject_constant(_value: str) -> None:
        raise ValueError("non-finite engine constant")

    def finite_float(value: str) -> float:
        number = float(value)
        if not math.isfinite(number):
            raise ValueError("non-finite engine number")
        return number

    try:
        payload = json.loads(
            content.decode("utf-8"),
            object_pairs_hook=unique_object,
            parse_constant=reject_constant,
            parse_float=finite_float,
        )
    except (ValueError, UnicodeError, RecursionError, OverflowError) as exc:
        raise EngineProtocolError("engine returned invalid finite UTF-8 JSON") from exc
    if not isinstance(payload, dict):
        raise EngineProtocolError("engine response must be an object")
    pending = [(payload, 0)]
    nodes = 0
    while pending:
        item, depth = pending.pop()
        nodes += 1
        if depth > 96 or nodes > 262_144:
            raise EngineProtocolError("engine response exceeds its structure bound")
        if (
            isinstance(item, str)
            and not item.isascii()
            and any(0xD800 <= ord(character) <= 0xDFFF for character in item)
        ):
            raise EngineProtocolError("engine response contains invalid Unicode")
        if isinstance(item, dict):
            if nodes + len(pending) + len(item) > 262_144:
                raise EngineProtocolError("engine response exceeds its structure bound")
            pending.extend((child, depth + 1) for child in item.values())
        elif isinstance(item, list):
            if nodes + len(pending) + len(item) > 262_144:
                raise EngineProtocolError("engine response exceeds its structure bound")
            pending.extend((child, depth + 1) for child in item)
    return payload


class EngineExecutionFailed(EngineClientError):
    """A submitted engine execution reached a non-success terminal state."""

    def __init__(
        self,
        message: str,
        *,
        execution_id: str,
        status: str,
        failure_code: str | None = None,
        result: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.execution_id = execution_id
        self.status = status
        self.failure_code = failure_code
        self.result = None if result is None else dict(result)


def _text(value: object, field: str, *, maximum: int = 2048) -> str:
    if not isinstance(value, str) or not value.strip():
        raise EngineProtocolError(f"{field} must be non-empty text")
    normalized = value.strip()
    if normalized != value:
        raise EngineProtocolError(f"{field} must be normalized")
    if len(normalized) > maximum:
        raise EngineProtocolError(f"{field} exceeds maximum length")
    return normalized


def _positive_float(value: object, field: str, *, maximum: float) -> float:
    if isinstance(value, bool):
        raise EngineProtocolError(f"{field} must be numeric")
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise EngineProtocolError(f"{field} must be numeric") from exc
    if not math.isfinite(result) or result <= 0 or result > maximum:
        raise EngineProtocolError(f"{field} is outside allowed range")
    return result


def _positive_int(value: object, field: str, *, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise EngineProtocolError(f"{field} must be an integer")
    if value < 1 or value > maximum:
        raise EngineProtocolError(f"{field} is outside allowed range")
    return value


def _aware(value: datetime, field: str) -> datetime:
    if not isinstance(value, datetime):
        raise EngineProtocolError(f"{field} must be a datetime")
    if value.tzinfo is None or value.utcoffset() is None:
        raise EngineProtocolError(f"{field} must be timezone-aware")
    return value.astimezone(timezone.utc)


def _json_object(value: object, field: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise EngineProtocolError(f"{field} must be an object")
    return dict(value)


def _header_text(value: object, field: str, *, minimum: int = 1, maximum: int = 512) -> str:
    """Allow only bounded, visible ASCII in delegated authority fields."""
    if (
        not isinstance(value, str)
        or not minimum <= len(value) <= maximum
        or not re.fullmatch(r"[!-~]+", value)
    ):
        raise EngineProtocolError(f"{field} must contain {minimum} to {maximum} visible ASCII characters")
    return value


def normalise_engine_origin(raw: str) -> str:
    """Admit a single HTTP(S) authority before any URL or header normalization."""
    # Match the entire original spelling. Generic URL parsers can discard
    # controls, empty query delimiters and text after an IPv6 closing bracket.
    error = "engine base_url must be an HTTP(S) origin without credentials or paths"
    if not isinstance(raw, str) or len(raw) > 4096:
        raise EngineProtocolError(error)
    match = re.fullmatch(
        r"(https?)://(\[[0-9a-f:.]+\]|[a-z0-9.-]{1,253})(?::([1-9][0-9]{0,4}))?/?",
        raw, re.ASCII | re.IGNORECASE,
    )
    if not match:
        raise EngineProtocolError(error)
    scheme, host, port = match.groups()
    if port is not None and int(port) > 65535:
        raise EngineProtocolError(error)
    host = host.lower()
    try:
        if host.startswith("["):
            host = f"[{ipaddress.IPv6Address(host[1:-1]).compressed}]"
        elif all(re.fullmatch(r"[0-9]+|0x[0-9a-f]+", label) for label in host.split(".")):
            # Never delegate ambiguous short, octal or hex forms to the resolver.
            host = str(ipaddress.IPv4Address(host))
        elif any(
            not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
            for label in host.split(".")
        ):
            raise EngineProtocolError(error)
    except ipaddress.AddressValueError:
        raise EngineProtocolError(error) from None
    return f"{scheme.lower()}://{host}" + (f":{port}" if port else "")


@dataclass(frozen=True, slots=True)
class EngineClientConfig:
    """Bounded application-side engine transport configuration."""

    base_url: str
    service_token: str | None = field(default=None, repr=False)
    service_principal: str = "codedock-backend"
    request_timeout_s: float = 15.0
    poll_interval_s: float = 0.05
    execution_timeout_s: float = 120.0
    max_response_bytes: int = 4 * 1024 * 1024
    max_media_response_bytes: int = 48 * 1024 * 1024
    max_poll_attempts: int = 2400

    def __post_init__(self) -> None:
        object.__setattr__(self, "base_url", normalise_engine_origin(self.base_url))
        if self.service_token is not None:
            _header_text(self.service_token, "engine service token", minimum=32, maximum=4096)
        _header_text(self.service_principal, "service_principal")
        object.__setattr__(
            self,
            "request_timeout_s",
            _positive_float(
                self.request_timeout_s,
                "request_timeout_s",
                maximum=300.0,
            ),
        )
        object.__setattr__(
            self,
            "poll_interval_s",
            _positive_float(
                self.poll_interval_s,
                "poll_interval_s",
                maximum=10.0,
            ),
        )
        object.__setattr__(
            self,
            "execution_timeout_s",
            _positive_float(
                self.execution_timeout_s,
                "execution_timeout_s",
                maximum=86_400.0,
            ),
        )
        object.__setattr__(
            self,
            "max_response_bytes",
            _positive_int(
                self.max_response_bytes,
                "max_response_bytes",
                maximum=64 * 1024 * 1024,
            ),
        )
        object.__setattr__(
            self,
            "max_media_response_bytes",
            _positive_int(
                self.max_media_response_bytes,
                "max_media_response_bytes",
                maximum=128 * 1024 * 1024,
            ),
        )
        object.__setattr__(
            self,
            "max_poll_attempts",
            _positive_int(
                self.max_poll_attempts,
                "max_poll_attempts",
                maximum=1_000_000,
            ),
        )

    @classmethod
    def from_env(cls) -> "EngineClientConfig | None":
        raw_url = os.getenv("SKELETON_INTERNAL_URL")
        if not raw_url:
            return None
        raw_token = os.getenv("SKL_ENGINE_SERVICE_TOKEN")
        if raw_token is None or not raw_token.strip():
            raise EngineProtocolError("engine service token is required when engine URL is configured")
        try:
            return cls(
                base_url=raw_url,
                service_token=raw_token,
                service_principal=os.getenv("SKL_ENGINE_SERVICE_PRINCIPAL", "codedock-backend"),
                request_timeout_s=float(os.getenv("SKELETON_ENGINE_REQUEST_TIMEOUT_S", "15")),
                poll_interval_s=float(os.getenv("SKELETON_ENGINE_POLL_INTERVAL_S", "0.05")),
                execution_timeout_s=float(os.getenv("SKELETON_ENGINE_EXECUTION_TIMEOUT_S", "120")),
                max_response_bytes=int(
                    os.getenv(
                        "SKELETON_ENGINE_MAX_RESPONSE_BYTES",
                        str(4 * 1024 * 1024),
                    )
                ),
                max_media_response_bytes=int(
                    os.getenv(
                        "SKELETON_ENGINE_MAX_MEDIA_RESPONSE_BYTES",
                        str(48 * 1024 * 1024),
                    )
                ),
                max_poll_attempts=int(os.getenv("SKELETON_ENGINE_MAX_POLL_ATTEMPTS", "2400")),
            )
        except (TypeError, ValueError) as exc:
            raise EngineProtocolError("engine environment configuration is invalid") from exc


@dataclass(frozen=True, slots=True)
class EngineContextBinding:
    """Non-content durable context lineage returned by the engine."""

    operation_id: str
    execution_id: str
    turn_id: str
    tenant_id: str
    actor_id: str
    context_id: str
    context_digest: str
    compiler_version: str
    source_snapshot: tuple[tuple[str, str], ...]
    data_class: str
    purpose: str
    handoff_digest: str
    capability: str
    idempotency_key: str
    trace_id: str

    @classmethod
    def from_payload(
        cls,
        payload: Mapping[str, Any],
        *,
        expected_execution_id: str,
        expected_actor_id: str,
        expected_tenant_id: str,
    ) -> "EngineContextBinding":
        body = _json_object(payload, "handoff_binding")
        execution_id = _text(
            body.get("execution_id"),
            "handoff_binding.execution_id",
            maximum=192,
        )
        if execution_id != expected_execution_id:
            raise EngineProtocolError("handoff binding execution identity mismatch")
        actor_id = _text(
            body.get("actor_id"),
            "handoff_binding.actor_id",
            maximum=512,
        )
        tenant_id = _text(
            body.get("tenant_id"),
            "handoff_binding.tenant_id",
            maximum=512,
        )
        if actor_id != expected_actor_id or tenant_id != expected_tenant_id:
            raise EngineProtocolError("handoff binding actor/tenant identity mismatch")
        context_digest = _text(
            body.get("context_digest"),
            "handoff_binding.context_digest",
            maximum=64,
        )
        handoff_digest = _text(
            body.get("handoff_digest"),
            "handoff_binding.handoff_digest",
            maximum=64,
        )
        for name, digest in (
            ("context_digest", context_digest),
            ("handoff_digest", handoff_digest),
        ):
            if len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest):
                raise EngineProtocolError(f"handoff binding {name} is not lowercase sha256")

        raw_snapshot = body.get("source_snapshot")
        if not isinstance(raw_snapshot, list) or not raw_snapshot:
            raise EngineProtocolError("handoff binding source_snapshot is missing")
        snapshot: list[tuple[str, str]] = []
        seen: set[str] = set()
        for index, raw in enumerate(raw_snapshot):
            if not isinstance(raw, list) or len(raw) != 2:
                raise EngineProtocolError(f"handoff binding source_snapshot[{index}] is invalid")
            segment_id = _text(
                raw[0],
                f"handoff binding source_snapshot[{index}].segment_id",
                maximum=512,
            )
            digest = _text(
                raw[1],
                f"handoff binding source_snapshot[{index}].digest",
                maximum=64,
            )
            if segment_id in seen or len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest):
                raise EngineProtocolError("handoff binding source snapshot is invalid")
            seen.add(segment_id)
            snapshot.append((segment_id, digest))

        data_class = _text(
            body.get("data_class"),
            "handoff_binding.data_class",
            maximum=32,
        ).lower()
        if data_class not in {
            "public",
            "internal",
            "confidential",
            "restricted",
        }:
            raise EngineProtocolError("handoff binding data_class is invalid")
        return cls(
            operation_id=_text(
                body.get("operation_id"),
                "handoff_binding.operation_id",
                maximum=192,
            ),
            execution_id=execution_id,
            turn_id=_text(
                body.get("turn_id"),
                "handoff_binding.turn_id",
                maximum=512,
            ),
            tenant_id=tenant_id,
            actor_id=actor_id,
            context_id=_text(
                body.get("context_id"),
                "handoff_binding.context_id",
                maximum=192,
            ),
            context_digest=context_digest,
            compiler_version=_text(
                body.get("compiler_version"),
                "handoff_binding.compiler_version",
                maximum=128,
            ),
            source_snapshot=tuple(snapshot),
            data_class=data_class,
            purpose=_text(
                body.get("purpose"),
                "handoff_binding.purpose",
                maximum=256,
            ),
            handoff_digest=handoff_digest,
            capability=_text(
                body.get("capability"),
                "handoff_binding.capability",
                maximum=256,
            ),
            idempotency_key=_text(
                body.get("idempotency_key"),
                "handoff_binding.idempotency_key",
                maximum=1024,
            ),
            trace_id=_text(
                body.get("trace_id"),
                "handoff_binding.trace_id",
                maximum=512,
            ),
        )


@dataclass(frozen=True, slots=True)
class EngineTerminalResult:
    """Normalized terminal result returned to application routes."""

    operation_id: str
    execution_id: str
    status: str
    final_output: str
    usage: Mapping[str, Any]
    verification: str | None
    verification_receipt: Mapping[str, Any] | None
    evidence_refs: tuple[str, ...]
    provider_receipts: tuple[str, ...]
    tool_receipts: tuple[str, ...]
    memory_refs: tuple[str, ...]
    artifact_refs: tuple[str, ...]
    stream_terminal_event: str | None

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> "EngineTerminalResult":
        body = _json_object(payload, "result")
        status = _text(body.get("status"), "result.status", maximum=64)
        if status not in {"completed", "degraded", "failed", "cancelled"}:
            raise EngineProtocolError("engine result status is not terminal")
        operation_id = _text(body.get("operation_id"), "result.operation_id", maximum=192)
        execution_id = _text(body.get("execution_id"), "result.execution_id", maximum=192)
        if status != "completed":
            _json_object(body.get("usage", {}), "result.usage")
            failure_code = execution_failure_code(body)
            raise EngineExecutionFailed(
                "engine execution did not complete successfully"
                + (" (" + failure_code + ")" if failure_code else ""),
                execution_id=execution_id,
                status=status,
                failure_code=failure_code,
                result=body,
            )
        final_output = body.get("final_output")
        if not isinstance(final_output, str) or not final_output.strip():
            raise EngineProtocolError("completed engine result is missing final_output")
        verification_receipt = body.get("verification_receipt")
        if verification_receipt is not None and not isinstance(
            verification_receipt,
            Mapping,
        ):
            raise EngineProtocolError("engine verification_receipt must be an object")

        def refs(field: str) -> tuple[str, ...]:
            raw = body.get(field, [])
            if not isinstance(raw, list) or any(
                not isinstance(item, str) or not item.strip() for item in raw
            ):
                raise EngineProtocolError(f"engine result {field} must be a string list")
            return tuple(dict.fromkeys(item.strip() for item in raw))

        return cls(
            operation_id=operation_id,
            execution_id=execution_id,
            status=status,
            final_output=final_output.strip(),
            usage=_json_object(body.get("usage", {}), "result.usage"),
            verification=(
                None
                if body.get("verification") is None
                else _text(
                    body.get("verification"),
                    "result.verification",
                    maximum=4096,
                )
            ),
            verification_receipt=(None if verification_receipt is None else dict(verification_receipt)),
            evidence_refs=refs("evidence_refs"),
            provider_receipts=refs("provider_receipts"),
            tool_receipts=refs("tool_receipts"),
            memory_refs=refs("memory_refs"),
            artifact_refs=refs("artifact_refs"),
            stream_terminal_event=(
                None
                if body.get("stream_terminal_event") is None
                else _text(
                    body.get("stream_terminal_event"),
                    "result.stream_terminal_event",
                    maximum=4096,
                )
            ),
        )


def command_from_context(
    *,
    context: ContextEnvelope,
    actor_id: str,
    capability: str,
    idempotency_key: str,
    instructions: str,
    prompt: str,
    objective: str | None = None,
    verification_profile: str = "evidence_required",
    history: Sequence[Mapping[str, str]] = (),
    service_principal: str = "codedock-backend",
    created_at: datetime | None = None,
    deadline: datetime | None = None,
    trace_id: str | None = None,
    max_model_turns: int = 4,
    max_output_tokens: int | None = None,
    provider_id: str | None = None,
    model_id: str | None = None,
    temperature: float | None = None,
    max_tool_calls: int = 1,
    max_repeat_tool_batches: int = 1,
    tools: Sequence[ProviderToolDefinition] = (),
    tool_choice: str | None = None,
    specific_tool_id: str | None = None,
    context_seed_refs: Sequence[str] = (),
    memory_write_intent: Mapping[str, Any] | None = None,
    structured_output_schema: Mapping[str, Any] | None = None,
    cooperation: Mapping[str, Any] | None = None,
) -> EngineExecutionCommand:
    """Build a digest-bound engine command from one immutable context snapshot."""

    if not isinstance(context, ContextEnvelope):
        raise TypeError("context must be ContextEnvelope")
    normalized_cooperation = None
    if cooperation is not None:
        from skeleton.intelligence.cooperation import normalize_cooperation_policy, cooperation_stages

        try:
            normalized_cooperation = normalize_cooperation_policy(cooperation)
        except (TypeError, ValueError) as exc:
            raise EngineProtocolError("cooperation policy is invalid") from exc
        if tools:
            raise EngineProtocolError("cooperative text review cannot execute tools")
        max_model_turns = max(
            _positive_int(max_model_turns, "max_model_turns", maximum=64),
            len(cooperation_stages(normalized_cooperation)),
        )
    actor = _text(actor_id, "actor_id", maximum=512)
    cap = _text(capability, "capability", maximum=256)
    idem = _text(idempotency_key, "idempotency_key", maximum=1024)
    principal = _text(
        service_principal,
        "service_principal",
        maximum=512,
    )
    projection = project_provider_context(context)
    projected_instructions = projection.instructions.strip()
    instruction_text = _text(
        (projected_instructions if projected_instructions else str(instructions).strip()),
        "instructions",
        maximum=1_000_000,
    )
    projected_prompt = projection.prompt.strip()
    prompt_text = _text(
        (projected_prompt if projected_prompt else str(prompt).strip()),
        "prompt",
        maximum=1_000_000,
    )
    objective_text = _text(
        (
            str(objective).strip()
            if objective is not None
            else (
                prompt_text
                if len(prompt_text) <= 65_536
                else "Execute canonical context turn " + context.turn_id
            )
        ),
        "objective",
        maximum=65_536,
    )
    profile = _text(
        str(verification_profile).strip(),
        "verification_profile",
        maximum=64,
    )
    if profile not in {"evidence_required", "assistant_proposal"}:
        raise EngineProtocolError("verification_profile is unsupported")
    if profile == "assistant_proposal" and cap not in {
        "assistant.chat",
        "assistant.compat",
    }:
        raise EngineProtocolError("assistant_proposal verification requires assistant capability")
    started = _aware(
        created_at or datetime.now(timezone.utc),
        "created_at",
    )
    due = _aware(
        deadline or (started + timedelta(seconds=120)),
        "deadline",
    )
    if due <= started:
        raise EngineProtocolError("deadline must be later than created_at")
    if due - started > timedelta(days=1):
        raise EngineProtocolError("engine execution deadline exceeds hard limit")

    normalized_tools: list[ProviderToolDefinition] = []
    seen_tool_ids: set[str] = set()
    for index, tool in enumerate(tools):
        if not isinstance(tool, ProviderToolDefinition):
            raise EngineProtocolError(f"tools[{index}] must be ProviderToolDefinition")
        if tool.tool_id in seen_tool_ids:
            raise EngineProtocolError("tools contain duplicate tool_id")
        seen_tool_ids.add(tool.tool_id)
        normalized_tools.append(tool)
        if len(normalized_tools) > 256:
            raise EngineProtocolError("tools exceed maximum count")

    resolved_tool_choice = (
        ("auto" if normalized_tools else "none")
        if tool_choice is None
        else _text(
            str(tool_choice).strip().lower(),
            "tool_choice",
            maximum=32,
        )
    )
    if resolved_tool_choice not in {
        "none",
        "auto",
        "required",
        "specific",
    }:
        raise EngineProtocolError("tool_choice is unsupported")
    if not normalized_tools and resolved_tool_choice != "none":
        raise EngineProtocolError("tool_choice requires at least one offered tool")
    if normalized_tools and resolved_tool_choice == "none":
        raise EngineProtocolError("offered tools require an executable tool_choice")
    normalized_specific_tool_id = (
        None
        if specific_tool_id is None
        else _text(
            str(specific_tool_id).strip(),
            "specific_tool_id",
            maximum=512,
        )
    )
    if resolved_tool_choice == "specific":
        if normalized_specific_tool_id is None:
            raise EngineProtocolError("specific tool choice requires specific_tool_id")
        if normalized_specific_tool_id not in seen_tool_ids:
            raise EngineProtocolError("specific_tool_id is not offered")
    elif normalized_specific_tool_id is not None:
        raise EngineProtocolError("specific_tool_id requires tool_choice='specific'")
    if profile == "assistant_proposal" and normalized_tools:
        raise EngineProtocolError("assistant_proposal verification requires tool-free execution")

    context_data_class = max(
        (segment.data_class for segment in context.selected_segments),
        default="internal",
        key=("public", "internal", "confidential", "restricted").index,
    )

    normalized_memory_intent: dict[str, Any] | None = None
    if memory_write_intent is not None:
        intent = _json_object(
            memory_write_intent,
            "memory_write_intent",
        )
        allowed_memory_fields = {
            "subject_id",
            "namespace",
            "kind",
            "data_class",
            "expires_at",
            "idempotency_key",
            "provenance_refs",
            "content_from",
        }
        unknown_memory_fields = sorted(set(intent) - allowed_memory_fields)
        if unknown_memory_fields:
            raise EngineProtocolError(
                "memory_write_intent contains unsupported fields: " + ",".join(unknown_memory_fields)
            )
        subject_id = _text(
            intent.get("subject_id"),
            "memory_write_intent.subject_id",
            maximum=512,
        )
        namespace = _text(
            intent.get("namespace", "assistant"),
            "memory_write_intent.namespace",
            maximum=256,
        )
        kind = _text(
            intent.get("kind"),
            "memory_write_intent.kind",
            maximum=64,
        ).lower()
        try:
            MemoryKind(kind)
        except ValueError as exc:
            raise EngineProtocolError("memory_write_intent.kind is unsupported") from exc
        content_from = _text(
            intent.get("content_from", "verified_final_output"),
            "memory_write_intent.content_from",
            maximum=64,
        )
        if content_from != "verified_final_output":
            raise EngineProtocolError("memory_write_intent may only persist verified_final_output")
        data_class = _text(
            intent.get("data_class", context_data_class),
            "memory_write_intent.data_class",
            maximum=32,
        ).lower()
        if data_class not in {
            "public",
            "internal",
            "confidential",
            "restricted",
        }:
            raise EngineProtocolError("memory_write_intent.data_class is unsupported")
        expires_at = intent.get("expires_at")
        normalized_expiry = None
        if expires_at is not None:
            normalized_expiry = _aware(
                expires_at,
                "memory_write_intent.expires_at",
            ).isoformat()
            if (
                _aware(
                    expires_at,
                    "memory_write_intent.expires_at",
                )
                <= started
            ):
                raise EngineProtocolError("memory_write_intent.expires_at must follow execution creation")
        raw_refs = intent.get("provenance_refs", [])
        if not isinstance(raw_refs, list):
            raise EngineProtocolError("memory_write_intent.provenance_refs must be a list")
        provenance_refs: list[str] = []
        for index, raw_ref in enumerate(raw_refs):
            ref = _text(
                raw_ref,
                f"memory_write_intent.provenance_refs[{index}]",
                maximum=1024,
            )
            if ref not in provenance_refs:
                provenance_refs.append(ref)
            if len(provenance_refs) > 128:
                raise EngineProtocolError("memory_write_intent.provenance_refs exceeds maximum count")
        normalized_memory_intent = {
            "subject_id": subject_id,
            "namespace": namespace,
            "kind": kind,
            "data_class": data_class,
            "content_from": content_from,
            "provenance_refs": provenance_refs,
        }
        if normalized_expiry is not None:
            normalized_memory_intent["expires_at"] = normalized_expiry
        if intent.get("idempotency_key") is not None:
            normalized_memory_intent["idempotency_key"] = _text(
                intent.get("idempotency_key"),
                "memory_write_intent.idempotency_key",
                maximum=1024,
            )

    normalized_history: list[tuple[str, str]] = []
    # The compiled ContextEnvelope is the canonical authority for provider
    # history. Legacy caller-supplied history is accepted only when the
    # projection contains no conversation/evidence history of its own.
    # This prevents stale or attacker-controlled compatibility text from
    # overriding compiled conversation lineage or untrusted evidence framing.
    projected_history = projection.history if projection.history else tuple(history)
    for index, item in enumerate(projected_history):
        if not isinstance(item, Mapping):
            raise EngineProtocolError(f"history[{index}] must be an object")
        role = _text(item.get("role"), f"history[{index}].role", maximum=32)
        if role not in {"user", "assistant"}:
            raise EngineProtocolError(f"history[{index}].role is not supported")
        content = _text(
            str(item.get("content") or "").strip(),
            f"history[{index}].content",
            maximum=1_000_000,
        )
        normalized_history.append((role, content))
        if len(normalized_history) > 1024:
            raise EngineProtocolError("history exceeds maximum turn count")

    input_capacity = context.budget.input_capacity(tools_enabled=bool(normalized_tools))
    if context.selected_tokens_estimate > input_capacity:
        raise EngineProtocolError("compiled context exceeds bound input capacity")

    reserved_output = int(context.budget.reserved_output_tokens)
    if reserved_output <= 0:
        raise EngineProtocolError("compiled context requires positive output reserve")
    if max_output_tokens is None:
        resolved_output_tokens = reserved_output
    else:
        resolved_output_tokens = _positive_int(
            max_output_tokens,
            "max_output_tokens",
            maximum=131_072,
        )
        if reserved_output > 0 and resolved_output_tokens > reserved_output:
            raise EngineProtocolError("max_output_tokens exceeds compiled context reserve")

    resource_budget = {
        "max_model_turns": _positive_int(
            max_model_turns,
            "max_model_turns",
            maximum=64,
        ),
        "max_tool_calls": _positive_int(
            max_tool_calls,
            "max_tool_calls",
            maximum=1024,
        ),
        "max_input_tokens": input_capacity,
        "selected_input_tokens_estimate": (context.selected_tokens_estimate),
        "max_tool_result_tokens": int(context.budget.reserved_tool_result_tokens),
        "max_elapsed_seconds": (due - started).total_seconds(),
    }
    if resolved_output_tokens > 0:
        resource_budget["max_output_tokens"] = resolved_output_tokens
    if normalized_cooperation is not None:
        # Each finite stage is admitted once; this increases neither aggregate
        # output tokens nor the operation's original wall/cost allowance.
        resource_budget["max_provider_attempts"] = len(cooperation_stages(normalized_cooperation))
        if resolved_output_tokens < 64 * resource_budget["max_provider_attempts"]:
            raise EngineProtocolError("output allowance cannot cover every cooperation stage")
        resource_budget["max_input_tokens"] = input_capacity * resource_budget["max_provider_attempts"]
    stop_policy = {
        "max_repeat_tool_batches": _positive_int(
            max_repeat_tool_batches,
            "max_repeat_tool_batches",
            maximum=64,
        ),
    }

    operation = OperationEnvelope(
        operation_id=context.operation_id,
        tenant_id=context.tenant_id,
        actor_id=actor,
        capability=cap,
        created_at=started,
        deadline=due,
        idempotency_key=idem,
        trace_id=_text(
            trace_id or ("engine:" + context.operation_id),
            "trace_id",
            maximum=512,
        ),
    )
    handoff = EngineContextHandoff(
        operation_id=context.operation_id,
        execution_id=context.execution_id,
        turn_id=context.turn_id,
        tenant_id=context.tenant_id,
        context_id=context.context_id,
        context_digest=context.context_digest,
        compiler_version=context.compiler_version,
        source_snapshot=context.source_snapshot,
        data_class=context_data_class,
        instructions=instruction_text,
        prompt=prompt_text,
        history=tuple(normalized_history),
        tools=tuple(normalized_tools),
        tool_choice=resolved_tool_choice,
        specific_tool_id=normalized_specific_tool_id,
    )
    context_policy = {
        "tenant_id": context.tenant_id,
        "capability": cap,
        "verification_profile": profile,
        "data_class": handoff.data_class,
        "context_id": context.context_id,
        "context_digest": context.context_digest,
        "compiler_version": context.compiler_version,
        "handoff_digest": handoff.handoff_digest,
        "tool_choice": resolved_tool_choice,
        "specific_tool_id": normalized_specific_tool_id,
        "source_snapshot": [[segment_id, digest] for segment_id, digest in context.source_snapshot],
    }
    if normalized_memory_intent is not None:
        context_policy["memory_write_intent"] = normalized_memory_intent
    if (provider_id is None) != (model_id is None):
        raise EngineProtocolError("provider_id and model_id must be selected together")
    if provider_id is not None:
        selected_provider = _text(provider_id, "provider_id", maximum=128)
        selected_model = _text(model_id, "model_id", maximum=512)
        # The immutable execution policy binds the exact requested selection,
        # not an implicit or mutable provider fallback.
        context_policy["model_selection"] = {
            "provider_id": selected_provider,
            "model_id": selected_model,
        }
    if temperature is not None:
        if (
            isinstance(temperature, bool)
            or not isinstance(temperature, (int, float))
            or not math.isfinite(temperature)
            or not 0 <= temperature <= 2
        ):
            raise EngineProtocolError("temperature must be finite and within [0, 2]")
        context_policy["temperature"] = float(temperature)

    if structured_output_schema is not None:
        from skeleton.skills.tool_contract import validate_json_schema

        encoded_schema = json.dumps(dict(structured_output_schema), allow_nan=False, ensure_ascii=False)
        if len(encoded_schema.encode()) > 65536:
            raise EngineProtocolError("structured output schema exceeds64KiB")
        context_policy["structured_output_schema"] = validate_json_schema(json.loads(encoded_schema))
    if normalized_cooperation is not None:
        context_policy["cooperation"] = normalized_cooperation
        context_policy["provider_input_limit"] = input_capacity
        context_policy["cooperation_brief_digest"] = hashlib.sha256(prompt_text.encode("utf-8")).hexdigest()
        context_policy["cooperation_history_digest"] = hashlib.sha256(
            json.dumps(
                [{"role": role, "content": content} for role, content in normalized_history],
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
                allow_nan=False,
            ).encode("utf-8")
        ).hexdigest()
    execution_request = AIExecutionRequest(
        operation_id=context.operation_id,
        execution_id=context.execution_id,
        objective=objective_text,
        context_policy=context_policy,
        tool_policy={
            "tenant_id": context.tenant_id,
            "allowed_tool_ids": [tool.tool_id for tool in normalized_tools],
        },
        resource_budget=resource_budget,
        stop_policy=stop_policy,
        created_at=started,
    )
    authority_expiry = min(
        due,
        datetime.now(timezone.utc) + timedelta(minutes=5),
    )
    if authority_expiry <= started:
        authority_expiry = min(due, started + timedelta(seconds=1))
    authority_scopes = [
        "engine:submit",
        "engine:read",
        "engine:cancel",
        "engine:events",
    ]
    if normalized_tools:
        authority_scopes.append("engine:approve")
    if normalized_memory_intent is not None:
        authority_scopes.append("engine:memory")

    authority = DelegatedAuthority(
        service_principal=principal,
        actor_id=actor,
        tenant_id=context.tenant_id,
        scopes=tuple(authority_scopes),
        capability=cap,
        issued_at=started,
        expires_at=authority_expiry,
        request_binding=engine_request_binding(
            operation,
            execution_request,
        ),
    )

    refs: list[str] = []
    for raw in context_seed_refs:
        ref = _text(raw, "context_seed_ref", maximum=2048)
        if ref not in refs:
            refs.append(ref)
        if len(refs) > 1024:
            raise EngineProtocolError("too many context seed references")

    return EngineExecutionCommand(
        operation=operation,
        execution_request=execution_request,
        delegated_authority=authority,
        compiled_context=handoff,
        context_seed_refs=tuple(refs),
        resource_budget=resource_budget,
        stream_preferences={
            "mode": "events",
            "provisional": True,
            "terminal_reconciliation": True,
        },
    )


class EngineClient:
    """Bounded async HTTP client for the canonical engine API."""

    _TERMINAL_STATES = frozenset({"completed", "failed", "cancelled"})
    _MAX_CANCEL_CLEANUPS = 64

    def __init__(
        self,
        config: EngineClientConfig,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not isinstance(config, EngineClientConfig):
            raise TypeError("config must be EngineClientConfig")
        self.config = config
        self._transport = transport
        self._cancel_cleanups: dict[tuple[str, str, str], asyncio.Task[Any]] = {}

    @classmethod
    def from_env(
        cls,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> "EngineClient | None":
        config = EngineClientConfig.from_env()
        if config is None:
            return None
        return cls(config, transport=transport)

    def _url(self, suffix: str) -> str:
        if not suffix.startswith("/"):
            raise EngineProtocolError("engine path must be absolute")
        return self.config.base_url + "/api/v1/engine" + suffix

    def _headers(self, *, trace_id: str | None = None) -> dict[str, str]:
        token = self.config.service_token
        if token is None:
            raise EngineAuthorizationError("engine service token is not configured")
        headers = {
            "authorization": "Bearer " + token,
            "x-zaibatsu-attester": self.config.service_principal,
            "accept": "application/json",
            # Bound wire bytes directly. Do not allow a compressed response to
            # expand before the application can apply its response ceiling.
            "accept-encoding": "identity",
        }
        if trace_id is not None:
            headers["x-trace-id"] = _header_text(trace_id, "trace_id")
        return headers

    async def _request(
        self,
        method: str,
        suffix: str,
        *,
        json_body: Mapping[str, Any] | None = None,
        params: Mapping[str, str] | None = None,
        trace_id: str | None = None,
        max_response_bytes: int | None = None,
        surface_validation_rejection: bool = False,
    ) -> dict[str, Any]:
        response_limit = (
            self.config.max_response_bytes
            if max_response_bytes is None
            else _positive_int(
                max_response_bytes,
                "max_response_bytes",
                maximum=128 * 1024 * 1024,
            )
        )
        timeout = httpx.Timeout(self.config.request_timeout_s)
        content = bytearray()
        try:
            # HTTPX read timeouts alone can be renewed by a trickling peer.
            # The existing request allowance covers the entire response.
            async with asyncio.timeout(self.config.request_timeout_s):
                async with httpx.AsyncClient(
                    timeout=timeout,
                    transport=self._transport,
                    follow_redirects=False,
                    trust_env=False,
                ) as client:
                    async with client.stream(
                        method,
                        self._url(suffix),
                        headers=self._headers(trace_id=trace_id),
                        json=None if json_body is None else dict(json_body),
                        params=None if params is None else dict(params),
                    ) as response:
                        content_length = response.headers.get("content-length")
                        if content_length is not None:
                            if not re.fullmatch(r"[0-9]{1,20}", content_length):
                                raise EngineProtocolError("engine content-length is invalid")
                            if int(content_length) > response_limit:
                                raise EngineProtocolError("engine response exceeds configured size bound")
                        if response.headers.get("content-encoding", "identity").strip().lower() not in {
                            "",
                            "identity",
                        }:
                            raise EngineProtocolError("engine response must use identity content encoding")
                        if response.status_code == 404:
                            raise EngineNotFoundError("engine resource was not found")
                        if response.status_code == 409:
                            raise EngineConflictError("engine rejected conflicting request")
                        if response.status_code in {401, 403}:
                            raise EngineAuthorizationError("engine rejected delegated authority")
                        if response.status_code >= 500:
                            raise EngineUnavailableError("engine service is unavailable")
                        if surface_validation_rejection and response.status_code in {400, 422}:
                            raise EngineRequestRejectedError("engine rejected runtime control policy")
                        if response.status_code >= 400:
                            raise EngineProtocolError(
                                f"engine rejected request with status {response.status_code}"
                            )
                        if not 200 <= response.status_code < 300:
                            raise EngineProtocolError("engine returned an unexpected non-success response")
                        async for chunk in response.aiter_bytes(chunk_size=min(65_536, response_limit + 1)):
                            if len(content) + len(chunk) > response_limit:
                                raise EngineProtocolError("engine response exceeds configured size bound")
                            content.extend(chunk)
        except (TimeoutError, httpx.TimeoutException, httpx.NetworkError) as exc:
            raise EngineUnavailableError("engine transport is unavailable") from exc
        except httpx.HTTPError as exc:
            raise EngineUnavailableError("engine transport failed") from exc
        return _bounded_engine_json(content)

    @staticmethod
    def _local_embedding_identity(value: object) -> dict[str, Any]:
        from skeleton.memory.local_embeddings import embedding_identity
        expected = embedding_identity()
        if (type(value) is not dict or set(value) != set(expected)
                or any(type(value[key]) is not type(item) or value[key] != item
                       for key, item in expected.items())):
            raise EngineProtocolError("engine local embedding identity mismatch")
        return dict(value)

    async def local_embeddings(self, texts: list[str]) -> list[list[float]]:
        """Delegate bounded semantic execution to the authenticated engine."""
        from skeleton.memory.local_embeddings import embedding_identity, validate_texts, validate_vectors
        texts = validate_texts(texts)
        payload = await self._request("POST", "/memory/embeddings", json_body={
            "schema": "skeleton.local-embedding-request.v1", "texts": texts,
            "expected_identity": embedding_identity()}, max_response_bytes=262144)
        if (set(payload) != {"schema", "identity", "embeddings"}
                or payload["schema"] != "skeleton.local-embeddings.v1"):
            raise EngineProtocolError("engine local embedding response invalid")
        self._local_embedding_identity(payload["identity"])
        try:
            return validate_vectors(payload["embeddings"], count=len(texts))
        except ValueError:
            raise EngineProtocolError("engine local embedding vectors invalid") from None

    async def local_embedding_health(self) -> dict[str, Any]:
        payload = await self._request("GET", "/memory/embeddings", max_response_bytes=8192)
        if (set(payload) != {"schema", "loaded", "identity", "execution", "executed_texts", "semantic_quality_certified"}
                or payload["schema"] != "skeleton.local-embedding-health.v1"
                or type(payload["loaded"]) is not bool
                or type(payload["executed_texts"]) is not int or not 0 <= payload["executed_texts"] < (1 << 63)
                or payload["execution"] != "local-onnx-cpu"
                or payload["semantic_quality_certified"] is not False):
            raise EngineProtocolError("engine local embedding health invalid")
        self._local_embedding_identity(payload["identity"])
        return payload

    @staticmethod
    def _require_embedding_worker() -> None:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        raise EngineProtocolError("synchronous embedding delegate requires a worker thread")

    def local_embeddings_sync(self, texts: list[str]) -> list[list[float]]:
        """Sync RAG compatibility; retain the same bounded/authenticated owner."""
        self._require_embedding_worker()
        return asyncio.run(self.local_embeddings(texts))

    def local_embedding_health_sync(self) -> dict[str, Any]:
        self._require_embedding_worker()
        return asyncio.run(self.local_embedding_health())

    @staticmethod
    def _validate_image_payload(
        payload: Mapping[str, Any],
        *,
        maximum_items: int = 4,
    ) -> dict[str, Any]:
        images = payload.get("images")
        if not isinstance(images, list) or not images or len(images) > maximum_items:
            raise EngineProtocolError("engine image response has invalid image count")
        for item in images:
            if not isinstance(item, Mapping):
                raise EngineProtocolError("engine image item must be an object")
            data = item.get("data")
            if not isinstance(data, str) or not data:
                raise EngineProtocolError("engine image item is missing base64 data")
            if len(data) > 32 * 1024 * 1024:
                raise EngineProtocolError("engine image payload exceeds size bound")
            try:
                decoded = base64.b64decode(data, validate=True)
            except (ValueError, binascii.Error) as exc:
                raise EngineProtocolError("engine image payload is invalid base64") from exc
            if not decoded or len(decoded) > 24 * 1024 * 1024:
                raise EngineProtocolError("engine image payload exceeds decoded size bound")
        return dict(payload)

    async def generate_image(
        self,
        *,
        actor_id: str,
        tenant_id: str,
        operation_id: str,
        prompt: str,
        size: str = "1024x1024",
        quality: str = "standard",
        count: int = 1,
        trace_id: str | None = None,
    ) -> dict[str, Any]:
        payload = await self._request(
            "POST",
            "/media/images/generate",
            json_body={
                "actor_id": _text(actor_id, "actor_id", maximum=512),
                "tenant_id": _text(tenant_id, "tenant_id", maximum=512),
                "operation_id": _text(
                    operation_id,
                    "operation_id",
                    maximum=512,
                ),
                "prompt": _text(prompt, "prompt", maximum=16_384),
                "size": _text(size, "size", maximum=64),
                "quality": _text(quality, "quality", maximum=64),
                "count": _positive_int(count, "count", maximum=4),
            },
            trace_id=trace_id,
            max_response_bytes=self.config.max_media_response_bytes,
        )
        return self._validate_image_payload(payload, maximum_items=count)

    async def create_image_variation(
        self,
        image: bytes,
        *,
        actor_id: str,
        tenant_id: str,
        operation_id: str,
        count: int = 1,
        size: str = "1024x1024",
        trace_id: str | None = None,
    ) -> dict[str, Any]:
        if not isinstance(image, (bytes, bytearray)) or not image:
            raise EngineProtocolError("image must be non-empty bytes")
        if len(image) > 20 * 1024 * 1024:
            raise EngineProtocolError("image exceeds media size bound")
        payload = await self._request(
            "POST",
            "/media/images/variation",
            json_body={
                "actor_id": _text(actor_id, "actor_id", maximum=512),
                "tenant_id": _text(tenant_id, "tenant_id", maximum=512),
                "operation_id": _text(
                    operation_id,
                    "operation_id",
                    maximum=512,
                ),
                "image_base64": base64.b64encode(bytes(image)).decode("ascii"),
                "count": _positive_int(count, "count", maximum=4),
                "size": _text(size, "size", maximum=64),
            },
            trace_id=trace_id,
            max_response_bytes=self.config.max_media_response_bytes,
        )
        return self._validate_image_payload(payload, maximum_items=count)

    async def edit_image(
        self,
        image: bytes,
        *,
        prompt: str,
        actor_id: str,
        tenant_id: str,
        operation_id: str,
        mask: bytes | None = None,
        size: str = "1024x1024",
        trace_id: str | None = None,
    ) -> dict[str, Any]:
        if not isinstance(image, (bytes, bytearray)) or not image:
            raise EngineProtocolError("image must be non-empty bytes")
        if len(image) > 20 * 1024 * 1024:
            raise EngineProtocolError("image exceeds media size bound")
        if mask is not None and (
            not isinstance(mask, (bytes, bytearray)) or not mask or len(mask) > 20 * 1024 * 1024
        ):
            raise EngineProtocolError("mask exceeds media size bound")
        payload = await self._request(
            "POST",
            "/media/images/edit",
            json_body={
                "actor_id": _text(actor_id, "actor_id", maximum=512),
                "tenant_id": _text(tenant_id, "tenant_id", maximum=512),
                "operation_id": _text(
                    operation_id,
                    "operation_id",
                    maximum=512,
                ),
                "image_base64": base64.b64encode(bytes(image)).decode("ascii"),
                "mask_base64": (None if mask is None else base64.b64encode(bytes(mask)).decode("ascii")),
                "prompt": _text(prompt, "prompt", maximum=16_384),
                "size": _text(size, "size", maximum=64),
            },
            trace_id=trace_id,
            max_response_bytes=self.config.max_media_response_bytes,
        )
        return self._validate_image_payload(payload, maximum_items=1)

    async def synthesize_speech(
        self,
        *,
        actor_id: str,
        tenant_id: str,
        operation_id: str,
        text: str,
        voice: str = "nova",
        speed: float = 1.0,
        response_format: str = "mp3",
        trace_id: str | None = None,
    ) -> dict[str, Any]:
        payload = await self._request(
            "POST",
            "/media/speech",
            json_body={
                "actor_id": _text(actor_id, "actor_id", maximum=512),
                "tenant_id": _text(tenant_id, "tenant_id", maximum=512),
                "operation_id": _text(
                    operation_id,
                    "operation_id",
                    maximum=512,
                ),
                "text": _text(text, "text", maximum=16_384),
                "voice": _text(voice, "voice", maximum=128),
                "speed": _positive_float(speed, "speed", maximum=4.0),
                "response_format": _text(
                    response_format,
                    "response_format",
                    maximum=16,
                ),
            },
            trace_id=trace_id,
            max_response_bytes=self.config.max_media_response_bytes,
        )
        raw = payload.get("audio_base64")
        if not isinstance(raw, str) or not raw:
            raise EngineProtocolError("engine speech response is missing audio")
        try:
            audio = base64.b64decode(raw, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise EngineProtocolError("engine speech payload is invalid base64") from exc
        if not audio or len(audio) > 24 * 1024 * 1024:
            raise EngineProtocolError("engine speech payload exceeds size bound")
        payload = dict(payload)
        payload["audio"] = audio
        return payload

    async def admit_storage_write(
        self,
        *,
        tenant_id: str,
        capability: str,
        resource_id: str,
        write_id: str,
        storage_bytes: int,
        trace_id: str | None = None,
    ) -> dict[str, Any]:
        if (
            isinstance(storage_bytes, bool)
            or not isinstance(storage_bytes, int)
            or storage_bytes < 1
            or storage_bytes > 1024 * 1024 * 1024
        ):
            raise EngineProtocolError("storage_bytes must be within [1, 1GiB]")
        return await self._request(
            "POST",
            "/admission/storage",
            json_body={
                "tenant_id": _text(
                    tenant_id,
                    "tenant_id",
                    maximum=512,
                ),
                "capability": _text(
                    capability,
                    "capability",
                    maximum=256,
                ),
                "resource_id": _text(
                    resource_id,
                    "resource_id",
                    maximum=512,
                ),
                "write_id": _text(
                    write_id,
                    "write_id",
                    maximum=1024,
                ),
                "storage_bytes": storage_bytes,
            },
            trace_id=trace_id,
        )

    async def reconcile_governed_write(
        self,
        *,
        mode: str,
        plane: str,
        record_id: str,
        tenant_id: str,
        source_ref: str,
        data_class: str,
        purposes: Sequence[str],
        deletion_targets: Sequence[str] | None = None,
        created_at: float | None = None,
        retention_until: float | None = None,
        exportable: bool = True,
        trace_id: str | None = None,
    ) -> dict[str, Any]:
        if isinstance(purposes, (str, bytes)):
            raise EngineProtocolError("purposes must be a sequence")
        normalized_purposes = [_text(value, "purpose", maximum=256).lower() for value in purposes]
        if not 1 <= len(normalized_purposes) <= 32:
            raise EngineProtocolError("purposes must contain between 1 and 32 values")

        normalized_targets: list[str] | None = None
        if deletion_targets is not None:
            if isinstance(deletion_targets, (str, bytes)):
                raise EngineProtocolError("deletion_targets must be a sequence")
            normalized_targets = [
                _text(value, "deletion_target", maximum=256).lower() for value in deletion_targets
            ]
            if not 1 <= len(normalized_targets) <= 32:
                raise EngineProtocolError("deletion_targets must contain between 1 and 32 values")

        def timestamp(value: float | None, field: str) -> float | None:
            if value is None:
                return None
            if isinstance(value, bool):
                raise EngineProtocolError(field + " must be finite")
            number = float(value)
            if not math.isfinite(number) or number < 0:
                raise EngineProtocolError(field + " must be finite")
            return number

        return await self._request(
            "POST",
            "/governance/writes",
            json_body={
                "mode": _text(mode, "mode", maximum=32).lower(),
                "plane": _text(plane, "plane", maximum=64).lower(),
                "record_id": _text(
                    record_id,
                    "record_id",
                    maximum=512,
                ),
                "tenant_id": _text(
                    tenant_id,
                    "tenant_id",
                    maximum=512,
                ),
                "source_ref": _text(
                    source_ref,
                    "source_ref",
                    maximum=512,
                ),
                "data_class": _text(
                    data_class,
                    "data_class",
                    maximum=64,
                ).lower(),
                "purposes": normalized_purposes,
                "deletion_targets": normalized_targets,
                "created_at": timestamp(created_at, "created_at"),
                "retention_until": timestamp(
                    retention_until,
                    "retention_until",
                ),
                "exportable": bool(exportable),
            },
            trace_id=trace_id,
        )

    async def plan_governance_retention(
        self,
        *,
        tenant_id: str,
        trace_id: str | None = None,
    ) -> dict[str, Any]:
        return await self._request(
            "POST",
            "/governance/retention/plan",
            json_body={
                "tenant_id": _text(
                    tenant_id,
                    "tenant_id",
                    maximum=512,
                ),
            },
            trace_id=trace_id,
        )

    async def request_governance_deletion(
        self,
        *,
        tenant_id: str,
        record_ids: Sequence[str] | None = None,
        reason: str = "tenant-request",
        trace_id: str | None = None,
    ) -> dict[str, Any]:
        normalized_ids: list[str] | None = None
        if record_ids is not None:
            if isinstance(record_ids, (str, bytes)):
                raise EngineProtocolError("record_ids must be a sequence")
            normalized_ids = [_text(value, "record_id", maximum=512) for value in record_ids]
            if not 1 <= len(normalized_ids) <= 10_000:
                raise EngineProtocolError("record_ids must contain between 1 and 10000 values")
        return await self._request(
            "POST",
            "/governance/deletions",
            json_body={
                "tenant_id": _text(
                    tenant_id,
                    "tenant_id",
                    maximum=512,
                ),
                "record_ids": normalized_ids,
                "reason": _text(
                    reason,
                    "reason",
                    maximum=512,
                ),
            },
            trace_id=trace_id,
        )

    async def execute_governance_deletion_engine_targets(
        self,
        *,
        tenant_id: str,
        plan_id: str,
        trace_id: str | None = None,
    ) -> dict[str, Any]:
        plan = quote(
            _text(plan_id, "plan_id", maximum=512),
            safe="",
        )
        return await self._request(
            "POST",
            f"/governance/deletions/{plan}/execute-engine-targets",
            json_body={
                "tenant_id": _text(
                    tenant_id,
                    "tenant_id",
                    maximum=512,
                ),
            },
            trace_id=trace_id,
        )

    async def acknowledge_governance_deletion(
        self,
        *,
        tenant_id: str,
        plan_id: str,
        record_id: str,
        target: str,
        trace_id: str | None = None,
    ) -> dict[str, Any]:
        return await self._request(
            "POST",
            "/governance/deletions/acknowledgements",
            json_body={
                "tenant_id": _text(
                    tenant_id,
                    "tenant_id",
                    maximum=512,
                ),
                "plan_id": _text(
                    plan_id,
                    "plan_id",
                    maximum=512,
                ),
                "record_id": _text(
                    record_id,
                    "record_id",
                    maximum=512,
                ),
                "target": _text(
                    target,
                    "target",
                    maximum=256,
                ).lower(),
            },
            trace_id=trace_id,
        )

    async def governance_inventory(
        self,
        *,
        tenant_id: str,
        trace_id: str | None = None,
    ) -> dict[str, Any]:
        return await self._request(
            "GET",
            "/governance/inventory",
            params={
                "tenant_id": _text(
                    tenant_id,
                    "tenant_id",
                    maximum=512,
                ),
            },
            trace_id=trace_id,
        )

    async def submit(
        self,
        command: EngineExecutionCommand,
        *, defer_start: bool = False,
    ) -> dict[str, Any]:
        if not isinstance(command, EngineExecutionCommand):
            raise TypeError("command must be EngineExecutionCommand")
        if type(defer_start) is not bool:
            raise TypeError("defer_start must be an exact boolean")
        return await self._request(
            "POST",
            "/executions",
            json_body={
                "actor_id": command.operation.actor_id,
                "tenant_id": command.operation.tenant_id,
                "command": command.as_dict(),
                **({"defer_start": True} if defer_start else {}),
            },
            trace_id=command.operation.trace_id,
        )

    async def start_execution(self, command: EngineExecutionCommand) -> dict[str, Any]:
        """Explicitly start the exact durably held original command, once."""
        if not isinstance(command, EngineExecutionCommand):
            raise TypeError("command must be EngineExecutionCommand")
        execution = quote(_text(command.execution_request.execution_id, "execution_id", maximum=192), safe="")
        result = await self._request("POST", f"/executions/{execution}/start", json_body={
            "actor_id": command.operation.actor_id, "tenant_id": command.operation.tenant_id,
            "submission_digest": command.submission_digest}, trace_id=command.operation.trace_id)
        self._validate_ack_identity(result, command)
        if result.get("start_state") != "started":
            raise EngineProtocolError("engine did not acknowledge the exact explicit start")
        return result

    async def tenant_model_inventory(
        self, *, actor_id: str, tenant_id: str, trace_id: str | None = None
    ) -> dict[str, Any]:
        """Read inventory through the authenticated tenant-scoped engine route.

        Actor ownership is authenticated by the calling application route; the
        engine enforces its sealed service-principal and tenant grant. The model
        registry has no distinct actor-specific model grants.
        """
        _text(actor_id, "actor_id", maximum=512)
        tenant = _text(tenant_id, "tenant_id", maximum=512)
        return await self.provider_status(tenant_id=tenant, trace_id=trace_id)

    @staticmethod
    def _runtime_control_state(
        payload: Mapping[str, Any], *, actor_id: str, tenant_id: str
    ) -> dict[str, Any]:
        """Accept only the versioned, identity-bound engine control snapshot."""

        if (
            not isinstance(payload, Mapping)
            or payload.get("schema_version") != "skeleton.ai.runtime_control.v1"
        ):
            raise EngineProtocolError("engine runtime control schema is incompatible")
        if payload.get("actor_id") != actor_id or payload.get("tenant_id") != tenant_id:
            raise EngineProtocolError("engine runtime control identity mismatch")
        _positive_int(payload.get("policy_version"), "runtime_control.policy_version", maximum=2**63 - 1)
        for section in ("serving", "learning", "maintenance", "ratchet"):
            if not isinstance(payload.get(section), Mapping):
                raise EngineProtocolError(f"runtime_control.{section} must be an object")
        for section in ("serving", "learning", "maintenance"):
            if not isinstance(payload[section].get("policy"), Mapping):
                raise EngineProtocolError(f"runtime_control.{section}.policy must be an object")
        for name in ("capacity", "pressure", "cache"):
            if not isinstance(payload["serving"].get(name), Mapping):
                raise EngineProtocolError(f"runtime_control.serving.{name} must be an object")
        if not isinstance(payload["serving"].get("draining"), bool):
            raise EngineProtocolError("runtime_control.serving.draining must be boolean")
        for section, names in (
            ("learning", ("totals", "partitions")),
            ("maintenance", ("status", "recent_tasks")),
        ):
            if any(name not in payload[section] for name in names):
                raise EngineProtocolError(f"runtime_control.{section} is incomplete")
        if not isinstance(payload["ratchet"].get("available"), bool):
            raise EngineProtocolError("runtime_control.ratchet.available must be boolean")
        try:
            json.dumps(payload, allow_nan=False)
        except (TypeError, ValueError, OverflowError) as exc:
            raise EngineProtocolError("engine runtime control state is not finite JSON") from exc
        return dict(payload)

    async def runtime_control(
        self,
        *,
        actor_id: str,
        tenant_id: str,
        learning_offset: int = 0,
        trace_id: str | None = None,
    ) -> dict[str, Any]:
        """Read engine-owned controls using the existing service-auth boundary."""

        actor = _text(actor_id, "actor_id", maximum=512)
        tenant = _text(tenant_id, "tenant_id", maximum=512)
        if type(learning_offset) is not int or not 0 <= learning_offset <= 127:
            raise EngineProtocolError("runtime learning offset must be in [0, 127]")
        payload = await self._request(
            "GET",
            "/runtime-control",
            params={"actor_id": actor, "tenant_id": tenant, "learning_offset": str(learning_offset)},
            trace_id=trace_id,
            max_response_bytes=256 * 1024,
        )
        return self._runtime_control_state(payload, actor_id=actor, tenant_id=tenant)

    async def configure_runtime_control(
        self,
        *,
        actor_id: str,
        tenant_id: str,
        expected_version: int,
        serving: Mapping[str, Any] | None = None,
        learning: Mapping[str, Any] | None = None,
        maintenance: Mapping[str, Any] | None = None,
        action: str | None = None,
        serving_route_id: str | None = None,
        trace_id: str | None = None,
    ) -> dict[str, Any]:
        """Forward one optimistic operator update; never retry a stale version."""

        actor = _text(actor_id, "actor_id", maximum=512)
        tenant = _text(tenant_id, "tenant_id", maximum=512)
        body: dict[str, Any] = {
            "actor_id": actor,
            "tenant_id": tenant,
            "expected_version": _positive_int(expected_version, "expected_version", maximum=2**63 - 1),
        }
        for section, changes in (("serving", serving), ("learning", learning), ("maintenance", maintenance)):
            if changes is not None:
                if not isinstance(changes, Mapping) or not changes:
                    raise EngineProtocolError(f"runtime_control.{section} must be a non-empty object")
                try:
                    body[section] = validate_runtime_policy_patch(section, changes)
                except ValueError as exc:
                    raise EngineProtocolError("runtime policy fields exceed their declared bounds") from exc
        if action is not None:
            if action not in {"trim_cache", "clear_cache", "drain", "resume"}:
                raise EngineProtocolError("runtime control action is invalid")
            body["action"] = action
        if serving_route_id is not None:
            if serving is None and action is None:
                raise EngineProtocolError("a serving route requires a serving policy or action")
            body["serving_route_id"] = _text(serving_route_id, "serving_route_id", maximum=384)
        if len(body) == 3:
            raise EngineProtocolError("runtime control update must contain a change")
        try:
            json.dumps(body, allow_nan=False)
        except (TypeError, ValueError, OverflowError) as exc:
            raise EngineProtocolError("runtime control update must be finite JSON") from exc
        payload = await self._request(
            "PATCH",
            "/runtime-control",
            json_body=body,
            trace_id=trace_id,
            max_response_bytes=256 * 1024,
            surface_validation_rejection=True,
        )
        return self._runtime_control_state(payload, actor_id=actor, tenant_id=tenant)

    async def export_runtime_learning_dataset(
        self,
        *,
        actor_id: str,
        tenant_id: str,
        limit: int = 128,
        cursor: str | None = None,
        partition_id: str | None = None,
        include_untrained: bool = False,
        trace_id: str | None = None,
    ) -> dict[str, Any]:
        actor = _text(actor_id, "actor_id", maximum=512)
        tenant = _text(tenant_id, "tenant_id", maximum=512)
        count = _positive_int(limit, "limit", maximum=256)
        if type(include_untrained) is not bool:
            raise EngineProtocolError("runtime learning dataset filter must be boolean")
        params = {
            "actor_id": actor,
            "tenant_id": tenant,
            "limit": str(count),
            "include_untrained": "true" if include_untrained else "false",
        }
        if cursor is not None:
            params["cursor"] = _text(cursor, "cursor", maximum=6144)
        if partition_id is not None:
            if not isinstance(partition_id, str) or re.fullmatch(r"[0-9a-f]{64}", partition_id) is None:
                raise EngineProtocolError("runtime learning dataset partition is invalid")
            params["partition_id"] = partition_id
        payload = await self._request(
            "GET",
            "/runtime-control/learning/dataset",
            params=params,
            trace_id=trace_id,
            max_response_bytes=3 * 1024 * 1024,
            surface_validation_rejection=True,
        )
        if (
            payload.get("schema_version") != "skeleton.ai.runtime_learning_dataset.v1"
            or payload.get("actor_id") != actor
            or payload.get("tenant_id") != tenant
        ):
            raise EngineProtocolError("runtime learning dataset wrapper scope differs")
        raw = payload.get("dataset_json")
        if not isinstance(raw, str) or len(raw) > 1024 * 1024:
            raise EngineProtocolError("runtime learning dataset text exceeds its bound")
        try:
            if len(raw.encode("utf-8")) > 1024 * 1024:
                raise ValueError("dataset page byte bound")

            def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
                value: dict[str, Any] = {}
                for key, item in pairs:
                    if key in value:
                        raise ValueError("duplicate dataset key")
                    value[key] = item
                return value

            def reject_constant(_value: str) -> None:
                raise ValueError("non-finite dataset constant")

            def finite_float(value: str) -> float:
                number = float(value)
                if not math.isfinite(number):
                    raise ValueError("non-finite dataset number")
                return number

            dataset = json.loads(
                raw, object_pairs_hook=unique_object, parse_constant=reject_constant, parse_float=finite_float
            )
        except (ValueError, RecursionError) as exc:
            raise EngineProtocolError("runtime learning dataset is not bounded JSON") from exc
        if (
            not isinstance(dataset, Mapping)
            or dataset.get("schema_version") != "skeleton.runtime.learning.dataset.v1"
            or dataset.get("tenant_id") != tenant
            or dataset.get("scope_id") != "tenant"
            or dataset.get("filters")
            != {"partition_id": partition_id, "include_untrained": include_untrained}
            or not isinstance(dataset.get("rows"), list)
            or len(dataset["rows"]) > count
            or type(dataset.get("row_count")) is not int
            or dataset["row_count"] != len(dataset["rows"])
            or type(dataset.get("scanned_rows")) is not int
            or not len(dataset["rows"]) <= dataset["scanned_rows"] <= count
            or type(dataset.get("has_more")) is not bool
        ):
            raise EngineProtocolError("runtime learning dataset identity or row count differs")
        continuation = dataset.get("next_cursor")
        if continuation is not None and (
            not isinstance(continuation, str) or not 1 <= len(continuation) <= 6144
        ):
            raise EngineProtocolError("runtime learning dataset continuation is invalid")
        if dataset["has_more"] != (continuation is not None):
            raise EngineProtocolError("runtime learning dataset continuation state differs")
        try:
            canonical = json.dumps(
                {key: value for key, value in dataset.items() if key != "dataset_digest"},
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
                allow_nan=False,
            )
            expected_digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        except (ValueError, TypeError, OverflowError, RecursionError) as exc:
            raise EngineProtocolError("runtime learning dataset digest input is invalid") from exc
        if dataset.get("dataset_digest") != expected_digest:
            raise EngineProtocolError("runtime learning dataset digest differs")
        return payload

    async def reset_runtime_maintenance_circuit(
        self,
        *,
        actor_id: str,
        tenant_id: str,
        kind: str,
        expected_generation: int,
        expected_failure_digest: str,
        source_digest: str,
        trace_id: str | None = None,
    ) -> dict[str, Any]:
        actor = _text(actor_id, "actor_id", maximum=512)
        tenant = _text(tenant_id, "tenant_id", maximum=512)
        kind = _text(kind, "kind", maximum=128)
        if type(expected_generation) is not int or not 1 <= expected_generation < 9_000_000_000_000_000:
            raise EngineProtocolError("runtime maintenance circuit generation is invalid")
        for digest in (expected_failure_digest, source_digest):
            if not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
                raise EngineProtocolError("runtime maintenance circuit failure/source binding is invalid")
        payload = await self._request(
            "POST",
            "/runtime-control/maintenance/circuits/" + quote(kind, safe="") + "/reset",
            json_body={
                "actor_id": actor,
                "tenant_id": tenant,
                "expected_generation": expected_generation,
                "expected_failure_digest": expected_failure_digest,
                "source_digest": source_digest,
            },
            trace_id=trace_id,
            max_response_bytes=384 * 1024,
            surface_validation_rejection=True,
        )
        if (
            payload.get("schema_version") != "skeleton.ai.runtime_maintenance_circuit_reset.v1"
            or payload.get("actor_id") != actor
            or payload.get("tenant_id") != tenant
            or payload.get("kind") != kind
        ):
            raise EngineProtocolError("runtime maintenance circuit wrapper identity differs")
        result = payload.get("result")
        expected_scope = (
            "runtime-tenant-"
            + hashlib.sha256(
                json.dumps(tenant, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
            ).hexdigest()[:32]
        )
        if (
            not isinstance(result, Mapping)
            or result.get("kind") != kind
            or result.get("scope_id") != expected_scope
            or type(result.get("generation")) is not int
            or result.get("generation") != expected_generation + 1
            or result.get("failure_digest") != expected_failure_digest
            or result.get("source_digest") != source_digest
            or result.get("state") != "closed"
            or type(result.get("failures")) is not int
            or result.get("failures") != 0
            or type(result.get("open_until_ns")) is not int
            or result.get("open_until_ns") != 0
            or type(result.get("deduplicated")) is not bool
        ):
            raise EngineProtocolError("runtime maintenance circuit result binding differs")
        self._runtime_control_state(payload.get("runtime"), actor_id=actor, tenant_id=tenant)
        return payload

    async def retry_runtime_maintenance(
        self, *, actor_id: str, tenant_id: str, task_id: str,
        source_digest: str, expected_attempts: int, trace_id: str | None = None,
    ) -> dict[str, Any]:
        """Queue one exact failed task through its existing scoped owner.

        A request is forwarded once. Queue admission preserves the source and
        attempt counter; the ordinary maintenance grants still own execution.
        """
        actor = _text(actor_id, "actor_id", maximum=512)
        tenant = _text(tenant_id, "tenant_id", maximum=512)
        task = _text(task_id, "task_id", maximum=64)
        source = _text(source_digest, "source_digest", maximum=64)
        if re.fullmatch(r"[0-9a-f]{64}", task) is None or re.fullmatch(r"[0-9a-f]{64}", source) is None:
            raise EngineProtocolError("runtime maintenance task or source identity is invalid")
        if type(expected_attempts) is not int or not 0 <= expected_attempts <= 1_000_000:
            raise EngineProtocolError("runtime maintenance attempts must be in [0, 1000000]")
        payload = await self._request(
            "POST", "/runtime-control/maintenance/tasks/" + task + "/retry",
            json_body={"actor_id": actor, "tenant_id": tenant,
                "source_digest": source, "expected_attempts": expected_attempts},
            trace_id=trace_id, max_response_bytes=384 * 1024,
            surface_validation_rejection=True,
        )
        if (payload.get("schema_version") != "skeleton.ai.runtime_maintenance_retry.v1"
            or payload.get("actor_id") != actor or payload.get("tenant_id") != tenant
            or payload.get("task_id") != task or not isinstance(payload.get("result"), Mapping)
            or not isinstance(payload.get("runtime"), Mapping)):
            raise EngineProtocolError("runtime maintenance retry identity or receipt is incomplete")
        result = payload["result"]
        if (result.get("task_id") != task or result.get("source_digest") != source
            or not isinstance(result.get("state"), str) or result["state"] not in {"ready", "retry_wait"}
            or type(result.get("attempts")) is not int or result["attempts"] != expected_attempts
            or type(result.get("deduplicated")) is not bool):
            raise EngineProtocolError("runtime maintenance retry differs from the exact queued task")
        self._runtime_control_state(payload["runtime"], actor_id=actor, tenant_id=tenant)
        try:
            json.dumps(payload, allow_nan=False)
        except (TypeError, ValueError, OverflowError) as exc:
            raise EngineProtocolError("runtime maintenance retry must be finite JSON") from exc
        return dict(payload)

    @staticmethod
    def _learning_checkpoint_identity(
        payload: Mapping[str, Any], *, actor_id: str, tenant_id: str,
        partition_id: str, schema: str,
    ) -> None:
        if (payload.get("schema_version") != schema or payload.get("actor_id") != actor_id
                or payload.get("tenant_id") != tenant_id or payload.get("partition_id") != partition_id):
            raise EngineProtocolError("runtime learning checkpoint identity differs")

    @staticmethod
    def _learning_checkpoint_json(
        raw: object, *, tenant_id: str, partition_id: str
    ) -> dict[str, Any]:
        """Inspect an opaque checkpoint without reserializing its numeric state."""

        if not isinstance(raw, str) or not raw:
            raise EngineProtocolError("runtime learning checkpoint_json must be non-empty UTF-8 JSON")
        if len(raw) > 256 * 1024:
            raise EngineProtocolError("runtime learning checkpoint_json exceeds its byte limit")
        try:
            encoded_size = len(raw.encode("utf-8", errors="strict"))
        except UnicodeEncodeError as exc:
            raise EngineProtocolError("runtime learning checkpoint_json contains invalid Unicode") from exc
        if encoded_size > 256 * 1024:
            raise EngineProtocolError("runtime learning checkpoint_json exceeds its byte limit")

        def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
            value: dict[str, Any] = {}
            for key, item in pairs:
                if key in value:
                    raise EngineProtocolError("runtime learning checkpoint_json contains duplicate keys")
                value[key] = item
            return value

        def reject_constant(_value: str) -> None:
            raise EngineProtocolError("runtime learning checkpoint_json must contain finite JSON")

        def finite_float(value: str) -> float:
            number = float(value)
            if not math.isfinite(number):
                raise EngineProtocolError("runtime learning checkpoint_json must contain finite JSON")
            return number

        try:
            checkpoint = json.loads(
                raw, object_pairs_hook=unique_object,
                parse_constant=reject_constant, parse_float=finite_float,
            )
        except (ValueError, RecursionError, OverflowError) as exc:
            raise EngineProtocolError("runtime learning checkpoint_json is not valid bounded JSON") from exc
        if not isinstance(checkpoint, dict):
            raise EngineProtocolError("runtime learning checkpoint_json must encode an object")
        if (
            checkpoint.get("schema_version") != "skeleton.runtime.learning.checkpoint.v1"
            or checkpoint.get("tenant_id") != tenant_id
            or checkpoint.get("partition_id") != partition_id
        ):
            raise EngineProtocolError("runtime learning checkpoint scope differs")
        return checkpoint

    async def export_runtime_learning_checkpoint(
        self, *, actor_id: str, tenant_id: str, partition_id: str,
        expected_state_version: int | None = None, trace_id: str | None = None,
    ) -> dict[str, Any]:
        actor = _text(actor_id, "actor_id", maximum=512)
        tenant = _text(tenant_id, "tenant_id", maximum=512)
        partition = _text(partition_id, "partition_id", maximum=64)
        if re.fullmatch(r"[0-9a-f]{64}", partition) is None:
            raise EngineProtocolError("runtime learning partition identity is invalid")
        params = {"actor_id": actor, "tenant_id": tenant}
        if expected_state_version is not None:
            params["expected_state_version"] = str(_positive_int(expected_state_version, "expected_state_version", maximum=2**63 - 1))
        payload = await self._request(
            "GET", "/runtime-control/learning/partitions/" + partition + "/checkpoint",
            params=params, trace_id=trace_id, max_response_bytes=768 * 1024,
            surface_validation_rejection=True,
        )
        self._learning_checkpoint_identity(
            payload, actor_id=actor, tenant_id=tenant, partition_id=partition,
            schema="skeleton.ai.runtime_learning_checkpoint.v1",
        )
        if "checkpoint_json" in payload:
            if "checkpoint" in payload:
                raise EngineProtocolError("runtime learning checkpoint representations are ambiguous")
            self._learning_checkpoint_json(
                payload["checkpoint_json"], tenant_id=tenant, partition_id=partition,
            )
            # The parsed numeric values are inspection-only. Returning the
            # original wire string preserves exact values through browser UI.
            return payload
        checkpoint = payload.get("checkpoint")
        if not isinstance(checkpoint, Mapping):
            raise EngineProtocolError("runtime learning checkpoint is missing")
        try:
            legacy_json = json.dumps(
                checkpoint, allow_nan=False, ensure_ascii=False, separators=(",", ":"),
            ).encode("utf-8", errors="strict")
        except (TypeError, ValueError, RecursionError, OverflowError) as exc:
            raise EngineProtocolError("runtime learning checkpoint must be finite JSON") from exc
        if len(legacy_json) > 256 * 1024:
            raise EngineProtocolError("runtime learning checkpoint exceeds its byte limit")
        if (checkpoint.get("schema_version") != "skeleton.runtime.learning.checkpoint.v1"
                or checkpoint.get("tenant_id") != tenant or checkpoint.get("partition_id") != partition):
            raise EngineProtocolError("runtime learning checkpoint scope differs")
        return payload

    async def configure_runtime_learning_checkpoint(
        self, *, actor_id: str, tenant_id: str, partition_id: str, action: str,
        expected_policy_version: int, expected_state_version: int,
        model_selection_digest: str, checkpoint: Mapping[str, Any] | None = None,
        checkpoint_json: str | None = None,
        trace_id: str | None = None,
    ) -> dict[str, Any]:
        actor = _text(actor_id, "actor_id", maximum=512)
        tenant = _text(tenant_id, "tenant_id", maximum=512)
        partition = _text(partition_id, "partition_id", maximum=64)
        if (re.fullmatch(r"[0-9a-f]{64}", partition) is None
                or re.fullmatch(r"[0-9a-f]{64}", model_selection_digest) is None):
            raise EngineProtocolError("runtime learning model or partition identity is invalid")
        if action not in {"import", "reset", "restore_last_healthy"}:
            raise EngineProtocolError("runtime learning action is invalid")
        representations = int(checkpoint is not None) + int(checkpoint_json is not None)
        if action == "import" and representations != 1:
            raise EngineProtocolError("checkpoint import requires exactly one checkpoint or checkpoint_json")
        if action != "import" and representations:
            raise EngineProtocolError("only import accepts a checkpoint payload")
        body: dict[str, Any] = {
            "actor_id": actor, "tenant_id": tenant, "action": action,
            "expected_policy_version": _positive_int(expected_policy_version, "expected_policy_version", maximum=2**63 - 1),
            "expected_state_version": _positive_int(expected_state_version, "expected_state_version", maximum=2**63 - 1),
            "model_selection_digest": model_selection_digest,
        }
        if checkpoint is not None:
            if not isinstance(checkpoint, Mapping):
                raise EngineProtocolError("runtime learning checkpoint must be an object")
            try:
                encoded = json.dumps(
                    checkpoint, allow_nan=False, ensure_ascii=False, separators=(",", ":"),
                ).encode("utf-8", errors="strict")
            except (TypeError, ValueError, RecursionError) as exc:
                raise EngineProtocolError("runtime learning checkpoint must be finite JSON") from exc
            if len(encoded) > 256 * 1024:
                raise EngineProtocolError("runtime learning checkpoint exceeds its byte limit")
            body["checkpoint"] = dict(checkpoint)
        if checkpoint_json is not None:
            self._learning_checkpoint_json(
                checkpoint_json, tenant_id=tenant, partition_id=partition,
            )
            body["checkpoint_json"] = checkpoint_json
        payload = await self._request(
            "POST", "/runtime-control/learning/partitions/" + partition + "/checkpoint",
            json_body=body, trace_id=trace_id, max_response_bytes=384 * 1024,
            surface_validation_rejection=True,
        )
        self._learning_checkpoint_identity(
            payload, actor_id=actor, tenant_id=tenant, partition_id=partition,
            schema="skeleton.ai.runtime_learning_control.v1",
        )
        if not isinstance(payload.get("receipt"), Mapping) or not isinstance(payload.get("runtime"), Mapping):
            raise EngineProtocolError("runtime learning mutation receipt is incomplete")
        receipt = payload["receipt"]
        mutation = receipt.get("learning_checkpoint")
        if (receipt.get("schema_version") != "skeleton.runtime.control.event.v1"
                or receipt.get("tenant_id") != tenant
                or receipt.get("version") != expected_policy_version + 1
                or not isinstance(mutation, Mapping)
                or mutation.get("partition_id") != partition or mutation.get("action") != action
                or mutation.get("model_selection_digest") != model_selection_digest
                or mutation.get("previous_state_version") != expected_state_version
                or type(mutation.get("state_version")) is not int
                or mutation["state_version"] <= expected_state_version):
            raise EngineProtocolError("runtime learning mutation receipt binding differs")
        for value in (receipt.get("receipt_digest"), mutation.get("state_digest"), mutation.get("previous_state_digest")):
            if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
                raise EngineProtocolError("runtime learning mutation digest is invalid")
        self._runtime_control_state(payload["runtime"], actor_id=actor, tenant_id=tenant)
        if payload["runtime"]["policy_version"] < receipt["version"]:
            raise EngineProtocolError("runtime learning mutation projection precedes its commit")
        return dict(payload)

    async def provider_status(
        self,
        *,
        tenant_id: str | None = None,
        trace_id: str | None = None,
    ) -> dict[str, Any]:
        """Read non-secret provider identity from the canonical engine."""

        payload = await self._request(
            "GET",
            "/providers",
            params=({} if tenant_id is None else {"tenant_id": _text(tenant_id, "tenant_id", maximum=512)}),
            trace_id=trace_id,
        )
        active = _text(
            payload.get("active"),
            "provider_status.active",
            maximum=128,
        )
        available = payload.get("available")
        if not isinstance(available, bool):
            raise EngineProtocolError("provider_status.available must be boolean")
        raw_providers = payload.get("providers")
        if not isinstance(raw_providers, list) or not 1 <= len(raw_providers) <= 16:
            raise EngineProtocolError("provider_status.providers must contain between 1 and 16 exact models")
        providers: list[dict[str, Any]] = []
        seen: set[tuple[str, str | None]] = set()
        for index, raw in enumerate(raw_providers):
            if not isinstance(raw, Mapping):
                raise EngineProtocolError(f"provider_status.providers[{index}] must be an object")
            item = dict(raw)
            provider_id = _text(
                item.get("id"),
                f"provider_status.providers[{index}].id",
                maximum=128,
            )
            model_id = item.get("model")
            if model_id is not None:
                model_id = _text(model_id, f"provider_status.providers[{index}].model", maximum=256)
            identity = (provider_id, model_id)
            if identity in seen:
                raise EngineProtocolError("provider_status contains duplicate provider/model identity")
            seen.add(identity)
            if "active" in item and not isinstance(item["active"], bool):
                raise EngineProtocolError("provider_status model active flag must be boolean")
            if not isinstance(item.get("available"), bool):
                raise EngineProtocolError(f"provider_status.providers[{index}].available must be boolean")
            providers.append(item)
        if active not in {provider_id for provider_id, _model_id in seen}:
            raise EngineProtocolError("provider_status active provider is not declared")
        if any("active" in item for item in providers):
            active_models = [item for item in providers if item.get("active") is True]
            if len(active_models) != 1 or active_models[0]["id"] != active:
                raise EngineProtocolError("provider_status must identify one exact active model")
        return {
            "active": active,
            "available": available,
            "providers": providers,
        }

    async def status(
        self,
        execution_id: str,
        *,
        actor_id: str,
        tenant_id: str,
        trace_id: str | None = None,
    ) -> dict[str, Any]:
        execution = quote(
            _text(execution_id, "execution_id", maximum=192),
            safe="",
        )
        return await self._request(
            "GET",
            f"/executions/{execution}",
            params={
                "actor_id": _text(actor_id, "actor_id", maximum=512),
                "tenant_id": _text(
                    tenant_id,
                    "tenant_id",
                    maximum=512,
                ),
            },
            trace_id=trace_id,
        )

    async def handoff_binding(
        self,
        execution_id: str,
        *,
        actor_id: str,
        tenant_id: str,
        trace_id: str | None = None,
    ) -> EngineContextBinding:
        execution = quote(
            _text(execution_id, "execution_id", maximum=192),
            safe="",
        )
        actor = _text(actor_id, "actor_id", maximum=512)
        tenant = _text(tenant_id, "tenant_id", maximum=512)
        payload = await self._request(
            "GET",
            f"/executions/{execution}/handoff",
            params={
                "actor_id": actor,
                "tenant_id": tenant,
            },
            trace_id=trace_id,
        )
        return EngineContextBinding.from_payload(
            payload,
            expected_execution_id=execution_id,
            expected_actor_id=actor,
            expected_tenant_id=tenant,
        )

    async def events(
        self,
        execution_id: str,
        *,
        actor_id: str,
        tenant_id: str,
        trace_id: str | None = None,
    ) -> dict[str, Any]:
        execution = quote(
            _text(execution_id, "execution_id", maximum=192),
            safe="",
        )
        return await self._request(
            "GET",
            f"/executions/{execution}/events",
            params={
                "actor_id": _text(actor_id, "actor_id", maximum=512),
                "tenant_id": _text(
                    tenant_id,
                    "tenant_id",
                    maximum=512,
                ),
            },
            trace_id=trace_id,
        )

    async def cancel(
        self,
        execution_id: str,
        *,
        actor_id: str,
        tenant_id: str,
        reason: str,
        trace_id: str | None = None,
    ) -> dict[str, Any]:
        execution = quote(
            _text(execution_id, "execution_id", maximum=192),
            safe="",
        )
        return await self._request(
            "POST",
            f"/executions/{execution}/cancel",
            json_body={
                "actor_id": _text(
                    actor_id,
                    "actor_id",
                    maximum=512,
                ),
                "tenant_id": _text(
                    tenant_id,
                    "tenant_id",
                    maximum=512,
                ),
                "reason": _text(
                    reason,
                    "reason",
                    maximum=2048,
                ),
            },
            trace_id=trace_id,
        )

    @staticmethod
    def _execution_drain_receipt(payload: object, *, execution_id: str,
                                 actor_id: str, tenant_id: str,
                                 operation_id: str | None = None) -> dict[str, Any]:
        from skeleton.contracts.ai_execution import ExecutionState
        fields = {"schema", "operation_id", "execution_id", "actor_id", "tenant_id",
            "coordinator_generation", "execution_state", "terminal_result_sha256", "driver_state", "drained"}
        if (type(payload) is not dict or set(payload) != fields
                or payload.get("schema") != "skeleton.engine-execution-drain.v1"
                or any(type(payload.get(key)) is not str for key in (
                    "operation_id", "execution_id", "actor_id", "tenant_id", "coordinator_generation",
                    "execution_state", "driver_state"))
                or (payload["execution_id"], payload["actor_id"], payload["tenant_id"])
                != (execution_id, actor_id, tenant_id)
                or operation_id is not None and payload["operation_id"] != operation_id
                or not payload["operation_id"] or payload["operation_id"] != payload["operation_id"].strip()
                or len(payload["operation_id"]) > 192
                or re.fullmatch(r"[0-9a-f]{64}", payload["coordinator_generation"]) is None
                or payload["execution_state"] not in {state.value for state in ExecutionState}
                or payload["driver_state"] not in {"running", "retiring", "idle", "unknown"}
                or type(payload["drained"]) is not bool):
            raise EngineProtocolError("engine drain observation binding is invalid")
        terminal = payload["execution_state"] in EngineClient._TERMINAL_STATES
        digest = payload["terminal_result_sha256"]
        if ((terminal and (type(digest) is not str or re.fullmatch(r"[0-9a-f]{64}", digest) is None))
                or (not terminal and digest is not None)
                or payload["drained"] != (terminal and payload["driver_state"] == "idle")):
            raise EngineProtocolError("engine drain observation custody is inconsistent")
        return dict(payload)

    async def execution_drain(self, execution_id: str, *, actor_id: str, tenant_id: str,
                              trace_id: str | None = None) -> dict[str, Any]:
        """Observe the canonical engine's physical custody without starting work."""
        execution = _text(execution_id, "execution_id", maximum=192)
        actor = _text(actor_id, "actor_id", maximum=512)
        tenant = _text(tenant_id, "tenant_id", maximum=512)
        payload = await self._request("GET", f"/executions/{quote(execution, safe='')}/drain",
            params={"actor_id": actor, "tenant_id": tenant}, trace_id=trace_id,
            max_response_bytes=8192)
        return self._execution_drain_receipt(payload, execution_id=execution, actor_id=actor, tenant_id=tenant)

    async def cancel_and_observe_drain(self, execution_id: str, *, actor_id: str,
            tenant_id: str, reason: str, timeout_s: float = 5.0,
            trace_id: str | None = None) -> dict[str, Any]:
        """Cancel once, then wait only for exact physical drain observations.

        A timed-out observation never cancels a physical task, resubmits work or
        assumes an ambiguous cancellation failed. The retirement caller keeps
        its pending state and may explicitly observe the original identity.
        """
        execution = _text(execution_id, "execution_id", maximum=192)
        actor = _text(actor_id, "actor_id", maximum=512)
        tenant = _text(tenant_id, "tenant_id", maximum=512)
        reason = _text(reason, "reason", maximum=2048)
        timeout = _positive_float(timeout_s, "timeout_s", maximum=30.0)
        started = monotonic()
        generation = None
        attempts = 0
        interval = max(self.config.poll_interval_s, timeout / self.config.max_poll_attempts)
        try:
            async with asyncio.timeout(timeout):
                cancelled = await self.cancel(execution, actor_id=actor, tenant_id=tenant,
                    reason=reason, trace_id=trace_id)
                if (type(cancelled) is not dict or type(cancelled.get("execution_id")) is not str
                        or cancelled["execution_id"] != execution
                        or type(cancelled.get("operation_id")) is not str
                        or not cancelled["operation_id"] or len(cancelled["operation_id"]) > 192
                        or type(cancelled.get("cancellation_requested")) is not bool):
                    raise EngineProtocolError("engine cancellation identity is invalid")
                operation_id = cancelled["operation_id"]
                while attempts < self.config.max_poll_attempts:
                    if monotonic() >= started + timeout:
                        break
                    observed = await self.execution_drain(execution, actor_id=actor,
                        tenant_id=tenant, trace_id=trace_id)
                    observed = self._execution_drain_receipt(observed, execution_id=execution,
                        actor_id=actor, tenant_id=tenant, operation_id=operation_id)
                    if generation is not None and observed["coordinator_generation"] != generation:
                        raise EngineUnavailableError("engine coordinator changed during drain observation")
                    generation = observed["coordinator_generation"]
                    if observed["drained"]:
                        if monotonic() >= started + timeout:
                            raise EngineUnavailableError("engine physical drainage remains pending")
                        return observed
                    attempts += 1
                    delay = min(started + attempts * interval, started + timeout) - monotonic()
                    if delay > 0:
                        await asyncio.sleep(delay)
        except TimeoutError as exc:
            raise EngineUnavailableError("engine physical drainage remains pending") from exc
        raise EngineUnavailableError("engine physical drainage remains pending")

    async def pending_tool_approvals(
        self,
        execution_id: str,
        *,
        actor_id: str,
        tenant_id: str,
        trace_id: str | None = None,
    ) -> tuple[dict[str, str], ...]:
        execution = quote(
            _text(execution_id, "execution_id", maximum=192),
            safe="",
        )
        payload = await self._request(
            "GET",
            f"/executions/{execution}/tool-approvals/pending",
            params={
                "actor_id": _text(actor_id, "actor_id", maximum=512),
                "tenant_id": _text(
                    tenant_id,
                    "tenant_id",
                    maximum=512,
                ),
            },
            trace_id=trace_id,
        )
        if payload.get("execution_id") != execution_id:
            raise EngineProtocolError("pending approval execution identity mismatch")
        raw_pending = payload.get("pending")
        if not isinstance(raw_pending, list):
            raise EngineProtocolError("pending approval response is malformed")
        rows: list[dict[str, str]] = []
        seen_calls: set[str] = set()
        for index, raw in enumerate(raw_pending):
            if not isinstance(raw, Mapping):
                raise EngineProtocolError(f"pending[{index}] must be an object")
            call_id = _text(
                raw.get("call_id"),
                f"pending[{index}].call_id",
                maximum=256,
            )
            if call_id in seen_calls:
                raise EngineProtocolError("pending approval response has duplicate call_id")
            seen_calls.add(call_id)
            tool_id = _text(
                raw.get("tool_id"),
                f"pending[{index}].tool_id",
                maximum=128,
            )
            digest = _text(
                raw.get("arguments_digest"),
                f"pending[{index}].arguments_digest",
                maximum=64,
            )
            if len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest):
                raise EngineProtocolError("pending approval arguments_digest is invalid")
            idem = _text(
                raw.get("idempotency_key"),
                f"pending[{index}].idempotency_key",
                maximum=1024,
            )
            approval_ref = _text(
                raw.get("approval_ref"),
                f"pending[{index}].approval_ref",
                maximum=1024,
            )
            if not approval_ref.startswith("approval:"):
                raise EngineProtocolError("pending approval_ref is invalid")
            rows.append(
                {
                    "call_id": call_id,
                    "tool_id": tool_id,
                    "arguments_digest": digest,
                    "idempotency_key": idem,
                    "approval_ref": approval_ref,
                }
            )
        return tuple(rows)

    async def approve_tool_call(
        self,
        execution_id: str,
        *,
        actor_id: str,
        tenant_id: str,
        call_id: str,
        tool_id: str,
        arguments_digest: str,
        idempotency_key: str,
        expires_at: datetime,
        trace_id: str | None = None,
    ) -> dict[str, Any]:
        execution = quote(
            _text(execution_id, "execution_id", maximum=192),
            safe="",
        )
        expiry = _aware(expires_at, "expires_at")
        digest = _text(
            arguments_digest,
            "arguments_digest",
            maximum=64,
        )
        if len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest):
            raise EngineProtocolError("arguments_digest must be lowercase sha256")
        payload = await self._request(
            "POST",
            f"/executions/{execution}/tool-approvals",
            json_body={
                "actor_id": _text(
                    actor_id,
                    "actor_id",
                    maximum=512,
                ),
                "tenant_id": _text(
                    tenant_id,
                    "tenant_id",
                    maximum=512,
                ),
                "call_id": _text(
                    call_id,
                    "call_id",
                    maximum=256,
                ),
                "tool_id": _text(
                    tool_id,
                    "tool_id",
                    maximum=128,
                ),
                "arguments_digest": digest,
                "idempotency_key": _text(
                    idempotency_key,
                    "idempotency_key",
                    maximum=1024,
                ),
                "expires_at": expiry.isoformat(),
            },
            trace_id=trace_id,
        )
        if payload.get("execution_id") != execution_id:
            raise EngineProtocolError("approval execution identity mismatch")
        approval_id = _text(
            payload.get("approval_id"),
            "approval_id",
            maximum=2048,
        )
        approval_ref = _text(
            payload.get("approval_ref"),
            "approval_ref",
            maximum=1024,
        )
        if not approval_ref.startswith("approval:"):
            raise EngineProtocolError("approval response has invalid approval_ref")
        if payload.get("call_id") != call_id:
            raise EngineProtocolError("approval call identity mismatch")
        if payload.get("tool_id") != tool_id:
            raise EngineProtocolError("approval tool identity mismatch")
        if payload.get("arguments_digest") != digest:
            raise EngineProtocolError("approval arguments identity mismatch")
        result = dict(payload)
        result["approval_id"] = approval_id
        result["approval_ref"] = approval_ref
        return result

    @staticmethod
    def _result_from_events(
        payload: Mapping[str, Any],
    ) -> Mapping[str, Any] | None:
        events = payload.get("events")
        if not isinstance(events, list):
            raise EngineProtocolError("engine events response is missing events")
        result: Mapping[str, Any] | None = None
        seen_ids: set[str] = set()
        last_sequence = -1
        for event in events:
            if not isinstance(event, Mapping):
                raise EngineProtocolError("engine event must be an object")
            event_id = _text(
                event.get("event_id"),
                "event.event_id",
                maximum=4096,
            )
            if event_id in seen_ids:
                raise EngineProtocolError("engine event stream contains duplicate event id")
            seen_ids.add(event_id)
            sequence = event.get("sequence")
            if isinstance(sequence, bool) or not isinstance(sequence, int) or sequence < 0:
                raise EngineProtocolError("engine event sequence is invalid")
            if sequence <= last_sequence:
                raise EngineProtocolError("engine event stream is not strictly ordered")
            last_sequence = sequence
            if event.get("type") == "execution.result":
                if result is not None:
                    raise EngineProtocolError("engine event stream contains multiple terminal results")
                candidate = event.get("result")
                if not isinstance(candidate, Mapping):
                    raise EngineProtocolError("execution.result event is malformed")
                result = candidate
        return result

    async def terminal_result_if_available(
        self,
        *,
        execution_id: str,
        actor_id: str,
        tenant_id: str,
        trace_id: str | None = None,
    ) -> EngineTerminalResult | None:
        """Probe once; return None while running and normalize terminal truth."""

        status = await self.status(
            execution_id,
            actor_id=actor_id,
            tenant_id=tenant_id,
            trace_id=trace_id,
        )
        if _text(status.get("execution_id"), "status.execution_id", maximum=192) != execution_id:
            raise EngineProtocolError("terminal status execution identity mismatch")
        operation_id = _text(status.get("operation_id"), "status.operation_id", maximum=192)
        state = _text(
            status.get("execution_state"),
            "execution_state",
            maximum=64,
        )
        if state not in self._TERMINAL_STATES:
            return None

        events = await self.events(
            execution_id,
            actor_id=actor_id,
            tenant_id=tenant_id,
            trace_id=trace_id,
        )
        if events.get("execution_id") != execution_id:
            raise EngineProtocolError("terminal event projection execution identity mismatch")
        result = self._result_from_events(events)
        if result is None:
            raise EngineProtocolError("terminal engine execution is missing result event")
        if (
            _text(result.get("execution_id"), "result.execution_id", maximum=192) != execution_id
            or _text(result.get("operation_id"), "result.operation_id", maximum=192) != operation_id
        ):
            raise EngineProtocolError("terminal result execution/operation identity mismatch")
        result_status = _text(result.get("status"), "result.status", maximum=64)
        # Qualified/abstained results retain status=degraded while their
        # execution reaches COMPLETED. They still follow the existing
        # non-success publication policy; no other terminal pair may disagree.
        expected_statuses = {"completed", "degraded"} if state == "completed" else {state}
        if result_status not in expected_statuses or (
            status.get("result_status") is not None and status["result_status"] != result_status
        ):
            raise EngineProtocolError("terminal result status conflicts with execution status")
        if state != "completed":
            failure_code = execution_failure_code(result)
            if failure_code is None and status.get("failure_code") is not None:
                failure_code = str(status["failure_code"])
            raise EngineExecutionFailed(
                "engine execution reached non-success terminal state"
                + (" (" + failure_code + ")" if failure_code else ""),
                execution_id=execution_id,
                status=state,
                failure_code=failure_code,
                result=result,
            )
        normalized = EngineTerminalResult.from_payload(result)
        if normalized.execution_id != execution_id:
            raise EngineProtocolError("terminal result execution identity mismatch")
        return normalized

    async def wait_for_terminal(
        self,
        *,
        execution_id: str,
        actor_id: str,
        tenant_id: str,
        trace_id: str | None = None,
        timeout_s: float | None = None,
    ) -> EngineTerminalResult:
        timeout = (
            self.config.execution_timeout_s
            if timeout_s is None
            else _positive_float(
                timeout_s,
                "timeout_s",
                maximum=86_400.0,
            )
        )
        started = monotonic()
        attempts = 0
        interval = max(self.config.poll_interval_s, timeout / self.config.max_poll_attempts)
        deadline = started + timeout
        try:
            # One poll can read status, events and the terminal result. Their
            # individual HTTP deadlines cannot extend this aggregate wait.
            async with asyncio.timeout(timeout):
                while True:
                    # Spread the fixed read allowance across this observation
                    # window. Fast responses must not consume a long-running
                    # execution's entire request budget near its start.
                    scheduled = min(deadline, started + attempts * interval)
                    if attempts >= self.config.max_poll_attempts:
                        scheduled = deadline
                    delay = scheduled - monotonic()
                    if delay > 0:
                        await asyncio.sleep(delay)
                    if monotonic() >= deadline or attempts >= self.config.max_poll_attempts:
                        raise EngineUnavailableError("engine execution did not reach terminal state in time")
                    attempts += 1

                    terminal = await self.terminal_result_if_available(
                        execution_id=execution_id,
                        actor_id=actor_id,
                        tenant_id=tenant_id,
                        trace_id=trace_id,
                    )
                    if terminal is not None:
                        if monotonic() - started >= timeout:
                            raise EngineUnavailableError(
                                "engine execution did not reach terminal state in time"
                            )
                        return terminal

        except TimeoutError as exc:
            raise EngineUnavailableError("engine execution did not reach terminal state in time") from exc

    async def _recover_ambiguous_submit(
        self,
        command: EngineExecutionCommand,
    ) -> bool:
        """Return True only when status proves the deterministic execution exists."""

        try:
            status = await self.status(
                command.execution_request.execution_id,
                actor_id=command.operation.actor_id,
                tenant_id=command.operation.tenant_id,
                trace_id=command.operation.trace_id,
            )
        except EngineNotFoundError:
            return False

        operation_id = _text(
            status.get("operation_id"),
            "status.operation_id",
            maximum=192,
        )
        execution_id = _text(
            status.get("execution_id"),
            "status.execution_id",
            maximum=192,
        )
        if operation_id != command.operation.operation_id:
            raise EngineProtocolError("recovered engine status operation identity mismatch")
        if execution_id != command.execution_request.execution_id:
            raise EngineProtocolError("recovered engine status execution identity mismatch")
        return True

    @staticmethod
    def _validate_ack_identity(
        ack: Mapping[str, Any],
        command: EngineExecutionCommand,
    ) -> str:
        execution_id = _text(
            ack.get("execution_id"),
            "ack.execution_id",
            maximum=192,
        )
        if execution_id != command.execution_request.execution_id:
            raise EngineProtocolError("engine acknowledgement execution identity mismatch")
        ack_operation = _text(
            ack.get("operation_id"),
            "ack.operation_id",
            maximum=192,
        )
        if ack_operation != command.operation.operation_id:
            raise EngineProtocolError("engine acknowledgement operation identity mismatch")
        return execution_id

    async def _cancel_after_client_abort(
        self,
        command: EngineExecutionCommand,
    ) -> None:
        """Best-effort bounded durable cancellation after caller interruption."""

        identity = (
            command.operation.tenant_id,
            command.operation.actor_id,
            command.execution_request.execution_id,
        )
        cleanup = self._cancel_cleanups.get(identity)
        if cleanup is None:
            # Each request has its own absolute transport deadline. Retain and
            # observe cleanup until that deadline, without allowing repeated
            # disconnects to create unlimited detached requests.
            if len(self._cancel_cleanups) >= self._MAX_CANCEL_CLEANUPS:
                return
            cleanup = asyncio.create_task(
                self.cancel(
                    command.execution_request.execution_id,
                    actor_id=command.operation.actor_id,
                    tenant_id=command.operation.tenant_id,
                    reason="client_cancelled",
                    trace_id=command.operation.trace_id,
                )
            )
            self._cancel_cleanups[identity] = cleanup

            def observe_cleanup(finished: asyncio.Task[Any]) -> None:
                if self._cancel_cleanups.get(identity) is finished:
                    self._cancel_cleanups.pop(identity, None)
                if not finished.cancelled():
                    finished.exception()

            cleanup.add_done_callback(observe_cleanup)

        # A client can outlive an application-loop restart. An already admitted
        # cleanup on another loop is never a reason to issue another cancel or
        # to await a foreign-loop task during caller cancellation.
        if cleanup.get_loop() is not asyncio.get_running_loop():
            return
        try:
            await asyncio.wait_for(
                asyncio.shield(cleanup),
                timeout=min(self.config.request_timeout_s, 5.0),
            )
        except (asyncio.CancelledError, Exception):
            # The caller cancellation remains primary. The engine execution is
            # durable, so a failed cleanup request can still be reconciled by
            # explicit status/cancel or server-side deadline/recovery policy.
            return

    async def execute(
        self,
        command: EngineExecutionCommand,
    ) -> EngineTerminalResult:
        if not isinstance(command, EngineExecutionCommand):
            raise TypeError("command must be EngineExecutionCommand")

        execution_id = command.execution_request.execution_id
        try:
            try:
                ack = await self.submit(command)
            except EngineUnavailableError as first_error:
                try:
                    recovered = await self._recover_ambiguous_submit(command)
                except EngineUnavailableError:
                    raise first_error
                if not recovered:
                    try:
                        ack = await self.submit(command)
                    except EngineUnavailableError as retry_error:
                        try:
                            recovered = await self._recover_ambiguous_submit(command)
                        except (EngineNotFoundError, EngineUnavailableError):
                            raise retry_error
                        if not recovered:
                            raise retry_error
                    else:
                        execution_id = self._validate_ack_identity(ack, command)
                else:
                    execution_id = command.execution_request.execution_id
            else:
                execution_id = self._validate_ack_identity(ack, command)

            return await self.wait_for_terminal(
                execution_id=execution_id,
                actor_id=command.operation.actor_id,
                tenant_id=command.operation.tenant_id,
                trace_id=command.operation.trace_id,
            )
        except asyncio.CancelledError:
            await self._cancel_after_client_abort(command)
            raise


__all__ = [
    "EngineAuthorizationError",
    "EngineClient",
    "EngineClientConfig",
    "EngineClientError",
    "EngineConflictError",
    "EngineExecutionFailed",
    "EngineNotFoundError",
    "EngineProtocolError",
    "EngineRequestRejectedError",
    "EngineTerminalResult",
    "EngineUnavailableError",
    "command_from_context",
    "normalise_engine_origin",
]
