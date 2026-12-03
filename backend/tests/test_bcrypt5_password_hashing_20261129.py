"""Password hashing on bcrypt 5 without passlib.

The fixed hashes below were produced by bcrypt 4.3.0 (the previous pin), which
silently truncated secrets to 72 bytes. bcrypt 5 raises ValueError instead, so
the helpers truncate explicitly; these tests prove stored hashes still verify.
They are test-only fixtures for throwaway passwords, not credentials.
"""

from __future__ import annotations

import bcrypt
import pytest

from core.security_v2 import BCRYPT_MAX_PASSWORD_BYTES, bcrypt_hash, bcrypt_secret, bcrypt_verify
from routes import gameforge_auth

LONG_PASSWORD = "correct horse battery staple " * 4  # 116 bytes
LEGACY_LONG_2B_R12 = "$2b$12$MdbymMsl2It/2ji5/iwhC.tpUt/fX1qLhuupnKwYifDGLV6pKIPRi"
LEGACY_UNICODE_2A_R10 = "$2a$10$KbptnM1FWrdnRFIFQJWHtuazoGkLEdCUXHkNBXg8Di7Dsb81H/10W"
UNICODE_PASSWORD = "pässwörd-ÆØÅ"
LEGACY_SHORT_2B_R10 = "$2b$10$RW1J0HPrVAo6eM0smXUF9O.7CRUFwtJampNdIe5YdLqza/SubDZQC"


def test_secret_is_first_72_utf8_bytes() -> None:
    assert BCRYPT_MAX_PASSWORD_BYTES == 72
    assert bcrypt_secret("abc") == b"abc"
    assert bcrypt_secret(LONG_PASSWORD) == LONG_PASSWORD.encode("utf-8")[:72]
    assert len(bcrypt_secret("é" * 100)) == 72  # byte budget, not characters


def test_hash_and_verify_roundtrip_with_long_password() -> None:
    hashed = bcrypt_hash(LONG_PASSWORD, rounds=4)
    assert hashed.startswith("$2b$04$")
    assert bcrypt_verify(LONG_PASSWORD, hashed) == (True, True)  # rounds 4 < 12 -> rehash
    assert bcrypt_verify("wrong password", hashed) == (False, False)
    # Same behaviour bcrypt<5 had: only the first 72 bytes count.
    assert bcrypt_verify(LONG_PASSWORD[:72] + "different tail", hashed)[0] is True


def test_default_work_factor_does_not_ask_for_rehash() -> None:
    hashed = bcrypt_hash("s3cret-pass")
    assert hashed.startswith("$2b$12$")
    assert bcrypt_verify("s3cret-pass", hashed) == (True, False)


@pytest.mark.parametrize("password,stored", [
    (LONG_PASSWORD, LEGACY_LONG_2B_R12),
    (UNICODE_PASSWORD, LEGACY_UNICODE_2A_R10),
    ("short-legacy", LEGACY_SHORT_2B_R10),
])
def test_hashes_from_bcrypt_4_still_verify(password: str, stored: str) -> None:
    ok, _ = bcrypt_verify(password, stored)
    assert ok is True
    assert gameforge_auth.verify_password(password, stored) is True
    assert bcrypt_verify(password + "x" if len(password.encode()) < 72 else "nope", stored)[0] is False


def test_gameforge_auth_and_security_v2_agree() -> None:
    a = gameforge_auth.hash_password(LONG_PASSWORD)
    b = bcrypt_hash(LONG_PASSWORD, rounds=4)
    assert bcrypt_verify(LONG_PASSWORD, a)[0] is True
    assert gameforge_auth.verify_password(LONG_PASSWORD, b) is True


def test_malformed_hash_fails_closed() -> None:
    assert bcrypt_verify("anything", "not-a-bcrypt-hash") == (False, False)
    assert gameforge_auth.verify_password("anything", "$2b$12$short") is False


def test_runs_on_supported_bcrypt_major() -> None:
    major = int(bcrypt.__version__.split(".")[0])
    assert major in (4, 5)
