"""Check runtime schema in a local Forge source export."""


class GigaUltraMegaHyperUltimateSupreme:
    def confirm(self, evidence: dict | None = None) -> dict:
        """Report one source property. No build or release authority."""
        try:
            runtime = evidence["runtime"]
            passed = runtime["schema"] == "skeleton.forge.interactive-game.v1"
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            passed = False
        return {"check": "runtime_schema", "passed": passed is True, "stored_prose": 0}
