"""Check progress record in a local Forge source export."""


class HistoryConfirm:
    def confirm(self, evidence: dict | None = None) -> dict:
        """Report one source property. No build or release authority."""
        try:
            runtime = evidence["runtime"]
            passed = {"design_sha256", "runs", "wins", "losses", "best_score", "best_time_ms"} <= set(runtime["save"]["fields"])
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            passed = False
        return {"check": "progress_record", "passed": passed is True, "stored_prose": 0}
