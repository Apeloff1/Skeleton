"""Actual Nexus lifecycle with read-only source and the declared writable data root."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
import yaml

from core import curiosity_service as curiosity
from routes import nexus

ROOT = Path(__file__).resolve().parents[2]


def _backend():
    return yaml.safe_load((ROOT / "docker-compose.guarded.yml").read_text(encoding="utf-8"))["services"]["backend"]


def test_guarded_backend_paths_reuse_existing_data_volume_without_relaxing_source():
    backend = _backend()
    environment = backend["environment"]
    assert {name: environment[name] for name in (
        "CURIOSITY_DATA_ROOT", "SKL_DRAGON_PRACTICE_DB_PATH", "SKL_DRAGON_KNOWLEDGE_DB_PATH"
    )} == {
        "CURIOSITY_DATA_ROOT": "/app/data/curiosity",
        "SKL_DRAGON_PRACTICE_DB_PATH": "/app/data/dragon_practice.sqlite",
        "SKL_DRAGON_KNOWLEDGE_DB_PATH": "/app/data/dragon_knowledge.sqlite",
    }
    assert backend["read_only"] is True
    assert "backend_data:/app/data" in backend["volumes"]
    assert backend["cap_drop"] == ["ALL"]
    assert backend.get("privileged", False) is False
    assert "SKL_DRAGON_RUNTIME_BOOTSTRAP" not in environment
    assert all("/.runtime" not in mount for mount in backend["volumes"])


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="requires enforced unprivileged POSIX directory modes")
def test_nexus_real_startup_writes_to_data_and_survives_restart_with_source_read_only(tmp_path, monkeypatch):
    source = tmp_path / "source"
    (source / "core").mkdir(parents=True)
    data = tmp_path / "data"
    data.mkdir(mode=0o700)
    # Model the actual flat image layout used to resolve the legacy default.
    # All service, ledger, thread and FastAPI lifecycle code remains real.
    monkeypatch.setattr(curiosity, "__file__", str(source / "core" / "curiosity_service.py"))
    monkeypatch.delenv("CURIOSITY_DATA_ROOT", raising=False)
    monkeypatch.setenv("CURIOSITY_IDLE_ENABLED", "true")
    monkeypatch.setenv("TRUTH_WATCH_ENABLED", "true")
    monkeypatch.setenv("CURIOSITY_IDLE_SECONDS", "3600")
    monkeypatch.setenv("CURIOSITY_POLL_SECONDS", "3600")
    monkeypatch.setenv("TRUTH_WATCH_POLL_SECONDS", "3600")
    curiosity.reset_curiosity_service_for_tests()
    source.chmod(0o555)
    try:
        # The actual first-boot defect is reproducible without an environment
        # binding: mkdir attempts to write into the immutable source tree.
        with pytest.raises(PermissionError):
            asyncio.run(nexus._start_curiosity())
        configured = _backend()["environment"]["CURIOSITY_DATA_ROOT"]
        selected = data / Path(configured).relative_to("/app/data")
        monkeypatch.setenv("CURIOSITY_DATA_ROOT", str(selected))
        app = FastAPI()
        app.include_router(nexus.router)
        with TestClient(app) as client:
            service = curiosity.curiosity_service()
            assert service.root == selected
            assert service.runtime.snapshot()["running"] is True
            observed = client.post("/api/nexus/curiosity/observe", json={
                "prompt": "How do event loops coordinate asynchronous tasks?", "signal_key": "readonly-startup-proof"
            })
            assert observed.status_code == 200
            assert observed.json()["signal_id"]
            assert client.get("/api/nexus/curiosity/frontier").json()["count"] > 0
            assert (selected / "frontier.json").is_file()
            assert (selected / "prompt-signals.jsonl").is_file()
            assert not (source / ".runtime").exists()
        assert service.runtime.snapshot()["running"] is False
        assert service._watch_thread is None
        before = (selected / "frontier.json").read_bytes()
        curiosity.reset_curiosity_service_for_tests()
        with TestClient(app) as client:
            assert client.get("/api/nexus/curiosity/frontier").json()["count"] > 0
            assert (selected / "frontier.json").read_bytes() == before
        assert not (source / ".runtime").exists()
    finally:
        curiosity.reset_curiosity_service_for_tests()
        source.chmod(0o755)
