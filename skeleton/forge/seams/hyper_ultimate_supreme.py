"""Check scene binding in a local Forge source export."""


class HyperUltimateSupreme:
    def confirm(self, evidence: dict | None = None) -> dict:
        """Report one source property. No build or release authority."""
        try:
            files = evidence["files"]
            runtime = evidence["runtime"]
            passed = "res://" + runtime["script"] in files[runtime["main_scene"]]
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            passed = False
        return {"check": "scene_binding", "passed": passed is True, "stored_prose": 0}
