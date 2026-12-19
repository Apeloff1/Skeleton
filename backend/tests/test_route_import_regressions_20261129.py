"""Regression tests for undefined-name breakages found on main (2026-11-29).

* ``routes.skeleton_gameforge`` lost its ``ConfigDict``/``Depends``/core
  imports in the #5872 rebase, so the whole ``/api/skeleton`` GameForge
  surface was silently skipped at boot.
* The AI economy/testing/world fallbacks referenced request classes and
  generator methods that do not exist, so every LLM-unavailable call 500'd.
* ``reliability_snapshot()`` read an undefined ``_drain_started``.
* ``gameforge.api.control`` evaluated ``Depends`` without importing it.
"""
from __future__ import annotations

import importlib
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


def test_skeleton_gameforge_router_imports_and_mounts() -> None:
    module = importlib.import_module("routes.skeleton_gameforge")
    paths = {route.path for route in module.router.routes}
    assert any(path.startswith("/api/skeleton") for path in paths)
    assert "/api/skeleton/run" in paths
    assert "/api/skeleton/conductor/preview" in paths


def test_reliability_snapshot_reports_drain_state() -> None:
    reliability = importlib.import_module("core.reliability")
    snapshot = reliability.reliability_snapshot()
    assert snapshot["drain"] == {"started": False}


class _UnavailableLLM:
    async def _fail(self, **_: Any) -> dict[str, Any]:
        return {"success": False, "error": "LLM unavailable"}

    generate_economy_design = _fail
    generate_test_cases = _fail
    generate_world_region = _fail


@pytest.mark.parametrize(
    ("module_name", "url", "body", "key"),
    [
        ("routes.economy_pipeline", "/api/economy/ai/economy/design",
         {"game_type": "RPG"}, "economy_design"),
        ("routes.testing_qa_pipeline", "/api/testing-qa/ai/test-cases/generate",
         {"feature": "inventory", "test_type": "performance"}, "test_cases"),
        ("routes.world_management_pipeline", "/api/world-management/ai/region/generate",
         {"biome": "Forest", "size": "large"}, "world_region"),
    ],
)
def test_ai_fallbacks_return_deterministic_templates(
    monkeypatch: pytest.MonkeyPatch, module_name: str, url: str,
    body: dict[str, Any], key: str,
) -> None:
    module = importlib.import_module(module_name)
    monkeypatch.setattr(module, "get_game_llm_service", lambda: _UnavailableLLM())
    app = FastAPI()
    app.include_router(module.router)
    response = TestClient(app).post(url, json=body)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["success"] is True
    assert payload["ai_generated"] is False
    assert payload["fallback_reason"] == "LLM unavailable"
    assert payload[key]


def test_world_fallback_includes_environment_for_known_biome(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = importlib.import_module("routes.world_management_pipeline")
    monkeypatch.setattr(module, "get_game_llm_service", lambda: _UnavailableLLM())
    app = FastAPI()
    app.include_router(module.router)
    region = TestClient(app).post(
        "/api/world-management/ai/region/generate", json={"biome": "Forest", "size": "large"}
    ).json()["world_region"]
    assert region["world"]["dimensions"]["size_km"] == 50.0
    assert "environment" in region


def test_testing_fallback_honours_known_test_type(monkeypatch: pytest.MonkeyPatch) -> None:
    module = importlib.import_module("routes.testing_qa_pipeline")
    monkeypatch.setattr(module, "get_game_llm_service", lambda: _UnavailableLLM())
    app = FastAPI()
    app.include_router(module.router)
    suite = TestClient(app).post(
        "/api/testing-qa/ai/test-cases/generate",
        json={"feature": "inventory", "test_type": "performance"},
    ).json()["test_cases"]
    assert suite["config"]["test_types"] == ["performance"]


def test_control_plane_module_defines_dependency_names() -> None:
    source = importlib.util.find_spec("gameforge.api.control")
    assert source is not None and source.origin
    text = open(source.origin, encoding="utf-8").read()
    assert "from fastapi import Depends, FastAPI, HTTPException" in text
