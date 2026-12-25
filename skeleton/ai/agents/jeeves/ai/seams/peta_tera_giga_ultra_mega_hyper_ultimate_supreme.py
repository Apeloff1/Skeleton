"""Check controls in a local Forge source export."""


class PetaTeraGigaUltraMegaHyperUltimateSupreme:
    def confirm(self, evidence: dict | None = None) -> dict:
        """Report one source property. No build or release authority."""
        try:
            runtime = evidence["runtime"]
            passed = {"movement", "pause", "action", "restart", "effects", "sound"} <= set(runtime["controls"])
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            passed = False
        return {"check": "controls", "passed": passed is True, "stored_prose": 0}
