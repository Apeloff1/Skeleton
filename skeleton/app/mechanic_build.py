"""Use the same Jeeves preview, rule and Forge export owners without a server."""
from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile


def add_mechanic_parser(sub) -> None:
    p = sub.add_parser("mechanic-game", allow_abbrev=False,
                       help="preview Jeeves rules or create a new Godot project ZIP")
    p.add_argument("family", nargs="?", help="rule key, e.g. combat")
    p.add_argument("--variant", type=int, help="one-based rule number (default 1)")
    p.add_argument("--set", action="append", default=[], metavar="KEY=NUMBER",
                   help="replace one initial value per key")
    p.add_argument("--genre", default="platformer",
                   choices=("platformer", "puzzle", "top_down_shooter", "roguelike"))
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--list", action="store_true", help="list available inputs or inspect one family")
    mode.add_argument("--sample", action="store_true", help="read one Jeeves preview JSON from stdin")
    p.add_argument("--out", type=Path, help="write a new ZIP. Omit for a preview without a build")
    p.add_argument("--json", action="store_true", dest="as_json")


def _selection(args, catalog):
    if args.sample:
        from skeleton.jeeves.native_fabric.laptop_ops.strict_json import decode
        if args.family or args.variant is not None or args.set or sys.stdin.isatty():
            raise ValueError("use only sample inputs")
        data = decode(sys.stdin.buffer.read(8193), maximum=8192)
        if not isinstance(data, dict):
            raise ValueError("expected an object")
        # A saved comparison may include descriptive output. It is never authoritative.
        if set(data) == {"commit", "preset", "request", "name", "lines"}:
            data = data["request"]
        elif set(data) == {"input", "preview"}:
            data = data["input"]
        if not isinstance(data, dict) or set(data) != {"family", "variant", "controls"}:
            raise ValueError("invalid selection")
        if not isinstance(data["controls"], dict) or not data["controls"]:
            raise ValueError("exact inputs required")
        return data
    row = next((r for r in catalog["families"] if r["key"] == args.family), None)
    if not row or len(args.set) > len(row["controls"]):
        raise ValueError("unknown family or too many controls")
    values = {c["key"]: c["initial"] for c in row["controls"]}
    changed = set()
    for field in args.set:
        name, _, raw = field.partition("=")
        if name not in values or name in changed or not re.fullmatch(r"-?[0-9]{1,5}", raw):
            raise ValueError("invalid control")
        values[name] = int(raw)
        changed.add(name)
    return {"family": args.family, "variant": 1 if args.variant is None else args.variant, "controls": values}


def publish_archive(target: Path, payload: bytes) -> None:
    """Publish only a fully written regular file, with no overwrite window."""
    if target.suffix.lower() != ".zip" or not 0 < len(payload) <= 512 * 1024:
        raise ValueError("invalid archive or extension")
    _publish_bytes(target, payload)


def _publish_bytes(target: Path, payload: bytes) -> None:
    """Commit a validated design or archive without replacing a prior export."""
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".jeeves-", delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            stream.close()
            temp.unlink(missing_ok=True)
            raise
    # Windows rename fails if the destination exists and also works on exFAT.
    # POSIX rename would overwrite it, so publish with an exclusive hard link.
    try:
        if os.name == "nt":
            os.rename(temp, target)
            return
        os.link(temp, target)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise
    temp.unlink(missing_ok=True)


def checked_export(selected: dict, genre: str, preview: dict) -> tuple[bytes, dict]:
    """Require CLI and desktop builds to match the same reviewed Jeeves selection."""
    from skeleton.forge.mechanic_game import build_mechanic_game

    game = build_mechanic_game(**selected, genre=genre)
    payload = base64.b64decode(game["archive_base64"], validate=True)
    if (len(payload) != game["bytes"] or hashlib.sha256(payload).hexdigest() != game["archive_sha256"]
            or selected != game["input"] or game["genre"] != genre or game["preview"] != preview):
        raise RuntimeError("inconsistent export")
    return payload, game


def run_mechanic(args) -> int:
    from skeleton.jeeves.ecosystem.mechanics import mechanic_catalog, mechanic_preview

    try:
        catalog = mechanic_catalog()
        if args.list:
            if args.variant is not None or args.out is not None or args.set:
                raise ValueError("catalog only")
            rows = [r for r in catalog["families"] if not args.family or r["key"] == args.family]
            if not rows:
                raise ValueError("family")
            if args.as_json:
                print(json.dumps({**catalog, "families": rows}, sort_keys=True))
            else:
                for row in rows:
                    print(f"{row['key']}  {row['title']}  1–{row['count']}")
                    for c in row["controls"]:
                        print(f"  {c['key']}={c['initial']}  {c['label']}  [{c['min']}, {c['max']}]")
            return 0
        if args.out is not None and args.out.suffix.lower() != ".zip":
            raise ValueError("expected a ZIP destination")
        selected = _selection(args, catalog)
        preview = mechanic_preview(**selected)
        result = {"input": selected, "preview": preview}
        if args.out is not None:
            payload, game = checked_export(selected, args.genre, preview)
            publish_archive(args.out, payload)
            result.update({k: game[k] for k in ("bytes", "archive_sha256", "effect", "genre")})
        if args.as_json:
            print(json.dumps(result, ensure_ascii=False, sort_keys=True, allow_nan=False))
        else:
            print(preview["note"])
            if args.out is not None:
                print("Extract the ZIP, import project.godot in Godot 4 and press F5.")
                print(result["effect"])
                print("SHA-256", result["archive_sha256"])
        return 0
    except FileExistsError:
        message = "Destination exists. Choose a new ZIP name."
    except OSError:
        message = "Cannot save here. Choose a writable local folder supporting hard links."
    except (ImportError, RuntimeError, AttributeError, LookupError):
        message = "Check the installed Forge templates and Jeeves rules."
    except (TypeError, ValueError, RecursionError):
        message = "Check the selected rule, genre, settings and ZIP suffix. Use --list for valid ranges."
    print(json.dumps({"error": message}) if args.as_json else message, file=sys.stderr)
    return 2
