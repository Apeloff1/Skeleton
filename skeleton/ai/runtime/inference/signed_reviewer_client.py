"""Pinned TLS and Ed25519 signed verdicts for an independently operated reviewer.

No model request may supply the reviewer endpoint, trust anchor, or TLS
context. The application root must deploy and audit the independent signer;
this client verifies signed evidence but cannot certify physical isolation.
"""
from __future__ import annotations

import base64
import hashlib
import json
import ipaddress
import re
import secrets
import ssl
import threading
import time
from urllib.parse import urlsplit

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from skeleton.context.pre_delivery_guard import ReviewVerdict
from .reviewer_custody import ReviewerCustodyError, ReviewerTrustAnchor
from skeleton.context.review_envelope import (
    BoundReviewVerdict, ReviewEnvelope, ReviewEnvelopeError, MAX_VERDICT_BYTES,
    VERDICT_FIELDS, VERDICT_SCHEMA, canonical_bound_verdict, parse_closed_json,
    validate_custody_challenge,
)

_MAX_TEXT = 1_048_576
_MAX_RESPONSE = 8192
_DOMAIN = b"skeleton.guard.signed-review.v1\x00"


def _now() -> float:
    return time.monotonic()


def _bounded_headers(response: httpx.Response, limit: int) -> None:
    """Reject compression and declared oversize before buffering any payload."""
    encoding = response.headers.get("content-encoding", "identity").lower()
    if encoding not in ("", "identity"):
        raise ReviewerCustodyError("reviewer encoded response denied")
    length = response.headers.get("content-length")
    if length is not None and (not length.isascii() or not length.isdecimal()
                               or len(length) > 12 or int(length) > limit):
        raise ReviewerCustodyError("reviewer response length invalid")


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Reject duplicate keys before checking signed canonical fields.

    Python's default JSON parser silently keeps the last occurrence. A
    signer/verifier pair with different duplicate-key behavior could disagree
    on the exact security verdict despite a valid signature.
    """
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate reviewer JSON field")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> None:
    raise ValueError("nonfinite reviewer JSON value")


def canonical_verdict(fields: dict[str, object]) -> bytes:
    return _DOMAIN + json.dumps(
        fields, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
        allow_nan=False,
    ).encode("utf-8")


class SignedReviewerClient:
    """Sync signed preflight reviewer and async signed activation challenge."""

    def __init__(
        self, *, base_url: str, trust_anchor: ReviewerTrustAnchor,
        tls_context: ssl.SSLContext, timeout_seconds: float = 3.0,
        protocol_version: int = 1, review_policy_sha256: str | None = None,
        local_hosts: tuple[str, ...] = ("localhost", "local-reviewer"),
    ) -> None:
        if type(trust_anchor) is not ReviewerTrustAnchor:
            raise ReviewerCustodyError("reviewer trust anchor required")
        if (not isinstance(tls_context, ssl.SSLContext)
                or tls_context.verify_mode != ssl.CERT_REQUIRED
                or tls_context.check_hostname is not True):
            raise ReviewerCustodyError("reviewer TLS hostname verification required")
        if type(protocol_version) is not int or protocol_version not in (1, 2):
            raise ReviewerCustodyError("reviewer protocol invalid")
        maximum_timeout = 30 if protocol_version == 2 else 5
        if type(timeout_seconds) not in (float, int) or not 0 < timeout_seconds <= maximum_timeout:
            raise ReviewerCustodyError("reviewer timeout invalid")
        if type(base_url) is not str or len(base_url) > 2048:
            raise ReviewerCustodyError("reviewer endpoint invalid")
        try:
            parsed = urlsplit(base_url)
            valid = (
                parsed.scheme == "https" and bool(parsed.hostname)
                and parsed.username is None and parsed.password is None
                and parsed.path in ("", "/") and not parsed.query
                and not parsed.fragment
                and all(ord(c) < 128 for c in parsed.netloc)
            )
            _ = parsed.port
        except ValueError:
            valid = False
        if not valid:
            raise ReviewerCustodyError("reviewer HTTPS endpoint required")
        if protocol_version == 2:
            if (type(review_policy_sha256) is not str
                    or re.fullmatch(r"[0-9a-f]{64}", review_policy_sha256) is None
                    or trust_anchor.review_policy_sha256 != review_policy_sha256):
                raise ReviewerCustodyError("v2 reviewer policy trust anchor required")
            if (type(local_hosts) is not tuple or not 1 <= len(local_hosts) <= 32
                    or any(type(host) is not str or re.fullmatch(r"[a-zA-Z0-9-]{1,63}", host) is None
                           for host in local_hosts)):
                raise ReviewerCustodyError("reviewer local hostname allowlist invalid")
            hostname = parsed.hostname
            try:
                address = ipaddress.ip_address(hostname)
                local = address.is_loopback or any(address in network for network in (
                    ipaddress.ip_network("10.0.0.0/8"), ipaddress.ip_network("172.16.0.0/12"),
                    ipaddress.ip_network("192.168.0.0/16"), ipaddress.ip_network("fc00::/7"),
                ) if address.version == network.version)
            except ValueError:
                local = hostname in local_hosts
            if not local:
                raise ReviewerCustodyError("v2 reviewer must use an operator-pinned local endpoint")
        self._base_url = base_url.rstrip("/")
        self._tls_context = tls_context
        self._timeout_seconds = float(timeout_seconds)
        self._anchor = trust_anchor
        self._protocol_version = protocol_version
        self._review_policy_sha256 = review_policy_sha256
        self._nonce_lock = threading.Lock()
        self._review_nonces: dict[str, int] = {}
        self._key = Ed25519PublicKey.from_public_bytes(
            trust_anchor.ed25519_public_key
        )
        options = dict(
            verify=tls_context, timeout=timeout_seconds, trust_env=False,
            follow_redirects=False,
            limits=httpx.Limits(max_connections=2, max_keepalive_connections=1),
        )
        self._sync = httpx.Client(**options)
        self._async = httpx.AsyncClient(**options)

    def __call__(self, untrusted_text: str, context_sha256: str) -> ReviewVerdict:
        if self._protocol_version != 1:
            raise ReviewerCustodyError("protected v2 review cannot downgrade to legacy text review")
        if type(untrusted_text) is not str or type(context_sha256) is not str:
            raise ReviewerCustodyError("reviewer input invalid")
        try:
            raw = untrusted_text.encode("utf-8", errors="strict")
        except UnicodeError:
            raise ReviewerCustodyError("reviewer text invalid") from None
        if not 1 <= len(raw) <= _MAX_TEXT:
            raise ReviewerCustodyError("reviewer text exceeds bound")
        if hashlib.sha256(raw).hexdigest() != context_sha256:
            raise ReviewerCustodyError("reviewer digest mismatch")
        nonce = secrets.token_hex(24)
        request = dict(
            schema="skeleton.guard.review-request.v1", nonce=nonce,
            context_sha256=context_sha256, untrusted_text=untrusted_text,
        )
        deadline = _now() + self._timeout_seconds
        try:
            with self._sync.stream(
                "POST", self._base_url + "/v1/review", json=request,
                headers={"Accept": "application/json"},
            ) as response:
                if response.status_code != 200:
                    raise ReviewerCustodyError("reviewer unavailable")
                _bounded_headers(response, _MAX_RESPONSE)
                body = bytearray()
                for chunk in response.iter_raw(chunk_size=4096):
                    if _now() >= deadline:
                        raise ReviewerCustodyError("reviewer total deadline elapsed")
                    body.extend(chunk)
                    if len(body) > _MAX_RESPONSE:
                        raise ReviewerCustodyError("reviewer response exceeds bound")
                if _now() >= deadline:
                    raise ReviewerCustodyError("reviewer total deadline elapsed")
        except ReviewerCustodyError:
            raise
        except Exception:
            raise ReviewerCustodyError("reviewer transport unavailable") from None
        try:
            doc = json.loads(
                body, object_pairs_hook=_unique_json_object,
                parse_constant=_reject_json_constant,
            )
            required = {
                "schema", "nonce", "context_sha256", "reviewer_id",
                "allowed", "reason_code", "signature",
            }
            if type(doc) is not dict or set(doc) != required:
                raise ValueError("review fields")
            if (doc["schema"] != "skeleton.guard.signed-review.v1"
                    or doc["nonce"] != nonce
                    or doc["context_sha256"] != context_sha256
                    or doc["reviewer_id"] != self._anchor.authority_id
                    or type(doc["allowed"]) is not bool
                    or type(doc["reason_code"]) is not str
                    or not 1 <= len(doc["reason_code"]) <= 128
                    or any(not 33 <= ord(c) <= 126 for c in doc["reason_code"])
                    or type(doc["signature"]) is not str):
                raise ValueError("review binding")
            signature = base64.b64decode(doc.pop("signature"), validate=True)
            if len(signature) != 64:
                raise ValueError("review signature")
            self._key.verify(signature, canonical_verdict(doc))
        except (ValueError, TypeError, KeyError, UnicodeError, InvalidSignature):
            raise ReviewerCustodyError("signed reviewer verdict untrusted") from None
        return ReviewVerdict(
            doc["allowed"], context_sha256, self._anchor.authority_id,
            doc["reason_code"],
        )

    @property
    def protocol_version(self) -> int:
        return self._protocol_version

    @property
    def review_policy_sha256(self) -> str | None:
        return self._review_policy_sha256

    def review_bound(self, envelope: ReviewEnvelope) -> BoundReviewVerdict:
        """Verify a one-use signed decision over an exact v2 phase envelope."""
        if self._protocol_version != 2 or type(envelope) is not ReviewEnvelope:
            raise ReviewerCustodyError("bound v2 reviewer/envelope required")
        self._verify_bound_transport()
        try:
            fields = envelope.to_dict()
        except ReviewEnvelopeError:
            raise ReviewerCustodyError("bound review envelope invalid") from None
        with self._nonce_lock:
            instant = time.time()
            self._review_nonces = {nonce: expiry for nonce, expiry in self._review_nonces.items()
                                   if expiry > instant}
            if fields["nonce"] in self._review_nonces or len(self._review_nonces) >= 512:
                raise ReviewerCustodyError("bound review nonce reused or capacity exhausted")
            self._review_nonces[fields["nonce"]] = fields["expires_at"]
        deadline = _now() + self._timeout_seconds
        try:
            with self._sync.stream(
                "POST", self._base_url + "/v2/review", content=envelope.canonical_bytes,
                headers={"Accept": "application/json", "Content-Type": "application/json"},
            ) as response:
                if response.status_code != 200:
                    raise ReviewerCustodyError("bound reviewer unavailable")
                _bounded_headers(response, MAX_VERDICT_BYTES)
                if response.headers.get("content-type", "").split(";", 1)[0].lower() != "application/json":
                    raise ReviewerCustodyError("bound reviewer response type invalid")
                body = bytearray()
                for chunk in response.iter_raw(chunk_size=4096):
                    if _now() >= deadline:
                        raise ReviewerCustodyError("bound reviewer total deadline elapsed")
                    body.extend(chunk)
                    if len(body) > MAX_VERDICT_BYTES:
                        raise ReviewerCustodyError("bound reviewer response exceeds bound")
                if _now() >= deadline:
                    raise ReviewerCustodyError("bound reviewer total deadline elapsed")
            envelope.to_dict()  # Expiration cannot be overridden by a valid signature.
            doc = parse_closed_json(bytes(body), maximum=MAX_VERDICT_BYTES)
            if set(doc) != VERDICT_FIELDS | {"signature"}:
                raise ReviewEnvelopeError("bound verdict fields invalid")
            signature = base64.b64decode(doc.pop("signature"), validate=True)
            if (len(signature) != 64 or doc["schema"] != VERDICT_SCHEMA
                    or any(doc[key] != fields[key] for key in ("nonce", "stage", "binding_sha256", "policy_sha256"))
                    or doc["review_policy_sha256"] != self._review_policy_sha256
                    or doc["reviewer_id"] != self._anchor.authority_id
                    or doc["deployment_domain"] != self._anchor.deployment_domain
                    or self._anchor.review_policy_sha256 != self._review_policy_sha256
                    or type(doc["allowed"]) is not bool
                    or type(doc["reason_code"]) is not str
                    or re.fullmatch(r"[a-z][a-z0-9_.:-]{0,127}", doc["reason_code"]) is None):
                raise ReviewEnvelopeError("bound verdict identity differs")
            self._key.verify(signature, canonical_bound_verdict(doc))
        except ReviewerCustodyError:
            raise
        except Exception:
            raise ReviewerCustodyError("bound signed reviewer verdict untrusted or unavailable") from None
        return BoundReviewVerdict(**{key: doc[key] for key in (
            "allowed", "stage", "nonce", "binding_sha256", "policy_sha256", "review_policy_sha256",
            "reviewer_id", "deployment_domain", "reason_code",
        )})

    async def attest_challenge(self, payload: bytes) -> bytes:
        if type(payload) is not bytes or not 1 <= len(payload) <= 4096:
            raise ReviewerCustodyError("reviewer challenge invalid")
        if self._protocol_version == 2:
            self._verify_bound_transport()
            try:
                fields = validate_custody_challenge(payload)
                if (fields["authority_id"] != self._anchor.authority_id
                        or fields["deployment_domain"] != self._anchor.deployment_domain
                        or fields["review_policy_sha256"] != self._review_policy_sha256):
                    raise ReviewEnvelopeError("custody signer binding differs")
            except ReviewEnvelopeError:
                raise ReviewerCustodyError("bound reviewer custody challenge invalid") from None
        deadline = _now() + self._timeout_seconds
        try:
            async with self._async.stream(
                "POST", self._base_url + ("/v2/attest" if self._protocol_version == 2 else "/v1/attest"), content=payload,
                headers={"Content-Type": "application/octet-stream"},
            ) as response:
                if response.status_code != 200:
                    raise ReviewerCustodyError("reviewer signer unavailable")
                _bounded_headers(response, 64)
                output = bytearray()
                async for chunk in response.aiter_raw(chunk_size=64):
                    if _now() >= deadline:
                        raise ReviewerCustodyError("reviewer signing deadline elapsed")
                    output.extend(chunk)
                    if len(output) > 64:
                        raise ReviewerCustodyError("reviewer signature exceeds bound")
                if _now() >= deadline:
                    raise ReviewerCustodyError("reviewer signing deadline elapsed")
        except ReviewerCustodyError:
            raise
        except Exception:
            raise ReviewerCustodyError("reviewer signing transport unavailable") from None
        if len(output) != 64:
            raise ReviewerCustodyError("reviewer signature invalid")
        return bytes(output)

    def _verify_bound_transport(self) -> None:
        if (self._tls_context.verify_mode != ssl.CERT_REQUIRED
                or self._tls_context.check_hostname is not True
                or type(self._anchor) is not ReviewerTrustAnchor
                or self._anchor.review_policy_sha256 != self._review_policy_sha256):
            raise ReviewerCustodyError("bound reviewer TLS/policy custody changed")

    async def aclose(self) -> None:
        await self._async.aclose()
        self._sync.close()


__all__ = ["SignedReviewerClient", "canonical_verdict"]
