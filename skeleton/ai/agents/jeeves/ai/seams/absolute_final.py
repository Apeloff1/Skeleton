"""Check game title in a local Forge source export."""


class AbsoluteFinal:
    def confirm(self, evidence: dict | None = None) -> dict:
        """Report one source property. No build or release authority."""
        try:
            design = evidence["design"]
            passed = bool(design["title"].strip()) and len(design["title"]) <= 256
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            passed = False
        return {"check": "game_title", "passed": passed is True, "stored_prose": 0}
