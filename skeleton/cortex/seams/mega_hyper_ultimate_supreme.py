"""Check gameplay in a local Forge source export."""


class MegaHyperUltimateSupreme:
    def confirm(self, evidence: dict | None = None) -> dict:
        """Report one source property. No build or release authority."""
        try:
            runtime = evidence["runtime"]
            content = evidence["content"]
            design = evidence["design"]
            passed = design["gameplay"] == runtime["gameplay"] == content["gameplay"]
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            passed = False
        return {"check": "gameplay", "passed": passed is True, "stored_prose": 0}
