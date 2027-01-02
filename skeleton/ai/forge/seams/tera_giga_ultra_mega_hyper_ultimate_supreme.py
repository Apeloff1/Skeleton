"""Check sound set in a local Forge source export."""


class TeraGigaUltraMegaHyperUltimateSupreme:
    def confirm(self, evidence: dict | None = None) -> dict:
        """Report one source property. No build or release authority."""
        try:
            sounds = evidence["sounds"]
            passed = set(sounds["cues"]) == {"attack", "hit", "jump", "lost", "reward", "won"}
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            passed = False
        return {"check": "sound_set", "passed": passed is True, "stored_prose": 0}
