"""Check save budget in a local Forge source export."""


class UltimateSupreme:
    def confirm(self, evidence: dict | None = None) -> dict:
        """Report one source property. No build or release authority."""
        try:
            runtime = evidence["runtime"]
            passed = type(runtime["save"]["max_bytes"]) is int and 0 < runtime["save"]["max_bytes"] <= 4096
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            passed = False
        return {"check": "save_budget", "passed": passed is True, "stored_prose": 0}
