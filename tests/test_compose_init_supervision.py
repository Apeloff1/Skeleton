"""Guard application process supervision without changing database custody."""
from pathlib import Path

import pytest
import yaml

COMPOSE = Path(__file__).resolve().parents[1] / "docker-compose.yml"


@pytest.fixture
def services():
    return yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"]


@pytest.mark.parametrize("name", ["skeleton", "backend", "frontend"])
def test_application_has_runtime_init(services, name):
    assert services[name]["init"] is True


@pytest.mark.parametrize("name", ["skeleton", "backend"])
def test_init_preserves_application_security(services, name):
    service = services[name]
    assert service["read_only"] is True
    assert "ALL" in service["cap_drop"]
    assert "no-new-privileges:true" in service["security_opt"]


@pytest.mark.parametrize("name", ["skeleton", "backend"])
def test_application_stop_allows_request_and_worker_drain(services, name):
    # Docker's 10s default would kill the backend before its 20s admission
    # drain hands SIGTERM to Uvicorn. Workers must also finish writing state.
    assert services[name]["stop_grace_period"] == "120s"


def test_database_entrypoints_and_diagnostics_remain_independent(services):
    assert "init" not in services["mongo"]
    assert "init" not in services["chroma"]
    assert "depends_on" not in services["frontend"]
    assert "chroma_data:/chroma/chroma" in services["chroma"]["volumes"]
