"""Check export presets in a local Forge source export."""


class PetaTeraGigaUltraMegaHyperUltimateSupreme:
    def confirm(self, evidence: dict | None = None) -> dict:
        """Report one source property. No build or release authority."""
        try:
            files = evidence["files"]
            passed = "[preset.0]" in files["export_presets.cfg"].splitlines()
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            passed = False
        return {"check": "export_presets", "passed": passed is True, "stored_prose": 0}
