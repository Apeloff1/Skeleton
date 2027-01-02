"""The legacy operational facade may validate requests, never generate text."""
import pytest

from skeleton.local_ai import health_monitor, ops_status
from skeleton.local_ai.gap_filler import GapFiller
from skeleton.local_ai.operational_engine import LocalInferenceNotActivated, get_engine


def test_operational_generate_requires_canonical_activation():
    with pytest.raises(LocalInferenceNotActivated):
        get_engine().generate("test prompt", "valid_cas_string_16+")


def test_cas_rejection():
    with pytest.raises(PermissionError):
        get_engine().generate("x", "short")


def test_gap_filler_wires_seams():
    filler = GapFiller()
    assert all(f"seam_{i:03d}" in filler.list() for i in range(200))
    assert filler.call("seam_000", {"k": 1})["ok"] is True


def test_status_is_read_only_and_unqualified(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    state = ops_status.status()
    assert list(tmp_path.iterdir()) == []
    assert state["operational"] is False
    assert state["seams"] == len(GapFiller().list())
    health = state["health"]
    assert health["engine"] is health["healthy"] is health["inference_ready"] is False
    assert health["readiness_code"] == LocalInferenceNotActivated.code
    assert health["doctor"] == "failed"
    assert health["seams"] == health_monitor.doctor()["loaded_seams"]


def test_structural_reports_cannot_override_missing_inference(monkeypatch):
    monkeypatch.setattr(health_monitor, "doctor", lambda: {
        "doctor": "passed", "loaded_seams": 50, "inference_ready": False,
    })
    monitor = health_monitor.HealthMonitor()
    monkeypatch.setattr(monitor.engine, "status", lambda: {
        "operational": True, "inference_ready": True, "readiness_code": "unverified",
    })
    assert monitor.check()["healthy"] is False
