"""Compatibility adapter for the original local Godot exporter."""

from pathlib import Path
from typing import Any

from skeleton.forge.game_builder import RUN_SCHEMA, build_playable_game


class EnhancedGodot:
    def emit(self, spec: dict[str, Any], out: Path) -> dict[str, Any]:
        """Accept a Projects brief, a single brief field, or a FullGameBuilder run.

        A previous run supplies design input only. Never install caller-supplied
        scripts, trust its playtest verdict, or overwrite an existing project.
        """
        if not isinstance(spec, dict):
            raise ValueError("expected a game brief")
        if spec.get("schema_version") == RUN_SCHEMA:
            if spec.get("ok") is not True or not isinstance(spec.get("spec"), dict):
                raise ValueError("expected a successful game build")
            brief = spec["spec"].get("brief")
            if not isinstance(brief, str):
                raise ValueError("game build has no source brief")
        else:
            brief = spec["brief"] if set(spec) == {"brief"} else spec

        result = build_playable_game(brief, out=str(Path(out)), overwrite=False)
        project = result.get("project")
        interactive = result.get("interactive") or {}
        ok = result["ok"] and project is not None
        return {
            "ok": ok,
            "files": project["count"] if ok else 0,
            "project": project if ok else None,
            "playable": ok and interactive.get("input_journey_verified") is True,
            "enhanced": ok and interactive.get("available") is True,
            "beta_ready": False,
            "interactive": interactive,
            "error": None if ok else result.get("error") or "project publication failed",
        }
