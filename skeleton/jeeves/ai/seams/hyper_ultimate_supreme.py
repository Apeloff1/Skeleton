"""Check ending guide in a local Forge source export."""


class HyperUltimateSupreme:
    def confirm(self, evidence: dict | None = None) -> dict:
        """Report one source property. No build or release authority."""
        try:
            runtime = evidence["runtime"]
            guide = runtime["guide"]
            if "ending" in guide:
                ending = guide["ending"]
                passed = isinstance(ending, str) and bool(ending.strip()) and ending in evidence["files"]["PLAY.md"]
            else:
                # Only platformers require a landmark-specific ending. For the
                # other games verify the actual fallback and victory display.
                script = evidence["files"]["scripts/runtime/playable_game.gd"]
                passed = (runtime["genre"] in ("puzzle", "top_down_shooter", "rpg_roguelike")
                          and 'var ending: String = str(guide.get("ending", "You made it back."))' in script
                          and 'ending if phase == "won"' in script)
        except (KeyError, IndexError, AttributeError, TypeError, ValueError):
            passed = False
        return {"check": "ending_guide", "passed": passed is True, "stored_prose": 0}
