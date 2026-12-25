"""Health response contracts shared by the installer, daily operator and probes."""
from __future__ import annotations

_PROFILE = "full-guarded-local"
_REQUIRED = ("mongo", "vault_galaxy", "vault_builds", "critical_routes", "guarded_local")


def _identity(value: object, component: str, prefix: str) -> bool:
    return (isinstance(value, dict) and value.get("name") == "Skeleton"
            and value.get("component") == component and value.get("ingress_prefix") == prefix)


def _engine_observation(value: object, flag: str) -> bool:
    # ServerState uses alive/ready flags. HealthRegistry emits status and a
    # list of probes, which may be empty. Require agreement when both occur.
    if not isinstance(value, dict):
        return False
    probes = value.get("probes", [])
    return (value.get(flag, value.get("status") == "up") is True
            and value.get("status", "up") == "up" and isinstance(probes, list)
            and all(isinstance(p, dict) and p.get("ok") is True for p in probes))


def engine_live(value: object) -> bool:
    return (isinstance(value, dict) and _engine_observation(value, "alive")
            and _identity(value.get("application"), "engine", "/api/v1"))


def engine_ready(value: object) -> bool:
    return _engine_observation(value, "ready")


def source_ready(value: object) -> bool:
    # The source writer must be live before the engine can start retrieval.
    # A held retrieval may still have a live writer, so check both states.
    return (isinstance(value, dict) and value.get("configured") is True
            and value.get("profile") == _PROFILE and value.get("source_ready") is True
            and ((value.get("phase") == "source-ready" and value.get("ready") is False)
                 or (value.get("phase") == "ready" and value.get("ready") is True)))


def backend_ready(value: object) -> bool:
    if (not isinstance(value, dict) or value.get("status") != "ready"
            or value.get("ready", True) is not True
            or not _identity(value.get("canonical_application"), "backend", "/api")):
        return False
    # Match the mandatory dependency set in backend.server.health_ready.
    # Optional AI availability is exercised separately by authenticated chat.
    checks = value.get("checks")
    if not isinstance(checks, dict) or not all(
        isinstance(checks.get(key), dict) and checks[key].get("ok") is True for key in _REQUIRED
    ):
        return False
    guarded = checks["guarded_local"]
    return guarded.get("profile") == _PROFILE and guarded.get("phase") == "ready"
