"""Check sound receipts in a local Forge source export."""


class Ultimate:
    def confirm(self, evidence: dict | None = None) -> dict:
        """Report one source property. No build or release authority."""
        try:
            sounds = evidence["sounds"]
            passed = all(c["receipt"]["patch_id"] == c["patch"]["patch_id"] and c["receipt"]["sample_rate"] == c["patch"]["sample_rate"] for c in sounds["cues"].values()) and bool(sounds["cues"])
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            passed = False
        return {"check": "sound_receipts", "passed": passed is True, "stored_prose": 0}
