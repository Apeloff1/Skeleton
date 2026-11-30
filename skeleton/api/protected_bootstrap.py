"""Deployer-owned factory for trusted protected local composition.

Default Compose and the engine Dockerfile keep ``create_app`` without a
bootstrap callable so local AI fails closed. Operators who have provisioned
independent reviewer custody, native tokenizer/GGUF attestation, and
epoch-fenced Mongo conversation+memory owners point uvicorn at this module:

    uvicorn skeleton.api.protected_bootstrap:create_app --factory ...

This module lives under ``skeleton.api`` so composition can wire the engine
factory without an upward domain→api import. It never reads bootstrap
authorities from HTTP, environment variables, or persisted conversation
content. Missing authorities raise at import/startup rather than installing a
partial guard.
"""

from __future__ import annotations

from typing import Any


class ProtectedBootstrapUnavailable(RuntimeError):
    """Trusted protected composition cannot be installed from this deployment."""


def compose_trusted_protected(state: Any) -> None:
    """Install native guard + shared epoch-fenced Mongo owners on ``state``.

    Intentionally fails closed until a qualified deployer supplies the real
    composition dependencies. Wire reviewer, tokenizer/GGUF, and fenced Mongo
    owners here only after they are declared and attested — do not stub them.
    """
    raise ProtectedBootstrapUnavailable(
        "trusted protected bootstrap requires independently administered "
        "reviewer custody, native tokenizer attestation bound to the activated "
        "backend, and epoch-fenced Mongo conversation+memory owners sharing one "
        "majority-durable source epoch; default first-install keeps AI fail-closed"
    )


def create_app():
    """Zero-arg uvicorn factory that always supplies the trusted bootstrap hook.

    Startup aborts via ``compose_trusted_protected`` until the deployer completes
    the sealed-context authorities. Prefer ``skeleton.api.server:create_app`` for
    ordinary first-install / consumer stress where bootstrap must stay absent.
    """
    from .server import create_app as _create_app

    return _create_app(trusted_protected_bootstrap=compose_trusted_protected)


__all__ = [
    "ProtectedBootstrapUnavailable",
    "compose_trusted_protected",
    "create_app",
]
