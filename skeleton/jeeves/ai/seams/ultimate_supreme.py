"""Check convoy in a local Forge source export."""


class UltimateSupreme:
    def confirm(self, evidence: dict | None = None) -> dict:
        """Report one source property. No build or release authority."""
        try:
            convoy = evidence["content"]["expedition"]["convoy"]
            # Direct travel is legitimate for several profiles. Check the
            # selected plan, including its energy and danger, node for node.
            passed = (convoy == evidence["planned_offer"]["convoy"]
                      and all(type(convoy[k]) is int for k in ("healing", "danger", "energy"))
                      and 10 <= convoy["healing"] <= 45)
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            passed = False
        return {"check": "convoy", "passed": passed is True, "stored_prose": 0}
