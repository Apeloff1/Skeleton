"""Check genre in a local Forge source export."""


class PetaTeraGigaUltraMegaHyperUltimateSupreme:
    def confirm(self, evidence: dict | None = None) -> dict:
        """Report one source property. No build or release authority."""
        try:
            runtime = evidence["runtime"]
            content = evidence["content"]
            design = evidence["design"]
            passed = design["genre"] == content["genre"] == runtime["genre"]
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            passed = False
        return {"check": "genre", "passed": passed is True, "stored_prose": 0}
