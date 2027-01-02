"""Check level order in a local Forge source export."""


class Supreme:
    def confirm(self, evidence: dict | None = None) -> dict:
        """Report one source property. No build or release authority."""
        try:
            content = evidence["content"]
            rooms = evidence["rooms"]
            levels = content["levels"]
            selected = rooms["rooms"][:len(levels)]
            passed = bool(levels) and levels == [{"id": r["id"], "kind": r["kind"]} for r in selected]
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            passed = False
        return {"check": "level_order", "passed": passed is True, "stored_prose": 0}
