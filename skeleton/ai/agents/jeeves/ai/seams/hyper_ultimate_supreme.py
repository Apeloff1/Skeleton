"""Check ending guide in a local Forge source export."""


class HyperUltimateSupreme:
    def confirm(self, evidence: dict | None = None) -> dict:
        """Report one source property. No build or release authority."""
        try:
            runtime = evidence["runtime"]
            passed = bool(runtime["guide"]["ending"].strip())
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            passed = False
        return {"check": "ending_guide", "passed": passed is True, "stored_prose": 0}
