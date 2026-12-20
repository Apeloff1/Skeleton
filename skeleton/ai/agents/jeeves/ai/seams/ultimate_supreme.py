"""Check convoy in a local Forge source export."""


class UltimateSupreme:
    def confirm(self, evidence: dict | None = None) -> dict:
        """Report one source property. No build or release authority."""
        try:
            content = evidence["content"]
            passed = content["expedition"]["convoy"]["healing"] > 0 and "safehouse" in content["expedition"]["convoy"]["via"]
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            passed = False
        return {"check": "convoy", "passed": passed is True, "stored_prose": 0}
