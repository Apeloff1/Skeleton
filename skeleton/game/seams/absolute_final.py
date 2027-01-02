"""Check main scene in a local Forge source export."""


class AbsoluteFinal:
    def confirm(self, evidence: dict | None = None) -> dict:
        """Report one source property. No build or release authority."""
        try:
            files = evidence["files"]
            runtime = evidence["runtime"]
            passed = runtime["main_scene"] == "scenes/gameplay.tscn" and runtime["main_scene"] in files
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            passed = False
        return {"check": "main_scene", "passed": passed is True, "stored_prose": 0}
