"""Closed, immutable wire contracts for local pre/postflight review v2.

These commitments describe exact bytes and custody; they do not decide policy
or certify the judgment of a signer or model.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import re
import secrets
import time
from typing import Any

REVIEW_SCHEMA = "skeleton.guard.review-envelope.v2"
VERDICT_SCHEMA = "skeleton.guard.signed-review.v2"
CHALLENGE_SCHEMA = "skeleton.guard.reviewer-custody.v2"
MAX_REQUEST_BYTES = 1_048_576
MAX_VERDICT_BYTES = 8192
MAX_CHALLENGE_BYTES = 4096
MAX_REVIEW_SECONDS = 30
MAX_ROLES = 256
_HEX = re.compile(r"[0-9a-f]{64}\Z")
_NONCE = re.compile(r"[0-9a-f]{48}\Z")
_BINDING_DOMAIN = b"skeleton.guard.review-envelope.v2\x00"
_VERDICT_DOMAIN = b"skeleton.guard.signed-review.v2\x00"
_CHALLENGE_DOMAIN = b"skeleton.guard.reviewer-custody.v2\x00"
AUTHORITY_FIELDS = frozenset({
    "generation_id", "request_id", "trusted_scope", "policy_version", "policy_sha256",
    "source_epoch", "model_artifact_pins", "runtime_artifact_pins",
    "tokenizer_profile_pins", "execution_session_custody",
})
ENVELOPE_FIELDS = AUTHORITY_FIELDS | frozenset({
    "schema", "stage", "nonce", "issued_at", "expires_at", "ordered_roles_and_text",
    "role_merkle_root", "source_snapshot_version", "request_sha256",
    "delivery_contract_sha256", "exact_postflight_output_and_sha256", "binding_sha256",
})
VERDICT_FIELDS = frozenset({
    "schema", "nonce", "stage", "binding_sha256", "policy_sha256",
    "review_policy_sha256", "reviewer_id", "deployment_domain", "allowed", "reason_code",
})
CUSTODY_FIELDS = frozenset({
    "schema", "nonce", "issued_at", "expires_at", "authority_id", "deployment_domain",
    "review_policy_sha256", "tenant_id", "actor_id", "context_id", "epoch",
    "model_digest", "runtime_digest", "tokenizer_digest",
})


class ReviewEnvelopeError(ValueError):
    """A closed review commitment is malformed, stale or inconsistent."""


def canonical_json(value: Any) -> bytes:
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"),
                          ensure_ascii=True, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, UnicodeError, RecursionError):
        raise ReviewEnvelopeError("review JSON invalid") from None


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ReviewEnvelopeError("duplicate review field")
        result[key] = value
    return result


def _constant(_value):
    raise ReviewEnvelopeError("nonfinite review JSON")


def parse_closed_json(raw: bytes, *, maximum: int = MAX_REQUEST_BYTES) -> dict:
    if type(raw) is not bytes or not 1 <= len(raw) <= maximum:
        raise ReviewEnvelopeError("review body exceeds bound")
    try:
        result = json.loads(raw, object_pairs_hook=_unique, parse_constant=_constant)
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise ReviewEnvelopeError("review JSON invalid") from None
    if type(result) is not dict:
        raise ReviewEnvelopeError("review JSON object required")
    return result


def _text(value: Any, label: str, maximum: int = 512, *, ascii_only: bool = False) -> str:
    if type(value) is not str or not 1 <= len(value) <= maximum or value != value.strip():
        raise ReviewEnvelopeError(label + " invalid")
    try:
        encoded = value.encode("utf-8", "strict")
    except UnicodeError:
        raise ReviewEnvelopeError(label + " invalid") from None
    if (len(encoded) > maximum or any(ord(c) < 32 or ord(c) == 127 for c in value)
            or (ascii_only and not value.isascii())):
        raise ReviewEnvelopeError(label + " invalid")
    return value


def _sha(value: Any, label: str) -> str:
    if type(value) is not str or _HEX.fullmatch(value) is None:
        raise ReviewEnvelopeError(label + " invalid")
    return value


def _positive(value: Any, label: str) -> int:
    if type(value) is not int or not 1 <= value <= 2**63 - 1:
        raise ReviewEnvelopeError(label + " invalid")
    return value


def _pin_map(value: Any, label: str, *, session: bool = False) -> dict:
    if type(value) is not dict or not 1 <= len(value) <= 32:
        raise ReviewEnvelopeError(label + " invalid")
    result = {}
    for key, item in value.items():
        _text(key, label + " key", 128, ascii_only=True)
        if session:
            if type(item) is int:
                if key in ("uid", "gid"):
                    if not 0 <= item <= 2**32-1:
                        raise ReviewEnvelopeError(label + " OS identity invalid")
                else:
                    _positive(item, label)
            else:
                _text(item, label, 512)
        else:
            _sha(item, label)
        result[key] = item
    return result


def validate_authority(value: dict) -> dict:
    if type(value) is not dict or set(value) != AUTHORITY_FIELDS:
        raise ReviewEnvelopeError("review authority fields invalid")
    _text(value["generation_id"], "generation", 128, ascii_only=True)
    _text(value["request_id"], "request identity", 128, ascii_only=True)
    scope = value["trusted_scope"]
    if type(scope) is not dict or set(scope) != {"tenant_id", "actor_id", "context_id"}:
        raise ReviewEnvelopeError("review scope fields invalid")
    for item in scope.values():
        _text(item, "review scope")
    _positive(value["policy_version"], "policy version")
    _sha(value["policy_sha256"], "policy digest")
    epoch = _positive(value["source_epoch"], "source epoch")
    if epoch < 2 or epoch % 2:
        raise ReviewEnvelopeError("stable source epoch required")
    for name in ("model_artifact_pins", "runtime_artifact_pins", "tokenizer_profile_pins"):
        _pin_map(value[name], name)
    _pin_map(value["execution_session_custody"], "session custody", session=True)
    return json.loads(canonical_json(value))


@dataclass(frozen=True, slots=True)
class ReviewAuthority:
    _bytes: bytes = field(repr=False)

    @classmethod
    def from_dict(cls, value: dict) -> ReviewAuthority:
        return cls(canonical_json(validate_authority(value)))

    def to_dict(self) -> dict:
        return validate_authority(parse_closed_json(self._bytes))


def binding_digest(fields: dict) -> str:
    return hashlib.sha256(_BINDING_DOMAIN + canonical_json(
        {key: value for key, value in fields.items() if key != "binding_sha256"}
    )).hexdigest()


def validate_review_envelope(value: dict, *, now: float | None = None) -> dict:
    if type(value) is not dict or set(value) != ENVELOPE_FIELDS:
        raise ReviewEnvelopeError("review envelope fields invalid")
    validate_authority({key: value[key] for key in AUTHORITY_FIELDS})
    if value["schema"] != REVIEW_SCHEMA or value["stage"] not in ("preflight", "postflight"):
        raise ReviewEnvelopeError("review stage/schema invalid")
    if type(value["nonce"]) is not str or _NONCE.fullmatch(value["nonce"]) is None:
        raise ReviewEnvelopeError("review nonce invalid")
    issued, expires = value["issued_at"], value["expires_at"]
    if (type(issued) is not int or type(expires) is not int or issued < 1
            or not 1 <= expires - issued <= MAX_REVIEW_SECONDS):
        raise ReviewEnvelopeError("review lifetime invalid")
    instant = time.time() if now is None else now
    if issued > instant + 2 or expires <= instant:
        raise ReviewEnvelopeError("review envelope expired or future-dated")
    if (type(value["source_snapshot_version"]) is not int
            or not 1 <= value["source_snapshot_version"] <= 2**128-1):
        raise ReviewEnvelopeError("source snapshot invalid")
    for name in ("request_sha256", "role_merkle_root", "delivery_contract_sha256"):
        _sha(value[name], name)
    roles = value["ordered_roles_and_text"]
    if type(roles) is not list or not 2 <= len(roles) <= MAX_ROLES:
        raise ReviewEnvelopeError("review roles invalid")
    parts = []
    text_bytes = 0
    for index, item in enumerate(roles):
        if type(item) is not dict or set(item) != {"role", "text"} or type(item["text"]) is not str:
            raise ReviewEnvelopeError("review role fields invalid")
        role = item["role"]
        allowed = {"system"} if index == 0 else {"user"} if index == len(roles)-1 else {"user", "assistant"}
        if type(role) is not str or role not in allowed:
            raise ReviewEnvelopeError("review role ordering invalid")
        if len(item["text"]) > MAX_REQUEST_BYTES:
            raise ReviewEnvelopeError("review text exceeds bound")
        try:
            raw = item["text"].encode("utf-8", "strict")
        except UnicodeError:
            raise ReviewEnvelopeError("review role Unicode invalid") from None
        text_bytes += len(raw)
        if text_bytes > MAX_REQUEST_BYTES:
            raise ReviewEnvelopeError("review text exceeds aggregate bound")
        parts.append((role, raw))
    from skeleton.context.pre_delivery_guard import merkle_root
    if merkle_root(tuple(parts)) != value["role_merkle_root"]:
        raise ReviewEnvelopeError("review role root mismatch")
    if hashlib.sha256(parts[0][1]).hexdigest() != value["policy_sha256"]:
        raise ReviewEnvelopeError("review policy bytes mismatch")
    output = value["exact_postflight_output_and_sha256"]
    if value["stage"] == "preflight":
        if output is not None:
            raise ReviewEnvelopeError("preflight cannot approve an output")
    else:
        if type(output) is not dict or set(output) != {"text", "sha256"} or type(output["text"]) is not str:
            raise ReviewEnvelopeError("postflight output fields invalid")
        _sha(output["sha256"], "output digest")
        if len(output["text"]) > MAX_REQUEST_BYTES:
            raise ReviewEnvelopeError("review output exceeds bound")
        try:
            output_bytes = output["text"].encode("utf-8", "strict")
        except UnicodeError:
            raise ReviewEnvelopeError("output Unicode invalid") from None
        if text_bytes + len(output_bytes) > MAX_REQUEST_BYTES:
            raise ReviewEnvelopeError("review input/output exceeds aggregate bound")
        if hashlib.sha256(output_bytes).hexdigest() != output["sha256"]:
            raise ReviewEnvelopeError("review output digest mismatch")
    encoded = canonical_json(value)
    if len(encoded) > MAX_REQUEST_BYTES:
        raise ReviewEnvelopeError("review envelope exceeds encoded bound")
    if _sha(value["binding_sha256"], "review binding") != binding_digest(value):
        raise ReviewEnvelopeError("review envelope binding mismatch")
    return json.loads(canonical_json(value))


@dataclass(frozen=True, slots=True)
class ReviewEnvelope:
    _bytes: bytes = field(repr=False)

    @classmethod
    def from_dict(cls, value: dict, *, now: float | None = None) -> ReviewEnvelope:
        return cls(canonical_json(validate_review_envelope(value, now=now)))

    def to_dict(self, *, now: float | None = None) -> dict:
        return validate_review_envelope(parse_closed_json(self._bytes), now=now)

    @property
    def canonical_bytes(self) -> bytes:
        self.to_dict()
        return self._bytes

    @property
    def binding_sha256(self) -> str:
        # This is immutable receipt evidence. Its original phase deadline is
        # enforced when sent/accepted, not retroactively after a long generation.
        fields = parse_closed_json(self._bytes)
        return validate_review_envelope(fields, now=fields.get("issued_at"))["binding_sha256"]


def delivery_contract_digest(contract: Any) -> str:
    value = {"format": contract.format, "pattern": contract.pattern,
             "json_schema": contract.json_schema,
             "require_sampler_enforcement": contract.require_sampler_enforcement}
    return hashlib.sha256(canonical_json(value)).hexdigest()


def make_review_envelope(request: Any, snapshot: Any, authority: ReviewAuthority, *,
                         stage: str, delivery_contract: Any,
                         output_text: str | None = None, now: float | None = None) -> ReviewEnvelope:
    if type(authority) is not ReviewAuthority:
        raise ReviewEnvelopeError("trusted review authority required")
    from skeleton.context.pre_delivery_guard import request_parts
    fields = authority.to_dict()
    scope = fields["trusted_scope"]
    if (scope["tenant_id"] != snapshot.tenant_id or scope["context_id"] != snapshot.context_id
            or fields["policy_sha256"] != snapshot.policy_sha256):
        raise ReviewEnvelopeError("review authority crossed snapshot scope")
    issued = int(time.time() if now is None else now)
    output = None
    if stage == "postflight":
        if type(output_text) is not str:
            raise ReviewEnvelopeError("postflight output required")
        output = {"text": output_text, "sha256": hashlib.sha256(output_text.encode("utf-8", "strict")).hexdigest()}
    elif output_text is not None:
        raise ReviewEnvelopeError("preflight output forbidden")
    fields.update({"schema": REVIEW_SCHEMA, "stage": stage, "nonce": secrets.token_hex(24),
                   "issued_at": issued, "expires_at": issued + MAX_REVIEW_SECONDS,
                   "ordered_roles_and_text": [{"role": role, "text": data.decode("utf-8")}
                                              for role, data in request_parts(request)],
                   "role_merkle_root": snapshot.root,
                   "source_snapshot_version": snapshot.snapshot_version,
                   "request_sha256": request.digest,
                   "delivery_contract_sha256": delivery_contract_digest(delivery_contract),
                   "exact_postflight_output_and_sha256": output})
    fields["binding_sha256"] = binding_digest(fields)
    return ReviewEnvelope.from_dict(fields, now=now)


def canonical_bound_verdict(fields: dict) -> bytes:
    if type(fields) is not dict or set(fields) != VERDICT_FIELDS:
        raise ReviewEnvelopeError("signed verdict fields invalid")
    return _VERDICT_DOMAIN + canonical_json(fields)


def canonical_custody_challenge(fields: dict) -> bytes:
    return _CHALLENGE_DOMAIN + canonical_json(fields)


def validate_custody_challenge(payload: bytes, *, now: float | None = None) -> dict:
    if (type(payload) is not bytes or not 1 <= len(payload) <= MAX_CHALLENGE_BYTES
            or not payload.startswith(_CHALLENGE_DOMAIN)):
        raise ReviewEnvelopeError("custody challenge domain/bound invalid")
    fields = parse_closed_json(payload[len(_CHALLENGE_DOMAIN):], maximum=MAX_CHALLENGE_BYTES)
    if set(fields) != CUSTODY_FIELDS or fields["schema"] != CHALLENGE_SCHEMA:
        raise ReviewEnvelopeError("custody challenge fields invalid")
    if type(fields["nonce"]) is not str or _NONCE.fullmatch(fields["nonce"]) is None:
        raise ReviewEnvelopeError("custody nonce invalid")
    for name in ("authority_id", "deployment_domain"):
        _text(fields[name], name, 128, ascii_only=True)
    if fields["authority_id"] == fields["deployment_domain"]:
        raise ReviewEnvelopeError("custody deployment domain invalid")
    for name in ("tenant_id", "actor_id", "context_id"):
        _text(fields[name], name)
    for name in ("review_policy_sha256", "model_digest", "runtime_digest", "tokenizer_digest"):
        _sha(fields[name], name)
    epoch = _positive(fields["epoch"], "custody epoch")
    if epoch < 2 or epoch % 2:
        raise ReviewEnvelopeError("stable custody epoch required")
    issued, expires = fields["issued_at"], fields["expires_at"]
    instant = time.time() if now is None else now
    if (type(issued) is not int or type(expires) is not int or issued < 1
            or not 1 <= expires-issued <= MAX_REVIEW_SECONDS
            or issued > instant+2 or expires <= instant):
        raise ReviewEnvelopeError("custody challenge expired or future-dated")
    if canonical_custody_challenge(fields) != payload:
        raise ReviewEnvelopeError("custody challenge encoding noncanonical")
    return fields


@dataclass(frozen=True, slots=True)
class BoundReviewVerdict:
    allowed: bool
    stage: str
    nonce: str
    binding_sha256: str
    policy_sha256: str
    review_policy_sha256: str
    reviewer_id: str
    deployment_domain: str
    reason_code: str
