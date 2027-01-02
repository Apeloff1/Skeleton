"""Check sound theme in a local Forge source export."""


class UltimateSupreme:
    def confirm(self, evidence: dict | None = None) -> dict:
        """Report one source property. No build or release authority."""
        try:
            content = evidence["content"]
            sounds = evidence["sounds"]
            passed = sounds["theme"] == content["gameplay"]["theme"]
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            passed = False
        return {"check": "sound_theme", "passed": passed is True, "stored_prose": 0}
