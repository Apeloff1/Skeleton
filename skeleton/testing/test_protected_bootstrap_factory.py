"""Fail-closed deployer factory for trusted protected composition."""

from __future__ import annotations

import pytest


def test_compose_trusted_protected_fails_closed_without_qualified_authorities():
    from skeleton.api.protected_bootstrap import (
        ProtectedBootstrapUnavailable,
        compose_trusted_protected,
    )

    with pytest.raises(ProtectedBootstrapUnavailable, match="reviewer custody"):
        compose_trusted_protected(object())


def test_create_app_factory_forwards_bootstrap_hook(monkeypatch):
    from skeleton.api import protected_bootstrap as module

    observed = []

    monkeypatch.setattr(
        "skeleton.api.server.create_app",
        lambda *, trusted_protected_bootstrap: (
            observed.append(trusted_protected_bootstrap) or object()
        ),
    )
    app = module.create_app()
    assert app is not None
    assert observed == [module.compose_trusted_protected]


def test_protected_bootstrap_is_not_an_upward_app_to_api_import():
    """Composition factory must live under skeleton.api (boundary-legal)."""
    import skeleton.api.protected_bootstrap as module

    assert module.__name__ == "skeleton.api.protected_bootstrap"
