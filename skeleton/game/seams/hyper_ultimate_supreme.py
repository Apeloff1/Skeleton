"""Check extraction in a local Forge source export."""


class HyperUltimateSupreme:
    def confirm(self, evidence: dict | None = None) -> dict:
        """Report one source property. No build or release authority."""
        try:
            rooms = evidence["rooms"]
            passed = rooms["occupancy"]["extract"] >= 1
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            passed = False
        return {"check": "extraction", "passed": passed is True, "stored_prose": 0}
