"""Original offline art and quest workshops shared by the desktop and CLI."""
from __future__ import annotations

from pathlib import Path
import json
import sys

SPRITE = "Sprites"
MESH = "3D props"
FRONTIER = "Frontier"
DELVE = "Delve"
QUEST = "Quest"
ARCADE = "Arcade"
TIDES = "Tides"
SKY = "Sky Atlas"
MODES = {
    "sprite": SPRITE, "mesh": MESH, "frontier": FRONTIER, "delve": DELVE,
    "quest": QUEST, "arcade": ARCADE, "tides": TIDES, "sky": SKY,
}
ACTIVITIES = {
    SPRITE: "Animate character", MESH: "Inspect model", FRONTIER: "Play campaign",
    DELVE: "Enter dungeon", QUEST: "Play adventure", ARCADE: "Play stages", TIDES: "Sail the course",
    SKY: "Navigate the atlas",
}


def workshop(mode):
    # Explicit imports keep frozen builds and the source inventory in agreement.
    if mode == SPRITE:
        from skeleton.app import sprite_workshop
        return sprite_workshop
    if mode == MESH:
        from skeleton.app import mesh_workshop
        return mesh_workshop
    if mode == FRONTIER:
        from skeleton.app import frontier_workshop
        return frontier_workshop
    if mode == DELVE:
        from skeleton.app import delve_workshop
        return delve_workshop
    if mode == QUEST:
        from skeleton.app import quest_workshop
        return quest_workshop
    if mode == ARCADE:
        from skeleton.app import arcade_workshop
        return arcade_workshop
    if mode == SKY:
        from skeleton.app import sky_workshop
        return sky_workshop
    if mode == TIDES:
        from skeleton.app import tides_workshop
        return tides_workshop
    raise ValueError("unknown workshop")


def add_parser(sub):
    parser = sub.add_parser("workshop", allow_abbrev=False,
                            help="create characters, props, dungeons, adventures, arcade games, sailing courses or sky voyages")
    parser.add_argument("kind", choices=tuple(MODES))
    parser.add_argument("--list", action="store_true", help="show controls and their supported values")
    parser.add_argument("--set", metavar="NAME=VALUE", action="append", default=[],
                        help="set one option, repeat for different options")
    parser.add_argument("--trusted-local-operator", action="store_true",
                        help="confirm permission to create projects on this device")
    parser.add_argument("--design", type=Path, help="reopen a saved JSON design or an unchanged workshop ZIP")
    parser.add_argument("--editor", action="store_true", help="build a portable Frontier campaign editor")
    parser.add_argument("--hero", type=Path, help="sprite design or workshop ZIP for --editor")
    parser.add_argument("--out", type=Path, help="new project ZIP or, with --editor, a new HTML file")
    parser.add_argument("--accept-sha256", help="require an exact match to this previous preview on export")
    parser.add_argument("--json", dest="as_json", action="store_true")


def _settings(mode, changes, design):
    if design is not None:
        from skeleton.app.creator_design import load
        source, values = load(design)
        if mode != source:
            raise ValueError("different workshop")
    else:
        values = {key: default for key, _, _, default in workshop(mode).options()}
    changed = set()
    for assignment in changes:
        key, sep, value = assignment.partition("=")
        if not sep or key not in values or key in changed or not value or len(value) > 128:
            raise ValueError("invalid setting")
        changed.add(key)
        values[key] = value
    return values


def run(args):
    import sqlite3
    from skeleton.app.creator_desktop import deliver, preview

    try:
        mode = MODES[args.kind]
        if (args.editor and (args.list or mode != FRONTIER)) or (args.hero is not None and not args.editor):
            raise ValueError("editor options only apply to Frontier")
        if args.list:
            if args.set or args.out is not None or args.accept_sha256 is not None or args.design is not None:
                raise ValueError("list only")
            controls = []
            for key, label, choices, default in workshop(mode).options():
                is_range = bool(choices and type(choices[0]) is int)
                item = {"name": key, "label": label, "default": default}
                item["range" if is_range else "choices"] = choices
                controls.append(item)
            result = {"workshop": args.kind, "controls": controls}
        else:
            if args.trusted_local_operator is not True:
                raise PermissionError()
            if args.accept_sha256 is not None and args.out is None:
                raise ValueError("digest without output")
            values = _settings(mode, args.set, args.design)
            if args.editor:
                from skeleton.app.creator_desktop import preview_remix

                hero = _settings(SPRITE, (), args.hero)
                plan = preview_remix(values, hero, authorized=args.trusted_local_operator)
            else:
                plan = preview(mode, values, authorized=args.trusted_local_operator)
            if args.accept_sha256 is not None and plan.digest != args.accept_sha256:
                print("The project differs from the approved preview. Review it again.", file=sys.stderr)
                return 2
            if args.out is not None:
                deliver(plan, args.out, authorized=args.trusted_local_operator, accepted=True)
            result = {"workshop": args.kind, "settings": values, "summary": plan.summary,
                      "archive_sha256": plan.digest, "bytes": len(plan.payload),
                      "saved": args.out is not None}
            if args.editor:
                result["editor_sha256"] = result.pop("archive_sha256")
                result["hero"] = hero
        if args.as_json:
            print(json.dumps(result, sort_keys=True, allow_nan=False))
        elif args.list:
            for item in controls:
                allowed = item.get("range") or item.get("choices")
                print(item["name"], "=", item["default"], "  ", item["label"], allowed or "")
        else:
            print(plan.summary)
            print("HTML SHA-256" if args.editor else "ZIP SHA-256", plan.digest)
            if args.out is not None:
                print("Saved. Open the HTML to edit the campaign." if args.editor
                      else "Saved. Extract the ZIP before opening the project.")
        return 0
    except FileExistsError:
        message = "Destination exists. Choose a new filename."
    except PermissionError:
        message = "Check local access and confirm --trusted-local-operator."
    except sqlite3.Error:
        message = "Could not use the local project database. Check temporary folder permissions and free space."
    except (ValueError, KeyError, TypeError, OverflowError):
        message = ("Invalid workshop input. Use --list for controls. Choose a new .zip file "
                   "or use frontier --editor with a new .html file.")
    except (RuntimeError, ImportError, OSError):
        message = "Check the installed workshop files and local folder permissions."
    print(message, file=sys.stderr)
    return 2
