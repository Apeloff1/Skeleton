"""Check world seed in a local Forge source export."""


class Supreme:
    def confirm(self, evidence: dict | None = None) -> dict:
        """Report one source property. No build or release authority."""
        try:
            plan = evidence["plan"]
            rooms = evidence["rooms"]
            passed = bool(plan["seed"]) and plan["seed"] == rooms["seed"]
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            passed = False
        return {"check": "world_seed", "passed": passed is True, "stored_prose": 0}
