"""Check room count in a local Forge source export."""


class MegaHyperUltimateSupreme:
    def confirm(self, evidence: dict | None = None) -> dict:
        """Report one source property. No build or release authority."""
        try:
            rooms = evidence["rooms"]
            passed = 0 < rooms["count"] == len(rooms["rooms"])
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            passed = False
        return {"check": "room_count", "passed": passed is True, "stored_prose": 0}
