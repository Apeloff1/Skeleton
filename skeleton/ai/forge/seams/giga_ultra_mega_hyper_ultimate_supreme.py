"""Check startup binding in a local Forge source export."""


class GigaUltraMegaHyperUltimateSupreme:
    def confirm(self, evidence: dict | None = None) -> dict:
        """Report one source property. No build or release authority."""
        try:
            files = evidence["files"]
            passed = 'run/main_scene="res://scenes/gameplay.tscn"' in files["project.godot"].splitlines()
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            passed = False
        return {"check": "startup_binding", "passed": passed is True, "stored_prose": 0}
