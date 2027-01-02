"""Check map reachability in a local Forge source export."""


class UltraMegaHyperUltimateSupreme:
    def confirm(self, evidence: dict | None = None) -> dict:
        """Report one source property. No build or release authority."""
        try:
            rooms = evidence["rooms"]
            passed = rooms["reachable"] is True and rooms["rooms"][0]["kind"] == "spawn"
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            passed = False
        return {"check": "map_reachability", "passed": passed is True, "stored_prose": 0}
