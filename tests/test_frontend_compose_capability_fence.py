"""Static Compose regression checks; live OCI qualification is separate."""
from pathlib import Path

import yaml


def test_frontend_capability_fence():
    compose = yaml.safe_load(
        (Path(__file__).resolve().parents[1] / "docker-compose.yml").read_text(
            encoding="utf-8"
        )
    )
    frontend = compose["services"]["frontend"]
    assert frontend["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in frontend["security_opt"]
    assert not frontend.get("cap_add")
    assert not frontend.get("privileged", False)
    assert not frontend.get("depends_on")
    assert all(port.startswith("127.0.0.1:") for port in frontend["ports"])
