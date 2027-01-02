"""Check era profiles in a local Forge source export."""


class UltraMegaHyperUltimateSupreme:
    def confirm(self, evidence: dict | None = None) -> dict:
        """Report one source property. No build or release authority."""
        try:
            sounds = evidence["sounds"]
            passed = bool(sounds["cues"]) and all(c["tuning"]["id"].startswith("ERA5120-") for c in sounds["cues"].values())
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            passed = False
        return {"check": "era_profiles", "passed": passed is True, "stored_prose": 0}
