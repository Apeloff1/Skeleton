"""Check expedition guide in a local Forge source export."""


class TeraGigaUltraMegaHyperUltimateSupreme:
    def confirm(self, evidence: dict | None = None) -> dict:
        """Report one source property. No build or release authority."""
        try:
            runtime = evidence["runtime"]
            passed = bool(runtime["controls"]["expedition"].strip())
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            passed = False
        return {"check": "expedition_guide", "passed": passed is True, "stored_prose": 0}
