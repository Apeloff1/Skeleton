"""
Skeleton Kernel — Core primitives for the v16 platform.

Provides:
- EntropyPool: seeded randomness for reproducible runs
- VectorClock: distributed event ordering
- InvariantLattice: runtime constraint checking
- DomainEvent + EventBus: typed pub/sub messaging with bounded replay
"""

from __future__ import annotations

import random
import time
import uuid
from collections import deque
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple


class SkeletonError(Exception):
    """Base error for all skeleton operations."""

    def __init__(self, message: str, context: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.context = context or {}


class BlueprintError(SkeletonError):
    """Error in blueprint construction or validation."""

    pass


class MaterialisationError(SkeletonError):
    """Error during blueprint materialization."""

    pass


@dataclass(frozen=True)
class DomainEvent:
    """Typed event for the event bus.

    Causal identity fields are excluded from dataclass equality so existing
    callers retain the original value-comparison contract.
    """

    topic: str
    payload: Dict[str, Any] = field(default_factory=dict)
    correlation_id: str = ""
    timestamp: float = field(default_factory=time.time)
    event_id: str = field(default_factory=lambda: uuid.uuid4().hex, compare=False)
    causation_id: Optional[str] = field(default=None, compare=False)

    generated_correlation: bool = field(default=False, compare=False, repr=False)
    # Per-delivery diagnostics stay out of event equality, payload and replay.
    delivery_failures: Tuple[str, ...] = field(default=(), compare=False, repr=False)

    def __len__(self) -> int:
        """Historical callers use len(bus.publish(event)) as the failure count."""
        return len(self.delivery_failures)

    def __bool__(self) -> bool:
        """A published event is valid even when every subscriber succeeded."""
        return True

    @property
    def occurred_at(self) -> float:
        """Compatibility alias for causal consumers."""

        return self.timestamp

    def derive(
        self,
        topic: str,
        payload: Optional[Dict[str, Any]] = None,
        *,
        correlation_id: Optional[str] = None,
    ) -> "DomainEvent":
        """Create a child event preserving this event's causal context."""

        return DomainEvent(
            topic=topic,
            payload=dict(payload or {}),
            correlation_id=self.correlation_id if correlation_id is None else correlation_id,
            causation_id=self.event_id,
            generated_correlation=self.generated_correlation and correlation_id is None,
        )


_correlation_fallback: Optional[Callable[[], str]] = None


def register_correlation_fallback(provider: Optional[Callable[[], str]]) -> None:
    """Optionally supply active correlation when an event omits it.

    Observability installs a ContextVar-backed provider. Passing ``None``
    clears the provider (tests). Failures in the provider are ignored.
    """

    global _correlation_fallback
    _correlation_fallback = provider


def _resolve_correlation_fallback() -> str:
    provider = _correlation_fallback
    if provider is None:
        return ""
    try:
        value = provider()
    except Exception:
        return ""
    if isinstance(value, str):
        return value.strip()
    return ""


class EventBus:
    """Lightweight pub/sub event bus with bounded diagnostic replay."""

    _CORRELATION_KEYS = (
        "correlation_id",
        "request_id",
        "run_id",
        "task_id",
        "call_id",
        "rid",
    )

    def __init__(self, replay_capacity: int = 4096):
        if replay_capacity <= 0:
            raise ValueError("replay_capacity must be positive")
        self._subscribers: Dict[str, List[Callable[[DomainEvent], None]]] = {}
        self._stats: Dict[str, int] = {"published": 0, "subscribed": 0}
        self._replay: Deque[DomainEvent] = deque(maxlen=replay_capacity)
        self._names: Dict[Tuple[str, int], str] = {}

    def subscribe(
        self,
        topic: str,
        handler: Callable[[DomainEvent], None],
        *,
        name: Optional[str] = None,
        replay: bool = False,
    ) -> Callable[[], None]:
        """Subscribe a handler to a topic pattern.

        Returns an idempotent unsubscribe callable. ``name`` is an optional
        diagnostic label (surfaced by :meth:`subscriptions`); it never affects
        routing. With replay, deliver the matching bounded snapshot only to
        this subscriber. Replayed events are never republished or journaled.
        """

        self._subscribers.setdefault(topic, []).append(handler)
        self._stats["subscribed"] += 1
        if name:
            self._names[(topic, id(handler))] = str(name)

        if replay:
            for retained in self.replay(topic):
                self._deliver(handler, retained)

        active = True

        def _unsubscribe() -> None:
            nonlocal active
            if active:
                active = False
                self.unsubscribe(topic, handler)

        return _unsubscribe

    def unsubscribe(self, topic: str, handler: Callable[[DomainEvent], None]) -> bool:
        """Remove one registration of ``handler`` from ``topic``; idempotent."""

        handlers = self._subscribers.get(topic)
        if not handlers or handler not in handlers:
            return False
        handlers.remove(handler)
        if not handlers:
            del self._subscribers[topic]
        if handler not in self._subscribers.get(topic, []):
            self._names.pop((topic, id(handler)), None)
        return True

    def subscriptions(self) -> Dict[str, List[str]]:
        """Diagnostic view: topic -> handler labels (name or qualname)."""

        return {
            topic: [
                self._names.get((topic, id(h))) or getattr(h, "__qualname__", repr(h))
                for h in handlers
            ]
            for topic, handlers in self._subscribers.items()
        }

    def _deliver(self, handler: Callable[[DomainEvent], None], event: DomainEvent) -> Optional[str]:
        try:
            handler(event)
        except Exception as exc:
            self._stats["handler_failures"] = self._stats.get("handler_failures", 0) + 1
            return type(exc).__name__
        return None

    def publish(self, event: DomainEvent) -> DomainEvent:
        """Retain the event and report subscriber failures on the returned copy."""

        if event.delivery_failures:
            event = replace(event, delivery_failures=())
        if not event.correlation_id:
            fallback = _resolve_correlation_fallback()
            if fallback:
                event = DomainEvent(
                    topic=event.topic,
                    payload=dict(event.payload),
                    correlation_id=fallback,
                    timestamp=event.timestamp,
                    event_id=event.event_id,
                    causation_id=event.causation_id,
                )
        self._replay.append(event)
        # Freeze all matching handlers before any subscriber can change the routing.
        targets = [handler for topic, handlers in self._subscribers.items()
                   if self._matches(topic, event.topic) for handler in handlers]
        failures = tuple(reason for handler in targets if (reason := self._deliver(handler, event)))
        self._stats["published"] += 1
        return replace(event, delivery_failures=failures) if failures else event

    def emit(
        self,
        topic: str,
        payload: Dict[str, Any],
        *,
        correlation_id: str = "",
    ) -> DomainEvent:
        """Create an event and preserve or infer its correlation context."""

        return self.publish(self.new_event(topic, payload, correlation_id=correlation_id))

    @classmethod
    def new_event(cls, topic: str, payload: Dict[str, Any], *, correlation_id: str = "") -> DomainEvent:
        """Resolve a root once, so the journal and all child events share its trace."""
        resolved = correlation_id
        if not resolved:
            for key in cls._CORRELATION_KEYS:
                candidate = payload.get(key)
                if isinstance(candidate, str) and candidate.strip():
                    resolved = candidate
                    break
        resolved = resolved or _resolve_correlation_fallback()
        return DomainEvent(topic=topic, payload=payload, correlation_id=resolved or uuid.uuid4().hex,
                           generated_correlation=not resolved)

    def replay(self, topic: str = "*") -> List[DomainEvent]:
        """Return retained events matching ``topic`` in publication order."""

        return [event for event in self._replay if self._matches(topic, event.topic)]

    def trace(self, correlation_id: str) -> List[DomainEvent]:
        """Return retained events belonging to one correlation context."""

        return [event for event in self._replay if event.correlation_id == correlation_id]

    def stats(self) -> Dict[str, int]:
        return dict(self._stats)

    @staticmethod
    def _matches(pattern: str, topic: str) -> bool:
        """Simple wildcard matching: 'kernel.*' matches 'kernel.genesis'."""

        if pattern == "*":
            return True
        if pattern.endswith(".*"):
            return topic.startswith(pattern[:-1])
        return pattern == topic


class EntropyPool:
    """Seeded randomness source for reproducible runs."""

    def __init__(self, seed: Optional[int] = None):
        self._rng = random.Random(seed)
        self._seed = seed

    def random(self) -> float:
        return self._rng.random()

    def choice(self, seq):
        return self._rng.choice(seq)

    def shuffle(self, seq):
        self._rng.shuffle(seq)

    def random_bytes(self, length: int) -> bytes:
        """Seeded simulation bytes; never use this pool for cryptographic keys."""
        if isinstance(length, bool) or not isinstance(length, int) or not 0 <= length <= 1_048_576:
            raise ValueError("length must be an integer between 0 and 1048576")
        return self._rng.randbytes(length)

    def stats(self) -> Dict[str, Any]:
        return {"seed": self._seed, "calls": 0}


class VectorClock:
    """Lamport-style vector clock for distributed event ordering."""

    def __init__(self):
        self._time: Dict[str, int] = {}

    def tick(self, node: str) -> None:
        self._time[node] = self._time.get(node, 0) + 1

    def merge(self, other: "VectorClock") -> None:
        for node, t in other._time.items():
            self._time[node] = max(self._time.get(node, 0), t)

    def snapshot(self) -> Dict[str, int]:
        return dict(self._time)


@dataclass
class Invariant:
    """A runtime constraint to be checked by the lattice."""

    name: str
    subject: str
    snapshot: Callable[[], Any]
    predicate: Callable[[Any], bool]
    severity: str = "ERROR"


class InvariantLattice:
    """Registry and evaluator for runtime invariants."""

    def __init__(self, bus: Optional[EventBus] = None):
        self._invariants: List[Invariant] = []
        self._bus = bus

    def register(self, invariant: Invariant) -> None:
        self._invariants.append(invariant)
        if self._bus:
            self._bus.emit("lattice.invariant.registered", {"name": invariant.name})

    def evaluate(self) -> List[str]:
        """Evaluate all invariants, return list of violations."""

        violations = []
        for inv in self._invariants:
            try:
                state = inv.snapshot()
                if not inv.predicate(state):
                    violations.append(inv.name)
                    if self._bus:
                        self._bus.emit(
                            "lattice.invariant.violated",
                            {
                                "name": inv.name,
                                "subject": inv.subject,
                                "severity": inv.severity,
                            },
                        )
            except Exception as e:
                violations.append(f"{inv.name}: {e}")
        return violations


class CapabilityRegistry:
    """Keep legacy metadata and explicit versioned discoveries in distinct namespaces."""

    def __init__(self, bus: Optional[EventBus] = None):
        self._capabilities: Dict[str, Dict[str, Any]] = {}
        self._versioned: Dict[Tuple[str, str], Any] = {}
        self._bus = bus

    def register(
        self, name: str, metadata: Optional[Dict[str, Any] | str] = None,
        version: Optional[str] = None, *, kind: Optional[str] = None,
    ) -> None:
        """Register metadata by name, or a versioned capability by (kind, name)."""
        from skeleton.kernel.errors import DuplicateCapabilityError, RegistryError
        from skeleton.kernel.registry import Capability, CapabilityVersion

        if isinstance(metadata, str):
            if kind is not None:
                raise RegistryError("capability kind supplied twice")
            kind, metadata = metadata, None
        if kind is None and version is None:
            self._capabilities[name] = metadata or {}
            return
        if metadata is not None or version is None or kind is None:
            raise RegistryError("versioned registration requires a kind and version without metadata")
        key = Capability.key(kind, name)
        capability = Capability(name, kind, CapabilityVersion.parse(version))
        if self._versioned.setdefault(key, capability) is not capability:
            raise DuplicateCapabilityError("capability is already registered", context={"name": name, "kind": kind})
        if self._bus is not None:
            self._bus.emit("registry.capability.registered", capability.to_dict())

    def has(self, kind: str, name: str) -> bool:
        from skeleton.kernel.registry import Capability

        return Capability.key(kind, name) in self._versioned

    def get(self, kind: str, name: str):
        from skeleton.kernel.errors import CapabilityNotFoundError
        from skeleton.kernel.registry import Capability

        capability = self._versioned.get(Capability.key(kind, name))
        if capability is None:
            raise CapabilityNotFoundError("unknown capability", context={"name": name, "kind": kind})
        return capability

    def list(self) -> List[Any]:
        from skeleton.kernel.registry import Capability

        return [Capability(name) for name in self._capabilities] + list(self._versioned.values())


class UserId:
    """Identity primitive."""

    @staticmethod
    def new() -> str:
        return str(uuid.uuid4())


class BlueprintId:
    """Identity primitive for blueprints."""

    @staticmethod
    def new() -> str:
        return f"bp-{uuid.uuid4().hex[:12]}"
