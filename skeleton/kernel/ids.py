"""String identities shared by the kernel, Jeeves and Forge."""

from __future__ import annotations

import re
from typing import Self
import uuid

from skeleton.kernel.errors import InvalidIdentifierError
from skeleton.kernel.primitives import BlueprintId, UserId


class _GeneratedId(str):
    """A generated identifier has exactly one namespace and wire format."""

    _prefix: str
    _digits = 12

    @classmethod
    def new(cls) -> Self:
        return cls(f"{cls._prefix}-{uuid.uuid4().hex[:cls._digits]}")

    @classmethod
    def parse(cls, value: str) -> Self:
        if not isinstance(value, str) or not re.fullmatch(
            rf"{cls._prefix}-[0-9a-f]{{{cls._digits}}}", value
        ):
            raise InvalidIdentifierError(f"Invalid generated {cls.__name__}")
        return cls(value)


class AgentId(_GeneratedId):
    """Direct construction also supports explicit names in rosters and ballots."""

    _prefix = "agent"
    _digits = 32

    def __new__(cls, value: str) -> Self:
        if not isinstance(value, str) or not value or value.strip() != value or not value.isprintable():
            raise InvalidIdentifierError("Expected a nonempty agent identity")
        return super().__new__(cls, value)


class SessionId(_GeneratedId):
    """Identity primitive for Jeeves sessions."""

    _prefix = "sess"


class MemoryId(_GeneratedId):
    """Identity primitive for RagMemory entries."""

    _prefix = "mem"


class PipelineRunId(_GeneratedId):
    """Identity primitive for pipeline runs."""

    _prefix = "run"


def parse_any(value: str) -> str:
    """Parse a generated kernel ID. Explicit agent names require AgentId(name)."""
    if isinstance(value, str):
        for kind in (AgentId, SessionId, MemoryId, PipelineRunId):
            if value.startswith(kind._prefix + "-"):
                return kind.parse(value)
        # The two primitives in kernel.primitives issue plain strings.
        if re.fullmatch(r"bp-[0-9a-f]{12}", value):
            return value
        if re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", value):
            return value
    raise InvalidIdentifierError("Unknown generated identifier")


__all__ = ["UserId", "BlueprintId", "AgentId", "SessionId", "MemoryId", "PipelineRunId", "parse_any"]
