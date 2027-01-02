"""Read-only compatibility health. A catalog count cannot prove inference."""
from .doctor import doctor
from .operational_engine import get_engine


class HealthMonitor:
    def __init__(self):
        self.engine = get_engine()

    def check(self) -> dict:
        engine = self.engine.status()
        report = doctor()
        operational = engine.get("operational") is True
        ready = engine.get("inference_ready") is True and report.get("inference_ready") is True
        return {
            "engine": operational,
            "doctor": report["doctor"],
            "seams": report["loaded_seams"],
            "inference_ready": ready,
            "readiness_code": engine["readiness_code"],
            "healthy": operational and ready and report["doctor"] == "passed",
        }
