"""Check courier in a local Forge source export."""


class UltraMegaHyperUltimateSupreme:
    def confirm(self, evidence: dict | None = None) -> dict:
        """Report one source property. No build or release authority."""
        try:
            content = evidence["content"]
            passed = content["expedition"]["courier"]["cost"] > 0 and content["expedition"]["courier"]["win_bonus"] > 0
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            passed = False
        return {"check": "courier", "passed": passed is True, "stored_prose": 0}
