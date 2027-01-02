"""Shared offline game tools for the application and frozen console."""
from __future__ import annotations

import argparse

COMMANDS = (
    "creator", "collection", "playtest-times", "economy-lab", "encounter-lab", "quality-lab",
    "workshop", "expedition", "frontier-voyage", "dragon-game", "story", "mechanic-game",
    "inspect-build", "godot-check",
)


def add_creator_parsers(sub) -> None:
    from skeleton.app import (
        creator_collection, creator_economy, creator_encounter, creator_quality,
        creator_workshops, expedition_voyage, playtest_report,
    )
    from skeleton.app.build_inspection import add_inspection_parser
    from skeleton.app.dragon_tools import add_dragon_parser
    from skeleton.app.jeeves_studio_tools import add_expedition_parser
    from skeleton.app.local_operators import add_godot_parser
    from skeleton.app.mechanic_build import add_mechanic_parser
    from skeleton.app.story_tools import add_story_parser

    desktop = sub.add_parser("creator", allow_abbrev=False, help="open the offline desktop game builder")
    desktop.add_argument("--check", action="store_true", help="construct and close the desktop without opening a game")
    creator_collection.add_parser(sub)
    playtest_report.add_parser(sub)
    creator_economy.add_parser(sub)
    creator_encounter.add_parser(sub)
    creator_quality.add_parser(sub)
    expedition_voyage.add_parser(sub)
    creator_workshops.add_parser(sub)
    add_expedition_parser(sub)
    add_dragon_parser(sub)
    add_story_parser(sub)
    add_mechanic_parser(sub)
    add_inspection_parser(sub)
    add_godot_parser(sub)


def run_creator(args: argparse.Namespace) -> int:
    if args.command == "creator":
        from skeleton.app import creator_desktop
        return creator_desktop.smoke() if args.check else creator_desktop.main()
    if args.command == "collection":
        from skeleton.app import creator_collection
        return creator_collection.run(args)
    if args.command == "economy-lab":
        from skeleton.app import creator_economy
        return creator_economy.run(args)
    if args.command == "encounter-lab":
        from skeleton.app import creator_encounter
        return creator_encounter.run(args)
    if args.command == "quality-lab":
        from skeleton.app import creator_quality
        return creator_quality.run(args)
    if args.command == "frontier-voyage":
        from skeleton.app import expedition_voyage
        return expedition_voyage.run(args)
    if args.command == "playtest-times":
        from skeleton.app import playtest_report
        return playtest_report.run(args)
    if args.command == "workshop":
        from skeleton.app import creator_workshops
        return creator_workshops.run(args)
    if args.command == "godot-check":
        from skeleton.app.local_operators import godot_check
        return godot_check(args)
    if args.command == "expedition":
        from skeleton.app.jeeves_studio_tools import run_expedition
        return run_expedition(args)
    if args.command == "dragon-game":
        from skeleton.app.dragon_tools import run_dragon
        return run_dragon(args)
    if args.command == "story":
        from skeleton.app.story_tools import run_story
        return run_story(args)
    if args.command == "mechanic-game":
        from skeleton.app.mechanic_build import run_mechanic
        return run_mechanic(args)
    if args.command == "inspect-build":
        from skeleton.app.build_inspection import run_inspection
        return run_inspection(args)
    raise ValueError("unknown creator command")


def console(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="SkeletonOffline", allow_abbrev=False)
    add_creator_parsers(parser.add_subparsers(dest="command", required=True))
    return run_creator(parser.parse_args(argv))
