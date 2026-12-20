"""Check room identity in a local Forge source export."""


class PetaTeraGigaUltraMegaHyperUltimateSupreme:
    def confirm(self, evidence: dict | None = None) -> dict:
        """Report one source property. No build or release authority."""
        try:
            rooms = evidence["rooms"]
            passed = len({room["id"] for room in rooms["rooms"]}) == rooms["count"]
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            passed = False
        return {"check": "room_identity", "passed": passed is True, "stored_prose": 0}
