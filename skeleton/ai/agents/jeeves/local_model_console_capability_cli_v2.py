#!/usr/bin/env python3
"""Browse declared systems and plan local learning sessions without starting an emulator."""

from __future__ import annotations

import argparse
from dataclasses import asdict
import json
import sys

from skeleton.jeeves.local_model_console_capability_v2 import make_capability_v2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, allow_abbrev=False,
        epilog="Installation is checked only against an operator registry. No execution or qualification.",
    )
    parser.add_argument("--db", help="local fleet_database_v2.json or fleet_database_v3.json")
    parser.add_argument("--registry", help="absolute path to an existing operator-approved registry")
    sub = parser.add_subparsers(dest="cmd", required=True)

    def command(name: str, help_text: str) -> argparse.ArgumentParser:
        return sub.add_parser(name, help=help_text, allow_abbrev=False)

    for name, description in (
        ("list", "list declared core IDs"),
        ("summary", "show declared, inspected and qualified counts"),
        ("validate", "check static catalog structure and size"),
        ("card", "show a model-facing summary"),
        ("choices", "list emulator choices by hardware"),
        ("matrix", "show installation and qualification evidence for each core"),
        ("csv", "print a CSV table"),
        ("markdown", "print a Markdown table"),
        ("eras", "group core IDs by era"),
        ("categories", "group core IDs by category"),
        ("curriculum", "suggest a learning sequence"),
    ):
        command(name, description)
    command("get", "inspect one catalog record").add_argument("core")
    command("status", "check the installation evidence for a core").add_argument("--core", required=True)
    command("search", "search core names, hardware and notes").add_argument("query")
    filters = command("filter", "combine hardware, era, category, accuracy and BIOS filters")
    for field in ("era", "category", "hardware", "accuracy"):
        filters.add_argument("--" + field)
    filters.add_argument("--bios", type=str.lower, choices=("true", "false"))
    recommend = command("recommend", "suggest cores for a learning goal")
    recommend.add_argument("--goal", default="general")
    recommend.add_argument("--limit", type=int, default=5)
    plan = command("plan", "prepare a bounded, non-executable learning plan")
    plan.add_argument("--hardware", help="hardware name or substring, for example SNES")
    plan.add_argument("--max-steps", type=int, default=1000, help="step budget from 1 to 10000")
    plan.add_argument("--accuracy", action="store_true", help="prefer cycle-accurate cores")
    args = parser.parse_args(argv)
    if args.cmd == "recommend" and not 1 <= args.limit <= 512:
        parser.error("limit must be between 1 and 512")
    if args.cmd == "plan" and not 1 <= args.max_steps <= 10000:
        parser.error("max-steps must be between 1 and 10000")
    if any(isinstance(value, str) and not value.strip() for value in vars(args).values()):
        parser.error("empty arguments are not supported")
    try:
        cap = make_capability_v2(args.db, args.registry)
    except (OSError, ValueError, AttributeError, RecursionError):
        print("Cannot verify the local fleet database or operator registry.", file=sys.stderr)
        return 2

    simple = {
        "list": cap.list_cores, "summary": cap.fleet_summary, "validate": cap.validate_fleet,
        "choices": cap.emulator_console_choices, "matrix": cap.qualification_matrix,
        "eras": cap.by_era, "categories": cap.by_category, "curriculum": cap.curriculum,
    }
    if args.cmd in simple:
        result = simple[args.cmd]()
    elif args.cmd == "card":
        print(cap.model_card("detailed"))
        return 0
    elif args.cmd == "csv":
        print(cap.to_csv(), end="")
        return 0
    elif args.cmd == "markdown":
        print(cap.to_markdown_table())
        return 0
    elif args.cmd in ("get", "status"):
        record = cap.get(args.core)
        if record is None:
            print(json.dumps({"error": "not_found"}))
            return 1
        result = asdict(record)
        if args.cmd == "status":
            result["hardware_targets"] = result.pop("hardware")
            result["execution_checked"] = False
    elif args.cmd == "search":
        result = [asdict(record) for record in cap.search(args.query)]
    elif args.cmd == "filter":
        records = cap.filter(
            era=args.era, category=args.category, hardware_contains=args.hardware, accuracy=args.accuracy,
            bios_required=None if args.bios is None else args.bios == "true",
        )
        result = [asdict(record) for record in records]
    elif args.cmd == "recommend":
        result = cap.recommend_for_learning(args.goal, args.limit)
    else:
        result = cap.plan_session(args.hardware, args.max_steps, args.accuracy)
    print(json.dumps(result, indent=2))
    if args.cmd == "validate" and not result["healthy"]:
        return 1
    if args.cmd == "plan" and not result["recommended_cores"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
