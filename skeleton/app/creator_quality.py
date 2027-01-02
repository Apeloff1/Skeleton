"""Rebuild and inspect a Signal Deep project with Jeeves' read-only studio tools."""
from __future__ import annotations

from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
import sqlite3
import sys
from zipfile import ZipFile


# Each profile extends the preceding one. Never infer an authorization from an
# evidence file or silently downgrade the requested scope when data is missing.
_SUITES = {
    "deep": ("game.quality", "repair.plan", "challenge", "actions"),
    "frontier": ("game.quality.frontier", "work", "challenge", "tasks"),
    "complete": ("game.studio.quality", "work", "dragon", "work_items"),
    "advanced": ("game.studio.advanced", "work", "dragon", "items"),
    "expanded": ("game.studio.expanded", "work", "challenge", "items"),
}
_OBSERVATIONS = ("frames", "sources", "screens", "profiles", "envelopes")
_ADVICE = {
    "performance": "Collect frame times and draw counts during a real playthrough.",
    "rights": "Have a human reviewer check each source and record its provenance.",
    "accessibility": "Check focus, labels, subtitles and contrast on the actual screens.",
    "controls": "Exercise every binding on both keyboard and gamepad.",
    "resources": "Measure loading and memory against the target device budget.",
}


class _ReviewError(ValueError):
    """Actionable message generated locally without including untrusted input."""


def _observations(path, digest):
    from skeleton.app.creator_design import _read
    from skeleton.jeeves.agent.types import json_safe

    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("duplicate observation key")
        return result

    raw = _read(path, ".json", 256 * 1024)
    obj = json_safe(json.loads(raw.decode("utf-8"), object_pairs_hook=unique))
    json.dumps(obj, ensure_ascii=False, allow_nan=False).encode()
    if (type(obj) is not dict or obj.pop("source_sha256", None) != digest or not obj
            or set(obj) - {*_OBSERVATIONS, "frontier", "studio"}):
        raise _ReviewError("Use the exact source_sha256 from this build and only supported evidence sections.")
    return obj


def _build(fields, moves):
    from skeleton.app import jeeves_expedition_run as run, jeeves_studio_tools as tools

    game = run.from_fields(fields)
    blob = tools._archive(game, native=True, moves=moves)
    with ZipFile(BytesIO(blob)) as archive:
        files = {key: archive.read(key) for key in archive.namelist()}
    return game, files, {
        "source_sha256": sha256(blob).hexdigest(),
        "files": {key: sha256(data).hexdigest() for key, data in files.items()},
    }


def _candidate(project):
    from skeleton.app import creator_design, jeeves_expedition_run as run, jeeves_studio_tools as tools
    from skeleton.app.creator_desktop import JEEVES, MAX_ZIP
    from skeleton.game.production_quality import _digest

    if project is None:
        fields = {k: str(v) for k, v in tools._DEFAULTS.items()}
        moves = ""
    elif project.suffix.lower() == ".zip":
        raw = creator_design._read(project, ".zip", MAX_ZIP)
        _, fields, _, moves = creator_design._rebuild(raw, expected=JEEVES)
    else:
        mode, fields, moves = creator_design.load_project(project)
        if mode != JEEVES:
            raise ValueError("choose a Jeeves Expedition project")
    game, files, build = _build(fields, moves)
    _, _, repeat = _build(fields, moves)
    digest = build["source_sha256"]
    # Follow the actual Godot resources from the regenerated package, never
    # opening arbitrary filenames from an archive or trusting an old manifest.
    package = []
    for key in ("project.godot", "main.tscn", "main.gd", "expedition.json", "run.json"):
        imports = re.findall(r'"res://([^"]+)"', files[key].decode())
        package.append(dict(id=key, imports=imports, sha256=build["files"][key]))

    nodes, edges, stages, scenes = [], [], [], []
    width, height = game["width"], game["height"]
    start = f"room1.{game['rooms'][0]['start']}"
    victory = start
    for n, room in enumerate(game["rooms"], 1):
        stage = f"room{n}"
        prior = [f"room{n-1}"] if n > 1 else []
        stages.append(dict(id=stage, requires=prior))
        scenes.append(dict(id=stage, name=room["name"], prerequisites=prior))
        entry = f"{stage}.{room['start']}"
        if n > 1:
            edges.append({"from": victory, "to": entry})
        victory = f"{stage}.{room['exit']}"
        for cell, tile in enumerate(room["tiles"]):
            if tile != 1:
                node = f"{stage}.{cell}"
                nodes.append(dict(id=node))
                if node != victory:
                    edges.extend({"from": node, "to": f"{stage}.{other}"}
                                 for other in tools._neighbours(cell, width, height)
                                 if room["tiles"][other] != 1)

    # The built-in solution is exercise data. Keep the player's saved run
    # separate and never count a generated replay as device or user evidence.
    route = "".join(room["route"] for room in game["rooms"])
    replay = run.verify(game, route)
    won = replay["ending"] == "Extracted" and replay["rooms_cleared"] == len(stages)
    event = dict(sequence=1, previous=digest, state_sha256=_digest(replay), moves=route)
    event["receipt"] = _digest(event)
    played = dict(ending="extract", completed=[s["id"] for s in stages], won=won)
    proof = dict(goal="extract", source_sha256=digest, artifact_sha256=event["receipt"], observed=won)
    bundle = {
        "source_sha256": digest,
        "world": dict(nodes=nodes, edges=edges, start=start, victory=victory),
        "story": dict(scenes=scenes, cast=[]),
        "assets": [dict(path=name, sha256=h, bytes=len(files[name])) for name, h in build["files"].items()],
        "builds": [build, repeat],
        "design": dict(source_sha256=digest, goals=[dict(id="extract", mandatory=True)], proofs=[proof]),
        "campaign": dict(stages=stages, endings=[dict(id="extract", requires=[stages[-1]["id"]])],
                         playthroughs=[played]),
        "session": dict(genesis=digest, head=event["receipt"], events=[event]),
        "package": dict(entry="project.godot", files=package),
        **{key: [] for key in _OBSERVATIONS},
    }
    return bundle, dict(rooms=len(stages), solution_moves=len(route), saved_moves=len(moves),
                        extracted=won, score=replay["score"], traversable_cells=len(nodes))


def _handlers(suite, sources, store):
    from skeleton.jeeves.game_production_quality_tools import (
        frontier_quality_studio_handlers, game_quality_studio_handlers,
    )

    if suite == "deep":
        return game_quality_studio_handlers(sources, store=store)
    if suite == "frontier":
        return frontier_quality_studio_handlers(sources, store=store, reviewer_id="local-inspect")
    if suite == "complete":
        from skeleton.jeeves.game_complete_studio_quality_tools import complete_studio_quality_handlers as make
    elif suite == "advanced":
        from skeleton.jeeves.game_advanced_studio_quality_tools import advanced_studio_quality_handlers as make
    else:
        from skeleton.jeeves.game_expanded_studio_quality_tools import expanded_studio_quality_handlers as make
    return make(sources, store=store, operator_id="local-inspect")


def _check_dragon(results, digest, expected):
    rules = {
        "deep": (13, "attacks", "summary_tamper_rejected", "all_challenges_rejected"),
        "frontier": (7, "attacks", "forgery_rejected"),
        "complete": (7, "mutations_rejected", "summary_forgery_rejected", "report_forgery_rejected"),
        "advanced": (7, "attacks", "summary_forgery_rejected", "independent_forgery_rejected"),
        "expanded": (50, "probes", "summary_forgery_rejected", "source_forgery_rejected"),
    }
    total = 0
    for suite, check in results.items():
        count, key, *flags = rules[suite]
        rows = check.get(key)
        if (check.get("source_sha256") != digest or any(check.get(k) is not True for k in flags)
                or type(rows) is not list or len(rows) != count
                or any(type(r) is not dict or r.get("rejected") is not True for r in rows)):
            raise _ReviewError("Dragon could not verify every planned rejection for this source.")
        labels = {row.get("attack") or row.get("gate") for row in rows}
        if len(labels) != count or not all(labels):
            raise _ReviewError("Dragon returned duplicate or missing probe names.")
        total += count
    if total != expected:
        raise _ReviewError("Dragon did not cover the requested suite.")
    return dict(rejected_count=total, checks=results)


def review(project=None, *, authorized: bool, suite="deep", evidence=None, challenge=False, limit=16):
    """Inspect one regenerated build. Only fixed read operations receive a matching grant."""
    if authorized is not True:
        raise PermissionError("confirm local operator access")
    if (type(suite) is not str or suite not in _SUITES or type(limit) is not int
            or not 1 <= limit <= 64 or type(challenge) is not bool):
        raise _ReviewError("Choose a known suite and a suggestion limit from 1 to 64.")
    if any(path is not None and not isinstance(path, Path) for path in (project, evidence)):
        raise _ReviewError("Choose a local project or evidence file.")
    if evidence is None and suite != "deep":
        raise _ReviewError("Start with --suite deep for the source digest. Additional suites require --evidence.")
    from skeleton.game.production_history import QualityHistoryStore
    from skeleton.jeeves.agent.tools import ToolExecutionContext, ToolExecutor, ToolGrant, ToolRegistry
    from skeleton.jeeves.agent.types import ToolCall, stable_fingerprint
    from skeleton.jeeves.game_studio_tools import StudioCommand, register_studio_tools

    bundle, simulation = _candidate(project)
    digest = bundle["source_sha256"]
    extra = _observations(evidence, digest) if evidence is not None else {}
    bundle.update(extra)
    prefix, work, _, item_key = _SUITES[suite]
    audit_cmd = StudioCommand(f"{prefix}.audit", digest, {})
    work_cmd = StudioCommand(f"{prefix}.{work}", digest, {"limit": limit} if work == "work" else {})
    commands = [audit_cmd, work_cmd]
    # Each Dragon owner challenges only the gates added by its own suite.
    probes = {}
    if challenge:
        for name, (root, _, probe, _) in _SUITES.items():
            probes[name] = StudioCommand(f"{root}.{probe}", digest, {})
            if name == suite:
                break
        commands.extend(probes.values())
    context = ToolExecutionContext(digest, "local-inspect", digest)
    registry = ToolRegistry()
    executor = ToolExecutor(registry, max_workers=1)
    receipts = []

    def inspect(command):
        arguments = dict(operation=command.operation, project_id=digest, payload=dict(command.payload))
        grant = ToolGrant("studio_inspect", argument_fingerprint=stable_fingerprint(arguments))
        call = ToolCall(command.digest, "studio_inspect", arguments)
        observed = executor.execute(call, context, grants=[grant])
        if not observed.ok:
            raise _ReviewError(f"Could not complete {command.operation}. Check all sections for the selected suite.")
        receipt = dict(observed.payload)
        result = receipt.pop("result")
        receipts.append(receipt)
        return result

    with QualityHistoryStore(Path(":memory:")) as store:
        handlers = {}
        for name in probes or [suite]:
            handlers.update(_handlers(name, {digest: (digest, lambda: bundle)}, store))
        register_studio_tools(
            registry, handlers={c.operation: handlers[c.operation] for c in commands if not c.mutates},
            authorize=lambda c, ctx: ctx is context and c in commands and not c.mutates,
        )
        audit = inspect(audit_cmd)
        queue = inspect(work_cmd)[item_key]
        dragon = None
        if challenge and audit["candidate_passed"]:
            checks = {name: inspect(cmd) for name, cmd in probes.items()}
            dragon = _check_dragon(checks, digest, len(audit["gates"]))

    tasks = [dict(gate=t["gate"], code=t["code"], subject=t["subject"],
                  owner=t.get("owner") or t["responsible_owner"],
                  advice=_ADVICE.get(t["gate"], "Review the finding with the source owner and rerun the audit."))
             for t in queue[:limit]]
    return dict(schema="skeleton.creator.quality_lab.v1", suite=suite, source_sha256=digest,
                simulation=simulation, supplied_observations=sorted(extra), observations_authenticated=False,
                gates={g["name"]: g["passed"] for g in audit["gates"]}, candidate_passed=audit["candidate_passed"],
                findings_count=len(audit["findings"]), tasks=tasks, challenge_requested=challenge, dragon=dragon,
                receipts=receipts, release_certified=False, native_executed=False, edits=0)


def add_parser(sub):
    p = sub.add_parser("quality-lab", allow_abbrev=False,
                       help="rebuild and audit a Jeeves Expedition offline",
                       description="Inspect a Signal Deep design JSON, saved run JSON or Godot ZIP. "
                                   "Omit the file to inspect the default game. No edits or approvals.")
    p.add_argument("project", nargs="?", type=Path)
    p.add_argument("--trusted-local-operator", action="store_true")
    p.add_argument("--suite", choices=_SUITES, default="deep",
                   help="13, 20, 27, 34 or 84 checks. Beyond deep, include the matching evidence sections.")
    p.add_argument("--evidence", type=Path, help="local JSON up to 256 KiB with the reported source_sha256 and "
                   "one or more of frames, sources, screens, profiles, envelopes, frontier or studio")
    p.add_argument("--limit", type=int, default=16, help="show 1 to 64 repair suggestions")
    p.add_argument("--challenge", action="store_true", help="run Dragon verifier checks on a clean candidate")
    p.add_argument("--require-clean", action="store_true", help="exit 1 if any candidate checks fail")
    p.add_argument("--json", action="store_true", dest="as_json")


def run(args):
    try:
        result = review(args.project, authorized=args.trusted_local_operator, suite=args.suite,
                        evidence=args.evidence, challenge=args.challenge, limit=args.limit)
    except _ReviewError as exc:
        print(exc, file=sys.stderr)
        return 2
    except (ValueError, TypeError, OSError, ArithmeticError, RecursionError, sqlite3.Error, RuntimeError):
        print("Check the Jeeves project, source digest, suite, evidence sections and limit (1 to 64)."
              if args.trusted_local_operator else "Confirm local access with --trusted-local-operator.",
              file=sys.stderr)
        return 2
    if args.as_json:
        print(json.dumps(result, allow_nan=False, sort_keys=True))
    else:
        gates, sim = result["gates"], result["simulation"]
        print(f"Signal Deep   /   {result['suite']}   /   {sum(gates.values())} of {len(gates)} checks passed")
        print(f"Source SHA-256   {result['source_sha256']}")
        print(f"Simulated {sim['solution_moves']} moves across {sim['rooms']} rooms. "
              f"Found {result['findings_count']} issues.")
        for item in result["tasks"]:
            subject = json.dumps(item["subject"][:100], ensure_ascii=True)
            print(f"  {item['gate']} / {item['code']} / {subject}   {item['advice']} ({item['owner']})")
        if args.challenge:
            print(f"Dragon rejected {result['dragon']['rejected_count']} changes to copies of the evidence."
                  if result["dragon"] else "Dragon needs a clean candidate first.")
        print("External observations are unverified. Native gameplay and release approval remain separate.")
    return int((args.require_clean or args.challenge) and not result["candidate_passed"])
