"""Inspect compatibility components without opening a stack, cache or session."""
from .gap_filler import GapFiller
from .health_monitor import HealthMonitor
from .ops_index import OPS


def status() -> dict:
    health = HealthMonitor().check()
    return {
        "ops_components": len(OPS),
        "health": health,
        "seams": len(GapFiller().list()),
        "operational": health["healthy"],
    }
