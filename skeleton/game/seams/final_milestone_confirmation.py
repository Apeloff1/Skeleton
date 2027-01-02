"""Check goal in a local Forge source export."""


class MilestoneConfirm:
    def confirm(self, evidence: dict | None = None) -> dict:
        """Report one source property. No build or release authority."""
        try:
            runtime = evidence["runtime"]
            passed = bool(runtime["guide"]["goal"].strip())
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            passed = False
        return {"check": "goal", "passed": passed is True, "stored_prose": 0}
