"""Compose gates dependent services on readiness. The image probes liveness."""
import json
from pathlib import Path

import pytest
import yaml


REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("filename", ["docker-compose.yml", "docker-compose.guarded.yml"])
@pytest.mark.parametrize("service, path", [
    ("skeleton", "/api/v1/health/ready"),
    ("backend", "/api/health/ready"),
])
def test_compose_probes_loopback_readiness(filename, service, path):
    services = yaml.safe_load((REPO_ROOT / filename).read_text(encoding="utf-8"))["services"]
    probe = services[service]["healthcheck"]["test"]
    assert probe[:3] == ["CMD", "python", "-c"]
    assert f"urllib.request.urlopen('http://127.0.0.1:8001{path}', timeout=5).read()" in probe[3]
    assert "localhost" not in probe[3]


def test_backend_waits_for_ready_engine_only_in_ordinary_profile():
    ordinary = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    assert ordinary["services"]["backend"]["depends_on"]["skeleton"]["condition"] == "service_healthy"
    # Guarded bootstrap publishes the writer before the engine can activate.
    guarded = yaml.safe_load((REPO_ROOT / "docker-compose.guarded.yml").read_text(encoding="utf-8"))
    assert "skeleton" not in guarded["services"]["backend"]["depends_on"]
    assert "backend" not in guarded["services"]["skeleton"]["depends_on"]


def test_skeleton_standalone_image_and_host_probe_keep_public_liveness():
    dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    manifest = json.loads((REPO_ROOT / "skeleton/app/manifest.json").read_text(encoding="utf-8"))
    service = next(row for row in manifest["services"] if row["name"] == "skeleton")
    assert service["health_path"] == "/api/v1/health/live"
    assert "http://127.0.0.1:8001/api/v1/health/live" in dockerfile
