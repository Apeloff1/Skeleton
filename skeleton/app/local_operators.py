"""Explicit local tools for checking authored projects and model candidates."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

# These are the only non-help operations callable without acknowledging local
# control. They accept no further arguments, including abbreviated switches.
_READ_ONLY = {
    "guards": (),
    "candidate": ("--inventory",),
    "supervised": ("--inventory",),
    "genesis": ("--vectors",),
    "qualification": ("--inventory",),
}


def model_lab(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m skeleton app model-lab", allow_abbrev=False,
        description="Run an offline policy check or inspect the installed native AI datasets. "
                    "Choose an owner and use --help for its candidate and measurement options.",
        epilog="Place --trusted-local-operator before the owner for any other operation. "
               "Training also needs --approve-candidate-only. No command promotes or serves weights.",
    )
    parser.add_argument("--trusted-local-operator", action="store_true")
    parser.add_argument("owner", choices=tuple(_READ_ONLY))
    parser.add_argument("options", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    owner, options = args.owner, args.options
    if owner == "guards":
        if options in (["--help"], ["-h"]):
            print("Run the installed guard scenarios locally without a model or network.")
            return 0
        if options:
            parser.error("guards takes no options")
        from skeleton.ai.runtime.operational_ai.guarded_request.cli import main as guards
        return guards()
    if not options:
        options = list(_READ_ONLY[owner])
    elif tuple(options) != _READ_ONLY[owner] and options not in (["--help"], ["-h"]):
        if not args.trusted_local_operator:
            parser.error("place --trusted-local-operator before the owner to use operator options")
    if owner == "candidate":
        from skeleton.ai.runtime.operational_ai.native_candidate import cli
        strict = cli.parser()
    elif owner == "supervised":
        from skeleton.ai.runtime.operational_ai.native_supervised import cli
        strict = cli.parser()
    elif owner == "genesis":
        from skeleton.ai.runtime.operational_ai.native_genesis import cli
        strict = cli.build_parser()
    else:
        from skeleton.ai.runtime.operational_ai.native_qualification import cli
        strict = cli._parser()
    # Check the exact operator switches before handing control to the original
    # owner. The standalone legacy CLIs may accept prefix abbreviations.
    strict.prog = f"{parser.prog} {owner}"
    strict.allow_abbrev = False
    request = strict.parse_args(options)
    if owner == "qualification" and request.run_native and not request.tokenizer_sha256:
        parser.error("native measurements require an explicit --tokenizer-sha256 pin")
    return cli.main(options)


def add_godot_parser(sub) -> None:
    parser = sub.add_parser(
        "godot-check", allow_abbrev=False,
        help="inspect local Godot project settings, scenes, scripts and export presets",
        description="Static project checks only. No engine, export, custom scripts or plugins run.",
    )
    parser.add_argument("projects", type=Path, nargs="*")
    parser.add_argument("--trusted-local-operator", action="store_true")
    parser.add_argument("--cases", action="store_true", help="list available checks without opening any project")
    parser.add_argument("--json", action="store_true", dest="as_json")


def godot_check(args) -> int:
    if args.cases:
        if args.projects:
            print("Choose --cases or supply project directories.", file=sys.stderr)
            return 2
        from skeleton.godot_export.cases import CASES
        checks = [{"case": c.id, "severity": int(c.severity), "title": c.title} for c in CASES.values()]
        if args.as_json:
            print(json.dumps(checks, sort_keys=True))
        else:
            for c in checks:
                print(f"{c['case']}  {c['title']}")
        return 0
    if not args.trusted_local_operator or not 1 <= len(args.projects) <= 16:
        print("Supply --trusted-local-operator and 1 to 16 trusted project folders.", file=sys.stderr)
        return 2
    from skeleton.godot_export.certify import Options, certify_many
    try:
        reports = certify_many(args.projects, Options())
        checked = [{
            "project": str(path), "passed": bool(rep.results) and not rep.failures,
            "checks": [case.to_dict() for case in rep.results],
        } for path, rep in zip(args.projects, reports, strict=True)]
    except (ValueError, OSError, UnicodeError, RecursionError, RuntimeError):
        print("Cannot inspect project. Check local project files and permissions.", file=sys.stderr)
        return 2
    report = {"scope": "static", "engine_run": False, "export_run": False,
              "release_certified": False, "projects": checked}
    if args.as_json:
        print(json.dumps(report, sort_keys=True, default=str))
    else:
        for row in checked:
            print(f"{row['project']}  {'PASS' if row['passed'] else 'CHECK'} (static only)")
            for check in row["checks"]:
                if not check["passed"]:
                    print("  ", check)
    return 0 if all(row["passed"] for row in checked) else 1
