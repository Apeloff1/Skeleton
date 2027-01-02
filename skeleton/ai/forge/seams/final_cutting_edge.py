"""Check playtest script in a local Forge source export."""


class FinalSOTA:
    def confirm(self, evidence: dict | None = None) -> dict:
        """Report one source property. No build or release authority."""
        try:
            files = evidence["files"]
            runtime = evidence["runtime"]
            passed = runtime["smoke_script"] == "scripts/runtime/interactive_smoke.gd" and bool(files[runtime["smoke_script"]].strip())
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            passed = False
        return {"check": "playtest_script", "passed": passed is True, "stored_prose": 0}
