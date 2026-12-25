"""Kernel capability declarations and compatibility with name-only metadata."""
import subprocess
import sys

import pytest

from skeleton import __version__
from skeleton.kernel.errors import CapabilityNotFoundError, DuplicateCapabilityError, RegistryError
from skeleton.kernel.events import EventBus
from skeleton.kernel.registry import CapabilityKind, CapabilityRegistry, bootstrap_registry


def test_metadata_does_not_grant_a_versioned_capability_or_escape_in_events():
    bus = EventBus()
    reg = CapabilityRegistry(bus)
    reg.register("npc", metadata={"kind": "pipeline", "private": "sample"})
    assert not reg.has(CapabilityKind.PIPELINE, "npc")
    with pytest.raises(CapabilityNotFoundError):
        reg.get(CapabilityKind.PIPELINE, "npc")
    assert not bus.replay()
    reg.register("npc", kind=CapabilityKind.TOOL, version="16.2.0-rc.1+build.004")
    reg.register("npc", CapabilityKind.PIPELINE, "16.2.0")
    reg.register("npc", {"kind": "write"})
    with pytest.raises(DuplicateCapabilityError):
        reg.register("npc", CapabilityKind.PIPELINE, "17.0.0")
    assert str(reg.get(CapabilityKind.PIPELINE, "npc").version) == "16.2.0"
    assert str(reg.get(CapabilityKind.TOOL, "npc").version) == "16.2.0-rc.1+build.004"
    assert [entry.to_dict() for entry in reg.list()] == [
        {"name": "npc"},
        {"name": "npc", "kind": "tool", "version": "16.2.0-rc.1+build.004"},
        {"name": "npc", "kind": "pipeline", "version": "16.2.0"},
    ]
    assert [event.payload for event in bus.replay()] == [entry.to_dict() for entry in reg.list()[1:]]


@pytest.mark.parametrize("version", [
    "1.2", "01.2.3", "1.0.3-beta..rc", "1.0.3-02", "1.0.3+bad..build", "1.2.3\n", "1" * 10000, True, None,
])
def test_bad_versions_leave_no_registration_or_event(version):
    bus = EventBus()
    reg = CapabilityRegistry(bus)
    with pytest.raises(RegistryError):
        reg.register("test", CapabilityKind.TOOL, version)
    assert reg.list() == [] and bus.replay() == []


def test_bootstrap_rejects_incomplete_manifest_before_any_event(monkeypatch):
    from skeleton.manifest import MODULES

    monkeypatch.delitem(MODULES, "skeleton.forge.universal")
    bus = EventBus()
    with pytest.raises(RegistryError):
        bootstrap_registry(bus)
    assert bus.replay() == []


def test_bootstrap_is_lightweight_and_points_to_real_builder_exports():
    subprocess.run([sys.executable, "-B", "-c", """
import sys
from skeleton.kernel.registry import bootstrap_registry
from skeleton.kernel.events import EventBus
bootstrap_registry(EventBus())
assert "skeleton.forge" not in sys.modules and "skeleton.pipelines" not in sys.modules
"""], check=True, timeout=30)
    from skeleton.kernel.registry import _BUILDERS
    from skeleton.forge.universal import Blueprint
    from skeleton.pipelines.generation import AnimationPipeline, GameLogicPipeline, NPCPipeline

    owners = {
        "npc": NPCPipeline,
        "game_logic": GameLogicPipeline,
        "animation": AnimationPipeline,
        "universal": Blueprint,
    }
    bus = EventBus()
    reg = bootstrap_registry(bus)
    assert {entry.name for entry in reg.list()} == set(owners)
    for kind, name, module, export in _BUILDERS:
        assert getattr(sys.modules[module], export) is owners[name]
        assert str(reg.get(kind, name).version) == __version__
        if kind == CapabilityKind.PIPELINE:
            assert callable(owners[name]().run)
        else:
            assert owners[name]("bp-1", "Sample").validate() == []
    assert [event.payload for event in bus.replay("registry.capability.registered")] == [
        entry.to_dict() for entry in reg.list()
    ]
