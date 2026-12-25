"""Check engine in a local Forge source export."""


class AbsoluteFinal:
    def confirm(self, evidence: dict | None = None) -> dict:
        """Report one source property. No build or release authority."""
        try:
            files = evidence["files"]
            design = evidence["design"]
            passed = design["engine"] == "godot4" and "config_version=5" in files["project.godot"].splitlines()
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            passed = False
        return {"check": "engine", "passed": passed is True, "stored_prose": 0}
