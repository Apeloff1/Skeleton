"""Closed, lazy selectors for the installed capability libraries."""
from __future__ import annotations

from functools import lru_cache
from hashlib import sha256
from types import ModuleType

from ._indexed import INDEXES


@lru_cache(maxsize=len(INDEXES))
def _index(package: str) -> tuple[str, ...]:
    _, count, _, resource, expected = INDEXES[package]
    with resource().open("rb") as stream:
        raw = stream.read(512 * 1024 + 1)
    if len(raw) > 512 * 1024 or sha256(raw.replace(b"\r\n", b"\n")).hexdigest() != expected:
        raise ValueError("Installed capability index has changed")
    rows = raw.decode("ascii").splitlines()[1:]
    if len(rows) != count:
        raise ValueError("Incomplete capability index")
    return tuple(rows)


def load_capability(package: str, ordinal: int) -> ModuleType:
    """Resolve only an installed 1-based selector. CSV cells never name imports."""
    if type(package) is not str or package not in INDEXES:
        raise ValueError("Unknown capability package")
    prefix, count, resolve, _, _ = INDEXES[package]
    if type(ordinal) is not int or not 1 <= ordinal <= count:
        raise ValueError("Capability number outside the package")
    row = _index(package)[ordinal - 1].split(",")
    module = resolve(ordinal)
    expected = f"{prefix}-{ordinal:04d}"
    if (module.__name__ != package + "." + row[1 if prefix.startswith("SCAT-") else 2]
            or module.CAP_ID != expected or row[0] != expected
            or module.STORED_PROSE != 0 or module.contract()["id"] != expected
            or module.security().get("network") != 0):
        raise ValueError("Capability identity or storage contract mismatch")
    return module
