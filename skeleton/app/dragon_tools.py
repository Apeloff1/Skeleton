"""Local Dragon design review, offline Canvas projects and playtest iteration.

    python -m skeleton app dragon-game --original --trusted-local-operator --json
    python -m skeleton app dragon-game --database library.sqlite --owner alice \
        --query movement --trusted-local-operator

Repeat the same options with --accept-plan DIGEST --out new.zip after review.
The operator controls the local database. This command never grants review
permissions, promotes a source, trains, signs or publishes a release.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import replace
from hashlib import sha256
import json
import os
import stat
from pathlib import Path
import re
import sqlite3
import sys
from time import time


def add_dragon_parser(sub) -> None:
    parser = sub.add_parser(
        "dragon-game", allow_abbrev=False,
        help="preview and export an offline game with a level editor and playtest feedback",
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--original", action="store_true", help="use only the built-in original templates")
    source.add_argument("--database", type=Path, help="existing trusted local Dragon delivery library")
    parser.add_argument("--owner", help="library owner identifier")
    parser.add_argument("--query", help="find current Wiki and Hoag approved mechanics")
    parser.add_argument("--trusted-local-operator", action="store_true",
                        help="acknowledge local operator access to this project and its inputs")
    parser.add_argument("--title", default="Dragon Paths")
    parser.add_argument("--genre", choices=("platformer", "action", "exploration"), default="platformer")
    parser.add_argument("--theme", default="fantasy",
                        choices=("fantasy", "cyber", "desert", "ice", "forest", "space"))
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--rooms", type=int, help="2–20 connected exploration rooms (default 8)")
    parser.add_argument("--pickups", default=8, type=int, help="0–40 tokens")
    parser.add_argument("--enemies", default=3, type=int, help="0–12 opponents")
    parser.add_argument("--map", type=Path, dest="level_map", metavar="game-level.json",
                        help="apply tile changes exported from this exact Dragon template")
    parser.add_argument("--feedback", type=Path, help="tune this level with its local T-key playtest log")
    parser.add_argument("--accept-plan", metavar="DIGEST", help="confirm the exact preview digest")
    parser.add_argument("--out", type=Path, help="new ZIP destination, only with --accept-plan")
    parser.add_argument("--json", action="store_true", dest="as_json")


class _InputError(ValueError):
    """Message safe to print without disclosing paths or library contents."""


def _validate(args):
    if not args.trusted_local_operator:
        raise _InputError("Local access requires --trusted-local-operator.")
    if args.original and (args.owner is not None or args.query is not None):
        raise _InputError("Use --database with --owner and --query to request reviewed guidance.")
    if not args.original and not (args.owner and args.query):
        raise _InputError("The Dragon library requires both --owner and --query.")
    if (args.out is None) != (args.accept_plan is None) or (
        args.out is not None and (args.out.suffix.lower() != ".zip"
                                  or not re.fullmatch("[0-9a-f]{64}", args.accept_plan))
    ):
        raise _InputError("Preview first, then supply --accept-plan DIGEST and --out NEW.zip together.")
    if not re.fullmatch(r"[\w][\w .,'!()-]{0,63}", args.title) or args.title != args.title.strip():
        raise _InputError("Use a short plain game title of up to 64 characters.")
    if not 0 <= args.seed < 2**32 or not 0 <= args.pickups <= 40 or not 0 <= args.enemies <= 12:
        raise _InputError("Choose a 32-bit unsigned seed, 0–40 pickups and 0–12 enemies.")
    if args.rooms is not None and (args.genre != "exploration" or not 2 <= args.rooms <= 20):
        raise _InputError("Use --rooms 2 to 20 with --genre exploration.")


def _guidance(args):
    """Read a single library snapshot and rank only approved design guidance."""
    if args.original:
        return None
    from skeleton.ai.game_builder.contracts import canonical_digest
    from skeleton.ai.game_builder.dragon_almanacs import DragonAlmanacs
    from skeleton.ai.game_builder.dragon_delivery import DragonDelivery
    from skeleton.ai.game_builder.reviewed_knowledge import ReviewedKnowledgeStore
    from skeleton.ai.webcrawler.dragon_knowledge_graph import DragonKnowledgeGraph, KnowledgeConcept
    from skeleton.ai.webcrawler.dragon_knowledge_retrieval import retrieve_knowledge

    with ReviewedKnowledgeStore(args.database, read_only=True, existing_only=True) as library:
        delivery = DragonDelivery(DragonAlmanacs(library))
        library.db.execute("BEGIN")
        found = delivery.search(args.owner, args.query, now=int(time()),
                                authorized=args.trusted_local_operator, limit=32)
    if any(row["stance"] == "challenges" for row in found["items"]):
        raise _InputError("A matching source challenges this design. Resolve the disagreement before building.")
    # IDs cannot bias ranking toward a source's name. No statement or quote
    # is interpolated into a project, printed to the console or written to disk.
    refs = {}
    with closing(sqlite3.connect(":memory:")) as db:
        graph = DragonKnowledgeGraph(db)
        for row in found["items"]:
            if row["approval"] != "wiki_hoag_approved" or row["stance"] != "supports":
                continue
            key = canonical_digest([row["source_id"], row["revision_digest"], row["note_id"]])
            refs[key] = row
            graph.put_concept(args.owner, KnowledgeConcept(
                key, row["mechanic"].replace("_", " "), row["statement"][:2000],
            ), authorized=args.trusted_local_operator)
        ranked = retrieve_knowledge(graph, args.owner, args.query.replace("_", " "),
                                    authorized=args.trusted_local_operator, limit=32, max_scan=32)
    groups = {refs[hit.concept_id]["dependence_group"] for hit in ranked.hits}
    if len(groups) < 2:
        raise _InputError("Use a query with two independent, current Wiki and Hoag approved supporting groups.")
    citations = []
    for hit in ranked.hits:
        row = refs[hit.concept_id]
        ref = {k: row[k] for k in ("source_id", "revision_digest", "note_id", "mechanic",
                                     "review_digest", "approval_evidence_digest", "expires_at")}
        citations.append({**ref, "score": hit.score, "matched_terms": hit.matched_terms})
    return {"scope_digest": canonical_digest([args.owner, args.query, found["knowledge_root"]]),
            "ranking_digest": ranked.retrieval_fingerprint, "independent_groups": len(groups),
            "references": citations, "expires_at": min(r["expires_at"] for r in citations)}


def _level(args, guidance):
    from skeleton.ai.game_builder.contracts import canonical_digest
    from skeleton.ai.webcrawler.game_knowledge_design import (
        populate_game_level, propose_game_blueprint, resolve_mechanic_dependencies,
    )
    from skeleton.ai.webcrawler.game_knowledge_index import GameKnowledgeIndex
    from skeleton.ai.webcrawler.game_scale_world import generate_world_region, world_region_to_blueprint

    if args.genre == "exploration":
        region = generate_world_region(args.title, rooms=args.rooms or 8, seed=args.seed)
        return world_region_to_blueprint(region, title=args.title, seed=args.seed,
                                         pickups=args.pickups, enemies=args.enemies), None
    with closing(sqlite3.connect(":memory:")) as db:
        base = propose_game_blueprint(
            GameKnowledgeIndex(db), title=args.title, genre=args.genre, seed=args.seed,
            width=max(40, args.pickups + args.enemies + 6),
        )
    # Only these built-in controls are executable. Numeric values and free
    # text from sources are never interpreted as physics, markup or scripts.
    controls = {"movement": "dash", "dash": "dash", "jump": "double_jump",
                "double_jump": "double_jump", "platforming": "double_jump"}
    extra = None
    if guidance:
        extra = next((controls[r["mechanic"]] for r in guidance["references"]
                      if r["mechanic"] in controls), None)
    if extra:
        mechanics = resolve_mechanic_dependencies((*base.mechanics, extra))
        base = replace(base, mechanics=mechanics, fingerprint=canonical_digest([base.fingerprint, mechanics]))
    return populate_game_level(base, pickups=args.pickups, enemies=args.enemies), extra


def _import_map(level, path):
    from skeleton.ai.webcrawler.game_scale_studio import MAP_LIMIT, apply_studio_map

    def snapshot(info):
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns

    try:
        before = path.lstat()
        if (not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= MAP_LIMIT
                or getattr(before, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError("invalid map file")
        flags = (os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
                 | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(os.open(path, flags), "rb") as stream:
            opened = os.fstat(stream.fileno())
            if not stat.S_ISREG(opened.st_mode) or snapshot(before) != snapshot(opened):
                raise ValueError("map changed")
            payload = stream.read(MAP_LIMIT + 1)
            if (len(payload) != before.st_size or snapshot(os.fstat(stream.fileno())) != snapshot(before)
                    or snapshot(path.lstat()) != snapshot(before)):
                raise ValueError("map changed")
        edited = apply_studio_map(level, payload)
    except (ValueError, OSError) as exc:
        raise _InputError("Use an unmodified editor export from this template with reachable objectives.") from exc
    return edited, {"source_blueprint": level.fingerprint, "sha256": sha256(payload).hexdigest(),
                    "changed_tiles": sum(a != b for a, b in zip("".join(level.grid), "".join(edited.grid)))}


def _tune(level, path):
    from skeleton.ai.webcrawler.game_scale_feedback import (
        analyze_player_feedback, decode_play_sessions, tune_game_from_feedback,
    )
    if path.is_symlink() or not path.is_file():
        raise _InputError("Choose a local gameplay-feedback.json file.")
    with path.open("rb") as stream:
        source, events = decode_play_sessions(stream.read(3_000_001))
    if not events or events[0].event != "spawn" or source != level.fingerprint:
        raise _InputError("Use a playtest log from this exact starting level.")
    report = analyze_player_feedback(source, events)
    tuning = tune_game_from_feedback(level, report)
    return tuning.new_blueprint, {
        "playtest_digest": report.fingerprint, "completion_rate": report.completion_rate,
        "changes": tuning.changes, "events": len(events),
    }


def _build(args):
    from skeleton.ai.game_builder.contracts import canonical_digest
    from skeleton.ai.webcrawler.game_scale_integration import build_enhanced_game

    _validate(args)
    guidance = _guidance(args)
    level, control = _level(args, guidance)
    source = level.fingerprint
    edited = None
    if getattr(args, "level_map", None) is not None:
        level, edited = _import_map(level, args.level_map)
    pickups = sum(row.count("C") for row in level.grid) if edited else args.pickups
    enemies = sum(row.count("E") for row in level.grid) if edited else args.enemies
    feedback = None
    if args.feedback:
        level, feedback = _tune(level, args.feedback)
    game = build_enhanced_game(level, theme=args.theme, source_blueprint=source, include_godot=True)
    if (game.balancing.missing_reachability or game.balancing.route_tiles < 2
            or game.balancing.collectibles != pickups
            or sum(row.count("E") for row in level.grid) != enemies
            or sha256(game.archive).hexdigest() != game.fingerprint):
        raise _InputError("The generated map failed verification. Choose another seed.")
    plan = {
        "schema": "skeleton.app.dragon_game.v1", "title": level.title, "genre": level.genre,
        "seed": level.seed, "theme": args.theme, "blueprint": level.fingerprint,
        "rooms": (args.rooms or 8) if args.genre == "exploration" else None,
        "map": edited, "godot_project": "godot/project.godot",
        "pickups": pickups, "enemies": enemies, "route_tiles": game.balancing.route_tiles,
        "estimated_seconds": game.balancing.estimated_seconds, "recommendations": game.balancing.recommendations,
        "guidance": guidance, "suggested_control": control, "feedback": feedback,
        "archive_sha256": game.fingerprint, "bytes": len(game.archive),
        "release_authorized": False, "training_authorized": False,
    }
    digest = canonical_digest(plan)
    if args.out is not None:
        from skeleton.app.mechanic_build import publish_archive

        if args.accept_plan != digest:
            raise _InputError("The preview differs. Review the current plan before accepting it.")
        if guidance and (_guidance(args) != guidance or int(time()) >= guidance["expires_at"]):
            raise _InputError("The evidence changed. Review a new plan.")
        publish_archive(args.out, game.archive)
    return {**plan, "plan_digest": digest, "exported": args.out is not None}


def run_dragon(args) -> int:
    try:
        result = _build(args)
    except _InputError as error:
        message = str(error)
    except FileExistsError:
        message = "Destination exists. Choose a new ZIP name."
    except sqlite3.Error:
        message = "Check the existing Dragon delivery database and its reviewed evidence."
    except OSError:
        message = "Check local file access and choose a writable folder supporting hard links."
    except (ValueError, RuntimeError, LookupError, TypeError, OverflowError, AttributeError):
        message = "Check your Dragon delivery library, gameplay log and level options."
    else:
        if args.as_json:
            print(json.dumps(result, sort_keys=True, allow_nan=False))
        else:
            print(result["title"], result["genre"], result["theme"], "seed", result["seed"])
            print("Route tiles", result["route_tiles"], "  Estimated seconds", result["estimated_seconds"])
            if result["guidance"]:
                for ref in result["guidance"]["references"]:
                    print(ref["mechanic"], ref["source_id"], ref["note_id"], "score", ref["score"])
                print("Suggested control", result["suggested_control"] or "none, guidance only")
            if result["map"]:
                print("Edited tiles", result["map"]["changed_tiles"], "Map SHA-256", result["map"]["sha256"])
            print("Pickups", result["pickups"], "Enemies", result["enemies"])
            if result["feedback"]:
                print("Playtest adjustments", ", ".join(result["feedback"]["changes"]) or "none")
            if result["exported"]:
                print("Extract the ZIP. Open index.html to play or studio.html to edit. Press T to save a playtest.")
                print("Open godot/project.godot in Godot 4 to edit the native project.")
                print("SHA-256", result["archive_sha256"])
            else:
                print("After review, repeat with --accept-plan", result["plan_digest"], "--out NEW.zip")
        return 0
    print(json.dumps({"error": message}) if args.as_json else message, file=sys.stderr)
    return 2
