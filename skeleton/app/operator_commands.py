"""Explicit local commands. Delegate argument and evidence validation to each owner."""
from __future__ import annotations

import argparse
import json
import sys

COMMANDS = {
    "studio-tools": {
        "consoles": "Browse console profiles and plan original homebrew sessions",
        "create": "Build an original game from an intent or an authored Tiled world",
        "story-check": "Inspect a story checkpoint and its source",
        "story-merge": "Merge two offline story checkpoints against their ancestor",
        "reading": "Export an accessible story edition",
        "bookmarks": "Review or restore a private story bookmark",
        "captions": "Edit and review caption timing",
        "labels": "Review accessibility labels on scene objects",
        "suggest-labels": "Create an editable object label proposal",
        "dragon-lessons": "Inspect Dragon corrections from game production",
        "campaign": "Resume or inspect a local production campaign",
        "campaign-review": "Check production gates against an existing campaign",
        "port-plan": "Preview a homebrew game port across platforms",
        "similarity": "Compare original work against a local evidence corpus",
        "tiled": "Validate a Tiled map for original game authoring",
        "npc": "Build or inspect a character blueprint",
        "story": "Work with a living story blueprint",
    },
    "local-audit": {
        "events": "Check an exported event journal without sending any data",
        "laptop": "Check first-laptop source evidence or request a bounded host observation",
        "diagnose": "Diagnose Jeeves operations from bounded JSON input",
        "operations": "Audit native evidence or print a portable observation",
        "cold-start": "Check Jeeves recovery without activating a model",
        "flight": "Read private inference telemetry under the exact local identity",
        "trust": "Check an offline gate or run the contract selftest",
        "preflight": "Check first-laptop readiness for offline cognition",
        "installed": "Check installed laptop source and state integrity",
    },
}


def _owner(group, tool):
    # The dispatcher accepts only these command names. No module path comes
    # from the command line, a project document or a downloaded manifest.
    if group == "studio-tools":
        if tool == "consoles":
            from skeleton.jeeves.local_model_console_capability_cli import main
            return main
        if tool == "create":
            from skeleton.ai.game_builder.original_game_studio_cli import main
            return main
        if tool == "story-check":
            from skeleton.ai.game_builder.studio_story_checkpoint_cli import main
            return main
        if tool == "story-merge":
            from skeleton.ai.game_builder.studio_story_checkpoint_merge_cli import main
            return main
        if tool == "reading":
            from skeleton.ai.game_builder.studio_story_accessibility_cli import main
            return main
        if tool == "bookmarks":
            from skeleton.ai.game_builder.studio_story_reading_bookmark_cli import main
            return main
        if tool == "captions":
            from skeleton.ai.game_builder.studio_caption_timing_cli import main
            return main
        if tool == "labels":
            from skeleton.ai.game_builder.studio_scene_object_accessibility_cli import main
            return main
        if tool == "suggest-labels":
            from skeleton.ai.game_builder.studio_scene_object_accessibility_proposal_cli import main
            return main
        if tool == "dragon-lessons":
            from skeleton.ai.game_builder.studio_dragon_lessons_cli import main
            return main
        if tool == "campaign":
            from skeleton.ai.game_builder.studio_campaign_cli import main
            return main
        if tool == "campaign-review":
            from skeleton.ai.game_builder.studio_campaign_assurance_cli import main
            return main
        if tool == "port-plan":
            from skeleton.ai.game_builder.progressive_port_cli import main
            return main
        if tool == "similarity":
            from skeleton.ai.game_builder.plagiarism_cli import main
            return main
        if tool == "tiled":
            from skeleton.ai.game_builder.tiled_map_cli import main
            return main
        if tool == "npc":
            from skeleton.ai.game_builder.npc_blueprint_cli import main
            return main
        if tool == "story":
            from skeleton.ai.game_builder.living_story_blueprint_cli import main
            return main
    if group == "local-audit":
        if tool == "events":
            from skeleton.app.event_review import main
            return main
        if tool == "laptop":
            from skeleton.jeeves.native_fabric.laptop_ops.batch.cli import main
            return main
        if tool == "diagnose":
            from skeleton.jeeves.native_fabric.laptop_ops.cli import main
            return main
        if tool == "operations":
            from skeleton.jeeves.native_fabric.operator_cli import run
            return run
        if tool == "cold-start":
            from skeleton.jeeves.agent.native_cold_doctor import main
            return main
        if tool == "flight":
            from skeleton.ai.runtime.operational_ai.orchestration.flight_control.daemon.operator_cli import main
            return main
        if tool == "trust":
            from skeleton.ai.runtime.operational_ai.trust_gates.cli import main
            return main
        if tool == "preflight":
            from skeleton.ai.runtime.operational_ai.offline_cognition.first_laptop_preflight import main
            return main
        if tool == "installed":
            from skeleton.ai.runtime.operational_ai.laptop_runtime.cli_doctor import main
            return main
    raise ValueError("unknown local operator")


def dispatch(group: str, argv: list[str]) -> int:
    commands = COMMANDS[group]
    parser = argparse.ArgumentParser(
        prog=f"python -m skeleton app {group}", allow_abbrev=False,
        description="Select a local command. Use TOOL --help to see its input and authority requirements.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="\n".join(f"  {name:16s} {help_text}" for name, help_text in commands.items()),
    )
    parser.add_argument("--list", action="store_true", help="print the JSON catalog without loading a tool")
    parser.add_argument("--trusted-local-operator", action="store_true",
                        help="acknowledge local control before TOOL. Each tool still checks its own permissions.")
    parser.add_argument("tool", nargs="?", choices=commands)
    parser.add_argument("options", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    if args.list:
        if args.tool or args.trusted_local_operator:
            parser.error("use --list by itself")
        print(json.dumps(commands, sort_keys=True))
        return 0
    if not args.tool:
        parser.print_help()
        return 0 if not argv else 2
    options = args.options or ["--help"]
    if options not in (["--help"], ["-h"]) and not args.trusted_local_operator:
        print("Place --trusted-local-operator before the command name.", file=sys.stderr)
        return 2
    try:
        owner = _owner(group, args.tool)
    except ImportError as exc:
        print(f"Local command unavailable. Check dependencies for {exc.name or args.tool}.", file=sys.stderr)
        return 2
    return owner(options)
