"""Public registry types and optional discovery of the installed game builders."""
from __future__ import annotations

from dataclasses import dataclass
import re

from skeleton.kernel.errors import RegistryError
from skeleton.kernel.primitives import CapabilityRegistry, EventBus

__all__ = ["Capability", "CapabilityKind", "CapabilityRegistry", "CapabilityVersion", "bootstrap_registry"]


class CapabilityKind:
    READ = "read"
    WRITE = "write"
    EXECUTE = "execute"
    PIPELINE = "pipeline"
    FORGE_BLUEPRINT = "forge_blueprint"
    TOOL = "tool"


_KINDS = frozenset((
    CapabilityKind.READ, CapabilityKind.WRITE, CapabilityKind.EXECUTE,
    CapabilityKind.PIPELINE, CapabilityKind.FORGE_BLUEPRINT, CapabilityKind.TOOL,
))
_VERSION = re.compile(
    r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
)


@dataclass(frozen=True)
class CapabilityVersion:
    major: int
    minor: int
    patch: int
    prerelease: str = ""
    build: str = ""

    @classmethod
    def parse(cls, value: str) -> CapabilityVersion:
        match = _VERSION.fullmatch(value) if isinstance(value, str) and len(value) <= 128 else None
        if not match:
            raise RegistryError("expected a semantic version")
        major, minor, patch, pre, build = match.groups("")
        if any(part.isdigit() and len(part) > 1 and part.startswith("0") for part in pre.split(".")):
            raise RegistryError("invalid numeric prerelease identifier")
        return cls(int(major), int(minor), int(patch), pre, build)

    def __str__(self) -> str:
        suffix = ("-" + self.prerelease if self.prerelease else "") + ("+" + self.build if self.build else "")
        return f"{self.major}.{self.minor}.{self.patch}{suffix}"


@dataclass(frozen=True)
class Capability:
    """A local capability descriptor. Discovery never grants execution rights."""

    name: str
    kind: str | None = None
    version: CapabilityVersion | None = None

    @staticmethod
    def key(kind: str, name: str) -> tuple[str, str]:
        if not isinstance(kind, str) or kind not in _KINDS:
            raise RegistryError("unknown capability kind")
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", name):
            raise RegistryError("invalid capability name")
        return kind, name

    def to_dict(self) -> dict[str, str]:
        if self.kind is None:
            return {"name": self.name}
        return {"name": self.name, "kind": self.kind, "version": str(self.version)}


# Only these public manifest exports are discoverable here. Keep Forge and its
# runtime dependencies out of the kernel import graph.
_BUILDERS = (
    (CapabilityKind.PIPELINE, "npc", "skeleton.pipelines.generation", "NPCPipeline"),
    (CapabilityKind.PIPELINE, "game_logic", "skeleton.pipelines.generation", "GameLogicPipeline"),
    (CapabilityKind.PIPELINE, "animation", "skeleton.pipelines.generation", "AnimationPipeline"),
    (CapabilityKind.FORGE_BLUEPRINT, "universal", "skeleton.forge.universal", "Blueprint"),
)


def bootstrap_registry(bus: EventBus | None = None) -> CapabilityRegistry:
    """Return an empty registry, or announce manifest declarations on a live bus.

    These descriptors identify published interfaces, never live readiness.
    Check the entire set before announcing any of its members.
    """
    registry = CapabilityRegistry(bus)
    if bus is None:
        return registry

    from skeleton import __version__
    from skeleton.manifest import get_module_info

    for _, _, module, export in _BUILDERS:
        exports = get_module_info(module).get("exports")
        if not isinstance(exports, list) or export not in exports:
            raise RegistryError("missing game builder manifest export", context={"module": module, "export": export})
    for kind, name, _, _ in _BUILDERS:
        registry.register(name, kind, __version__)
    return registry
