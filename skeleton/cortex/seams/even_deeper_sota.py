"""Check design schema in a local Forge source export."""


class EvenDeeper:
    def confirm(self, evidence: dict | None = None) -> dict:
        """Report one source property. No build or release authority."""
        try:
            design = evidence["design"]
            passed = design["schema_version"] == "skeleton.game_design_spec.v1"
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            passed = False
        return {"check": "design_schema", "passed": passed is True, "stored_prose": 0}
