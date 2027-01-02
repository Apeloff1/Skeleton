"""Check guide shipped in a local Forge source export."""


class Supreme:
    def confirm(self, evidence: dict | None = None) -> dict:
        """Report one source property. No build or release authority."""
        try:
            files = evidence["files"]
            passed = bool(files["PLAY.md"].strip())
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            passed = False
        return {"check": "guide_shipped", "passed": passed is True, "stored_prose": 0}
