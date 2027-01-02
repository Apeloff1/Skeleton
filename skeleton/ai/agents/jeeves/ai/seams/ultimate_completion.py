"""Check expedition policies in a local Forge source export."""


class Ultimate:
    def confirm(self, evidence: dict | None = None) -> dict:
        """Report one source property. No build or release authority."""
        try:
            offer = evidence["content"]["expedition"]
            planned = evidence["planned_offer"]
            passed = (len(offer["profiles"]) == 10 and all(
                offer[k] == planned[k] for k in ("schema", "profiles", "guide", "cargo", "event")
            ))
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            passed = False
        return {"check": "expedition_policies", "passed": passed is True, "stored_prose": 0}
