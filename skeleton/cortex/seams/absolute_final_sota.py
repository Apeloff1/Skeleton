"""Check design identity in a local Forge source export."""


class AbsoluteFinal:
    def confirm(self, evidence: dict | None = None) -> dict:
        """Report one source property. No build or release authority."""
        try:
            content = evidence["content"]
            design = evidence["design"]
            passed = len(design["spec_id"]) == 64 and design["spec_id"] == content["spec_id"]
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            passed = False
        return {"check": "design_identity", "passed": passed is True, "stored_prose": 0}
