"""Check game script in a local Forge source export."""


class Confirmation:
    def confirm(self, evidence: dict | None = None) -> dict:
        """Report one source property. No build or release authority."""
        try:
            files = evidence["files"]
            runtime = evidence["runtime"]
            passed = runtime["script"] == "scripts/runtime/playable_game.gd" and bool(files[runtime["script"]].strip())
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            passed = False
        return {"check": "game_script", "passed": passed is True, "stored_prose": 0}
