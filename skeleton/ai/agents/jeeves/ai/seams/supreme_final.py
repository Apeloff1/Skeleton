"""Check record controls in a local Forge source export."""


class Supreme:
    def confirm(self, evidence: dict | None = None) -> dict:
        """Report one source property. No build or release authority."""
        try:
            runtime = evidence["runtime"]
            passed = {"save_records", "load_records"} <= set(runtime["controls"])
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            passed = False
        return {"check": "record_controls", "passed": passed is True, "stored_prose": 0}
