"""Check movement in a local Forge source export."""


class UltimateSupreme:
    def confirm(self, evidence: dict | None = None) -> dict:
        """Report one source property. No build or release authority."""
        try:
            runtime = evidence["runtime"]
            design = evidence["design"]
            passed = 0 < runtime["gameplay"]["player_speed"] == design["gameplay"]["player_speed"]
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            passed = False
        return {"check": "movement", "passed": passed is True, "stored_prose": 0}
