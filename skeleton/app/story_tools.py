"""Package original studio stories and verifiable local playthroughs for offline use."""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
from html import escape
from io import BytesIO
from itertools import product
import json
from pathlib import Path
import sys
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED


def add_story_parser(sub) -> None:
    parser = sub.add_parser("story", allow_abbrev=False,
                            help="browse local studio stories or export a playable offline ZIP")
    parser.add_argument("project", nargs="?", help="installed project ID from --list")
    parser.add_argument("--list", action="store_true", help="browse installed projects")
    parser.add_argument("--genre", help="filter --list by exact genre")
    parser.add_argument("--biome", help="filter --list by exact biome")
    parser.add_argument("--campaign", action="store_true",
                        help="also create an independent challenge with one ending per route")
    parser.add_argument("--maze", action="store_true",
                        help="also build an independent collectible maze from the project intent")
    parser.add_argument("--out", type=Path, help="new .zip file to create")
    parser.add_argument("--trusted-local-operator", action="store_true",
                        help="acknowledge local compilation of this installed project")
    parser.add_argument("--json", action="store_true", dest="as_json")


def _json(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _campaign(source: dict, files: dict[str, bytes]) -> dict:
    """Create a separate route challenge. Never relabel the original endings as verified."""
    from skeleton.ai.game_builder.studio_ecosystem_quest import start_quest
    from skeleton.ai.game_builder.studio_ecosystem_story_html import render_story_html
    from skeleton.ai.game_builder.studio_quest_readiness import (
        compile_quest_readiness, render_quest_readiness_html,
    )

    documents = deepcopy(source)
    quest = documents["quest"]
    stages = quest.get("stage_graph") or quest["stages"]
    # Bound the cartesian product before enumeration. Do not erase authored choice effects.
    if len(stages) != 3 or any(len(s["alternatives"]) != 2 or s.get("choice_effects") for s in stages):
        raise ValueError("campaign requires three binary stages")
    for stage in stages:
        stage["choice_effects"] = {
            text: [f"choice:{stage['id']}:path_{letter}"]
            for letter, text in zip("ab", stage["alternatives"], strict=True)
        }
    documents["narrative"]["endings"] = [
        {"id": "Route " + "".join(path).upper(),
         "requires": [f"choice:{stage['id']}:path_{letter}"
                      for stage, letter in zip(stages, path, strict=True)]}
        for path in product("ab", repeat=len(stages))
    ]
    session = start_quest(documents, authorized=True)
    proof = compile_quest_readiness(
        documents, {"max_states": 128, "max_depth": len(stages)}, authorized=True,
        expected_source_digest=session.source_digest, expected_initial_session_digest=session.digest,
    )
    if not proof["playable_handoff_allowed"] or len(proof["ending_coverage"]["witnesses"]) != 8:
        raise ValueError("unverified route")
    files["campaign.html"] = render_story_html(documents)
    files["routes.html"] = render_quest_readiness_html(documents, proof, authorized=True)
    files["campaign.json"] = _json(documents)
    files["routes.json"] = _json(proof)
    return {"source_digest": session.source_digest, "routes": 8, "derived": True}


def _index(title: str, premise: str, files: dict[str, bytes]) -> bytes:
    links = [
        ("walk.html", "Explore the map", "Use WASD, arrows or the on-screen controls. "
         "Talk to purple patrols, avoid red hazards and reach each gold marker."),
        ("story.html", "Play the story", "Preview choices, undo a decision or copy a checkpoint. "
         "Some story endings require conditions outside the playable scenes."),
        ("campaign.html", "Collect eight routes", "In this separate challenge each decision "
         "adds an A or B to your ending. Its checkpoints belong to this challenge alone."),
        ("maze.html", "Collect and escape", "Try the standalone maze built from this setting."),
        ("routes.html", "Read the route report", "Inspect the ending checks for the challenge."),
        ("rehearsal.html", "Rehearse the scenes", "Read cast cues, adjust scene timing and save your edits."),
        ("reading.md", "Read the story script", "The accompanying captions.vtt uses estimated reading times."),
    ]
    cards = "".join(
        f'<a href="{path}"><strong>{label}</strong>{description}</a>'
        for path, label, description in links if path in files
    )
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>{escape(title)}</title><style>
body{{max-width:58rem;padding:1rem;margin:auto;background:#0b1721;color:#f7f3e7;font:1.1rem/1.55 system-ui}}
img{{width:100%;max-height:17rem;object-fit:cover;border-radius:1rem}}
nav{{display:grid;gap:1rem;grid-template-columns:repeat(auto-fit,minmax(min(100%,21rem),1fr))}}
a{{display:block;color:#d8e8ef;text-decoration:none;border:2px solid #467174;
border-radius:.8rem;background:#142e38;padding:1rem}}
a:hover,a:focus-visible{{outline:3px solid #f4c26d}}
strong{{display:block;color:#f4c26d;font-size:1.25rem}}</style></head>
<body><main><img src="setting.svg" alt=""><h1>{escape(title)}</h1>
<p>{escape(premise)}</p><nav aria-label="Offline activities">{cards}</nav>
<p>Each activity starts a new session. Use Back to return here. Keep your own copy of any checkpoint before leaving.</p>
</main></body></html>""".encode("utf-8")


def _build(project: str, *, campaign: bool, maze: bool, authorized: bool) -> tuple[bytes, dict]:
    if authorized is not True:
        raise PermissionError("operator acknowledgement required")
    from skeleton.ai.game_builder.studio_ecosystem_autoplay import simulate_complete_walk
    from skeleton.ai.game_builder.studio_ecosystem_catalog import compile_preview, read_blueprint
    from skeleton.ai.game_builder.studio_ecosystem_encounters import replay_hazard_health
    from skeleton.ai.game_builder.studio_ecosystem_story_accessibility import compile_story_accessibility
    from skeleton.ai.game_builder.studio_ecosystem_story_html import render_story_html, story_source
    from skeleton.ai.game_builder.studio_ecosystem_vector_art import render_environment_svg
    from skeleton.ai.game_builder.studio_ecosystem_walkable import render_playable_world_html
    from skeleton.jeeves.studio_walk_tool import REQUEST_SCHEMA, execute_walk_tool

    documents = read_blueprint(project)
    source = story_source(documents)
    walk = simulate_complete_walk(documents, authorized=True)
    health = replay_hazard_health(documents, [tuple(e) for e in walk["actions"]], authorized=True)
    transcript = execute_walk_tool({
        "schema": REQUEST_SCHEMA, "project_id": project, "operation": "transcript",
        "events": walk["actions"],
    }, authorized=True)
    if (not walk["all_authored_stages_reached"] or health["character_defeated"]
            or health["walk_session_sha256"] != walk["walk_session_sha256"]
            or not transcript["replay_verified"]
            or transcript["source_digest"] != walk["source_digest"]
            or source["source_digest"] != walk["source_digest"]
            or transcript["detail"]["completed_scene_count"] != len(source["stages"])):
        raise ValueError("walk did not replay")
    files = {
        "blueprint.json": _json(documents),
        "story.html": render_story_html(documents),
        "walk.html": render_playable_world_html(documents),
        "setting.svg": render_environment_svg(documents),
        "playthrough.json": _json({"walk": walk, "health": health, "transcript": transcript}),
    }
    from skeleton.app.scene_editor import render_rehearsal
    files["rehearsal.html"], timetable = render_rehearsal(documents, authorized=authorized)
    files["rehearsal.json"] = _json(timetable)
    # The canon proof required for captions supports only goal/decision acts.
    if "goal" in documents["narrative"]["plot_beats"][0]:
        captions = compile_story_accessibility(documents, authorized=True)
        files["reading.md"] = captions["markdown"].encode("utf-8")
        files["captions.vtt"] = captions["webvtt"].encode("utf-8")
    challenge = _campaign(documents, files) if campaign else None
    if maze:
        preview = compile_preview(project, authorized=True)
        receipt = preview.receipt()
        files["maze.html"] = preview.playable.html.encode("utf-8")
        if receipt["html_sha256"] != sha256(files["maze.html"]).hexdigest():
            raise ValueError("maze digest mismatch")
        files["maze.json"] = _json(receipt)
    title = documents["intent"]["title"]
    files["index.html"] = _index(title, source["premise"], files)
    report = {
        "schema": "skeleton.app.offline_story.v1", "project_id": project, "title": title,
        "source_digest": source["source_digest"], "stages": len(source["stages"]),
        "walk_moves": walk["movement_steps"], "reading_edition": "reading.md" in files,
        "campaign": challenge, "maze": maze, "release_certified": False,
        "files": {name: sha256(data).hexdigest() for name, data in files.items()},
    }
    files["manifest.json"] = _json(report)
    if sum(map(len, files.values())) > 1024 * 1024:
        raise ValueError("offline story exceeds size budget")
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        for name, data in sorted(files.items()):
            info = ZipInfo(name)
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, data, compress_type=ZIP_DEFLATED)
    return buffer.getvalue(), report


def run_story(args) -> int:
    from skeleton.ai.game_builder.studio_ecosystem_catalog import list_blueprints
    from skeleton.app.mechanic_build import publish_archive

    try:
        if args.list:
            if args.project is not None or args.out or args.campaign or args.maze:
                raise ValueError("catalog only")
            rows = list_blueprints(genre=args.genre, biome=args.biome)
            if args.as_json:
                print(json.dumps({"count": len(rows), "projects": rows}, sort_keys=True))
            elif not rows:
                print("No matching projects.")
            else:
                for row in rows:
                    print(row["id"], row["genre"], row["biome"])
            return 0
        if not args.trusted_local_operator:
            raise PermissionError("operator")
        if (not args.project or not args.out or args.out.suffix.lower() != ".zip"
                or args.genre is not None or args.biome is not None):
            raise ValueError("project and destination required")
        payload, report = _build(args.project, campaign=args.campaign, maze=args.maze,
                                 authorized=args.trusted_local_operator)
        publish_archive(args.out, payload)
        digest = sha256(payload).hexdigest()
        if args.as_json:
            print(json.dumps({**report, "bytes": len(payload), "archive_sha256": digest}, sort_keys=True))
        else:
            print(report["title"])
            print("Extract the ZIP and open index.html in a browser.")
            print("SHA-256", digest)
        return 0
    except FileExistsError:
        message = "Destination exists. Choose a new ZIP name."
    except PermissionError:
        message = "Export requires --trusted-local-operator and a writable local folder."
    except OSError:
        message = "Choose a writable folder supporting hard links."
    except (LookupError, TypeError, ValueError, RuntimeError, ImportError, RecursionError):
        message = "Cannot verify this story. Use --list for installed projects and --out for a new ZIP."
    print(json.dumps({"error": message}) if args.as_json else message, file=sys.stderr)
    return 2
