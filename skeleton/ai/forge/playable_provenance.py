"""Reconstruct the selected playable prototype and its in-game portal.

These receipts cover source identity, not engine execution or publisher
authentication. The complete project still has a separate source manifest.
"""
from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from skeleton.forge.archetype_content import verified_archetype_files
from skeleton.forge.playable_portal import SCRIPT_PATH, verify_playable_portal
from skeleton.forge.playable_tuning import SOURCE_PATH
from skeleton.forge.source_manifest import source_manifest

SCHEMA = "skeleton.gameforge.playable_source.v1"


def playable_source_receipt(
    files: Mapping[str, str], mode: str, *,
    operator_axes: Mapping[str, float] | None = None,
    start_in_prototype: bool = False,
) -> dict[str, Any]:
    """Bind the prototype to the final startup file and verified return portal."""
    if not verify_playable_portal(files, mode, start_in_prototype=start_in_prototype):
        raise ValueError("final in-game playable portal verification failed")
    expected = verified_archetype_files(files, mode, operator_axes=operator_axes)
    if expected is None:
        raise ValueError("final native playable mechanics verification failed")
    # Even a direct-launch game needs the portal to return to the Forge world.
    expected[SCRIPT_PATH] = files[SCRIPT_PATH]
    expected["project.godot"] = files["project.godot"]
    manifest = source_manifest(expected)
    scene = f"res://scenes/archetypes/{mode}/main.tscn"
    return {
        "schema": SCHEMA,
        "mode": mode,
        "scene": scene,
        "launch_scene": scene if start_in_prototype else None,
        "launcher": None if start_in_prototype else SCRIPT_PATH,
        "source_files": manifest["files"],
        "source_sha256": manifest["sha256"],
        **({"tuning": json.loads(expected[SOURCE_PATH])} if SOURCE_PATH in expected else {}),
    }


def verify_playable_source(
    files: Mapping[str, str], receipt: Mapping[str, Any],
) -> bool:
    """Check the whole closed receipt against a new deterministic reconstruction."""
    if type(receipt) is not dict or type(files) is not dict or receipt.get("schema") != SCHEMA:
        return False
    try:
        axes = receipt["tuning"]["axes"] if "tuning" in receipt else None
        expected = playable_source_receipt(
            files, receipt["mode"], operator_axes=axes,
            start_in_prototype=receipt["launch_scene"] is not None,
        )
        # Unlike native equality, JSON distinguishes booleans from numbers.
        return expected == receipt and json.dumps(
            expected, sort_keys=True, allow_nan=False,
        ) == json.dumps(receipt, sort_keys=True, allow_nan=False)
    except (KeyError, TypeError, ValueError, OverflowError, AttributeError, RecursionError):
        return False


__all__ = ["SCHEMA", "playable_source_receipt", "verify_playable_source"]
