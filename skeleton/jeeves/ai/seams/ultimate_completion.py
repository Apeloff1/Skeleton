"""Check expedition policies in a local Forge source export."""


class Ultimate:
    def confirm(self, evidence: dict | None = None) -> dict:
        """Report one source property. No build or release authority."""
        try:
            content = evidence["content"]
            passed = len(content["expedition"]["profiles"]) == 10
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            passed = False
        return {"check": "expedition_policies", "passed": passed is True, "stored_prose": 0}
