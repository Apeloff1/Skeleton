"""Check core loop in a local Forge source export."""


class FinalSOTA:
    def confirm(self, evidence: dict | None = None) -> dict:
        """Report one source property. No build or release authority."""
        try:
            design = evidence["design"]
            passed = bool(design["core_loop"].strip())
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            passed = False
        return {"check": "core_loop", "passed": passed is True, "stored_prose": 0}
