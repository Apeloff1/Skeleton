"""Check save scope in a local Forge source export."""


class UltraMegaHyperUltimateSupreme:
    def confirm(self, evidence: dict | None = None) -> dict:
        """Report one source property. No build or release authority."""
        try:
            runtime = evidence["runtime"]
            passed = runtime["save"]["path"] == "user://forge_records_<profile-identity>.json"
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            passed = False
        return {"check": "save_scope", "passed": passed is True, "stored_prose": 0}
