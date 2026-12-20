"""Check resource scope in a local Forge source export."""


class MegaHyperUltimateSupreme:
    def confirm(self, evidence: dict | None = None) -> dict:
        """Report one source property. No build or release authority."""
        try:
            runtime = evidence["runtime"]
            passed = runtime["external_assets"] is False
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            passed = False
        return {"check": "resource_scope", "passed": passed is True, "stored_prose": 0}
