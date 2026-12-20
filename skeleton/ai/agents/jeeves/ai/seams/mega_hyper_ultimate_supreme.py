"""Check player tip in a local Forge source export."""


class MegaHyperUltimateSupreme:
    def confirm(self, evidence: dict | None = None) -> dict:
        """Report one source property. No build or release authority."""
        try:
            runtime = evidence["runtime"]
            passed = bool(runtime["guide"]["tip"].strip())
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            passed = False
        return {"check": "player_tip", "passed": passed is True, "stored_prose": 0}
