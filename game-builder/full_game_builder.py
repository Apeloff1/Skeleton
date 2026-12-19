"""Compatibility entry point for callers of the original local game builder."""

from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from skeleton.forge.game_builder import build_playable_game, public_payload
from skeleton.forge.source_manifest import source_manifest


class FullGameBuilder:
    def build(self, brief: str) -> dict[str, Any]:
        """Compile a prototype and return its source, checks and actual progress."""
        if not isinstance(brief, str) or not brief.strip():
            raise ValueError("brief required")
        execution_id = str(uuid4())
        steps = []

        def record(progress: float, stage: str) -> None:
            steps.append({"name": stage, "output": f"{progress:.0%}"})

        result = build_playable_game(brief, execution_id=execution_id, on_progress=record)
        game = public_payload(result, include_files=result["ok"])
        design = result.get("spec") or {}
        interactive = result.get("interactive") or {}
        return {
            **game,
            "id": execution_id,
            "title": design.get("title"),
            "genre": design.get("genre"),
            "steps": steps,
            "godot_files": game["file_names"] if result["ok"] else [],
            "source_manifest": source_manifest(result["files"]) if result["ok"] else None,
            "playable": result["ok"] and interactive.get("input_journey_verified") is True,
            "full_game": False,
            "local_model": False,
            "beta_ready": False,
            "ts": datetime.now(timezone.utc).isoformat(),
        }
