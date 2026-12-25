"""Check player in a local Forge source export."""


class GigaUltraMegaHyperUltimateSupreme:
    def confirm(self, evidence: dict | None = None) -> dict:
        """Report one source property. No build or release authority."""
        try:
            rooms = evidence["rooms"]
            passed = rooms["occupancy"]["player"] == 1
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            passed = False
        return {"check": "player", "passed": passed is True, "stored_prose": 0}
