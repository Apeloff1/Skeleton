"""Check courier in a local Forge source export."""


class UltraMegaHyperUltimateSupreme:
    def confirm(self, evidence: dict | None = None) -> dict:
        """Report one source property. No build or release authority."""
        try:
            courier = evidence["content"]["expedition"]["courier"]
            passed = (courier == evidence["planned_offer"]["courier"]
                      and all(type(courier[k]) is int for k in ("cost", "win_bonus", "danger", "energy"))
                      and 1 <= courier["cost"] <= 30 and 10 * courier["cost"] < courier["win_bonus"] <= 700)
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            passed = False
        return {"check": "courier", "passed": passed is True, "stored_prose": 0}
