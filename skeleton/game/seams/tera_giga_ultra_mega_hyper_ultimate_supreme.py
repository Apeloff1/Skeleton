"""Check vitality in a local Forge source export."""


class TeraGigaUltraMegaHyperUltimateSupreme:
    def confirm(self, evidence: dict | None = None) -> dict:
        """Report one source property. No build or release authority."""
        try:
            content = evidence["content"]
            passed = type(content["player_hp"]) is int and content["player_hp"] > 0
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            passed = False
        return {"check": "vitality", "passed": passed is True, "stored_prose": 0}
