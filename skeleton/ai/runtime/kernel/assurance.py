"""Kernel assurance primitives.

A small, deterministic boundary for attaching provenance and validation
metadata to existing runtime events without replacing the EventBus model.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import hashlib
import json
from typing import Any, Callable, Mapping, overload


class AssuranceState(str, Enum):
    PENDING = "pending"
    ACCEPTED = "accepted"
    REJECTED = "rejected"


def _payload_digest(payload: Mapping[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class _Digest:
    """Keep the public class calculator and expose the recorded value to event adapters."""

    @overload
    def __get__(self, instance: None, owner: type) -> Callable[[Mapping[str, Any]], str]: ...

    @overload
    def __get__(self, instance: AssuranceEnvelope, owner: type) -> str: ...

    def __get__(self, instance: AssuranceEnvelope | None, owner: type):
        return _payload_digest if instance is None else instance.payload_digest


@dataclass(frozen=True)
class AssuranceEnvelope:
    """Bounded metadata attached to a runtime decision."""

    task_id: str
    source: str
    payload_digest: str
    state: AssuranceState = AssuranceState.PENDING

    digest = _Digest()

    def __post_init__(self) -> None:
        for name, value in (("task_id", self.task_id), ("source", self.source)):
            if not isinstance(value, str) or not value or value.strip() != value or not value.isprintable():
                raise ValueError(f"Invalid assurance {name}")

    @classmethod
    def create(cls, task_id: str, source: str, payload: Mapping[str, Any]) -> "AssuranceEnvelope":
        return cls(
            task_id=task_id,
            source=source,
            payload_digest=cls.digest(payload),
        )

    def accept(self) -> "AssuranceEnvelope":
        return AssuranceEnvelope(
            task_id=self.task_id,
            source=self.source,
            payload_digest=self.payload_digest,
            state=AssuranceState.ACCEPTED,
        )

    def reject(self) -> "AssuranceEnvelope":
        return AssuranceEnvelope(
            task_id=self.task_id,
            source=self.source,
            payload_digest=self.payload_digest,
            state=AssuranceState.REJECTED,
        )
