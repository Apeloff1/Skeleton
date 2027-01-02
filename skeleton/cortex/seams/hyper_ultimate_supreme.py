"""Check scope in a local Forge source export."""


class HyperUltimateSupreme:
    def confirm(self, evidence: dict | None = None) -> dict:
        """Report one source property. No build or release authority."""
        try:
            content = evidence["content"]
            design = evidence["design"]
            passed = design["scope"] == content["scope"]
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            passed = False
        return {"check": "scope", "passed": passed is True, "stored_prose": 0}
