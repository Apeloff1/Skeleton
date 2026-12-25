"""Check world era in a local Forge source export."""


class TeraGigaUltraMegaHyperUltimateSupreme:
    def confirm(self, evidence: dict | None = None) -> dict:
        """Report one source property. No build or release authority."""
        try:
            plan = evidence["plan"]
            rooms = evidence["rooms"]
            passed = plan["era"] == rooms["era"]
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            passed = False
        return {"check": "world_era", "passed": passed is True, "stored_prose": 0}
