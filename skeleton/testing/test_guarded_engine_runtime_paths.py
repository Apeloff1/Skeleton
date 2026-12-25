"""Real engine API startup and governed artifact retention on read-only source."""
from __future__ import annotations

import os
from pathlib import Path

from fastapi.testclient import TestClient
import pytest
import yaml

from skeleton.api import server
from skeleton.config.settings import get_settings

ROOT = Path(__file__).resolve().parents[2]


def _engine_service():
    return yaml.safe_load((ROOT / "docker-compose.guarded.yml").read_text(encoding="utf-8"))["services"]["skeleton"]


def test_guarded_engine_governance_uses_existing_durable_volume():
    engine = _engine_service()
    assert engine["environment"]["SKL_GOVERNANCE_LIFECYCLE_PATH"] == "/app/data/governance_lifecycle.sqlite"
    assert engine["read_only"] is True
    assert "engine_data:/app/data" in engine["volumes"]
    assert engine["cap_drop"] == ["ALL"]
    assert engine.get("privileged", False) is False


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="requires enforced unprivileged POSIX directory modes")
def test_real_engine_startup_and_restart_retain_governed_artifacts_with_read_only_cwd(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    data = source / "data"
    data.mkdir(mode=0o700)
    source.chmod(0o555)
    monkeypatch.chdir(source)
    configured = _engine_service()["environment"]["SKL_GOVERNANCE_LIFECYCLE_PATH"]
    lifecycle = data / Path(configured).relative_to("/app/data")
    # These are the same existing per-role paths applied before engine import
    # by guarded_stack. No model/source stand-in is activated or called.
    for key, filename in {
        "SKL_GOVERNANCE_LIFECYCLE_PATH": lifecycle.name,
        "SKL_ENGINE_EXECUTION_STATE_PATH": "executions.sqlite",
        "SKL_ENGINE_SUBMISSION_STATE_PATH": "submissions.sqlite",
        "SKL_ENGINE_TOOL_RECEIPT_PATH": "tools.sqlite",
        "SKL_ENGINE_QUOTA_STATE_PATH": "quota.sqlite",
        "SKL_ENGINE_PRESSURE_STATE_PATH": "pressure.sqlite",
        "SKL_OPERATION_STATE_PATH": "operations.sqlite",
        "SKL_OPERATION_STREAM_PATH": "streams.sqlite",
    }.items():
        monkeypatch.setenv(key, str(data / filename))
    for name in (
        "SKL_GOVERNANCE_ARTIFACT_ROOT", "SKL_GOVERNANCE_AUDIT_PATH", "SKL_MONGO_URI",
        "SKL_ENGINE_CANONICAL_MONGO_URI", "AI_LOCAL_MODEL_PATH", "AI_LOCAL_DEPLOYMENT_PATH",
        "AI_LOCAL_MODEL_CATALOG_PATH", "SKELETON_OWN",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("JEEVES_LOCAL_ONLY", "1")
    monkeypatch.setenv("JEEVES_PRIMARY_MODEL_ID", "jeeves")
    monkeypatch.setenv("AI_PROVIDER", "local")
    monkeypatch.setenv("AI_LOCAL_GUARD_REQUIRED", "1")
    monkeypatch.setenv("SKL_ENGINE_SERVICE_TOKEN", "fixture-only-engine-token-" + "f" * 40)
    from skeleton.app_services import job_api, runtime as app_runtime
    # Keep the process-global legacy application service owned by this test;
    # it may be opened by actual API route registration on the first import.
    monkeypatch.setattr(app_runtime, "_services", None)
    monkeypatch.setattr(job_api, "_service", None)
    get_settings.cache_clear()
    record_id = None
    payload = b"governed artifact restart retention proof"
    try:
        # Both runs execute the actual create_app startup, Genesis, governance,
        # artifact/retrieval owners, durable execution/recovery and shutdown.
        # Local inference remains unavailable; health liveness is not AI proof.
        for generation in range(2):
            state = server.ServerState()
            monkeypatch.setattr(server, "_state", state)
            with TestClient(server.create_app()) as client:
                assert client.get("/api/v1/health/live").status_code == 200
                store = state.canonical_artifact_store
                assert store is not None and store.root == data / "governed_artifacts"
                assert state.engine_execution_service is not None
                if generation == 0:
                    record = store.write_bytes(tenant_id="fixture-tenant", artifact_id="proof.bin", payload=payload)
                    record_id = record.record_id
                else:
                    assert store.read_bytes("fixture-tenant", "proof.bin") == payload
                assert state.governance_lifecycle.get(record_id)["state"] == "active"
                assert lifecycle.is_file()
                assert Path(str(lifecycle) + ".audit.jsonl").is_file()
                assert list(source.iterdir()) == [data]
            assert state.engine_execution_service is None
        assert list(source.iterdir()) == [data]
        assert {"executions.sqlite", "submissions.sqlite", "tools.sqlite", "quota.sqlite", "pressure.sqlite"}.issubset({p.name for p in data.iterdir()})
    finally:
        if app_runtime._services is not None:
            app_runtime._services.close()
        get_settings.cache_clear()
        source.chmod(0o755)
