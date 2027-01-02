"""Play a Sky Atlas world locally through the exact-command Jeeves Studio host."""
from __future__ import annotations

from argparse import Namespace
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys
from tempfile import TemporaryDirectory

_REPORTS = {"preview": "preview", "qa": "qa", "review": "release.inspect"}
_MOVES = ("travel", "rest", "interact", "look", "choose")
_SCHEMA = "skeleton.creator.frontier_voyage.v1"


def add_parser(sub):
    cli = sub.add_parser(
        "frontier-voyage", allow_abbrev=False,
        help="play, save and review a Sky Atlas expedition",
        description="Start a story or scout the route. Each action saves automatically. "
                    "Resume to see available moves and the generation needed for the next turn.",
        epilog="Example commands include preview, start voyage --trusted-local-operator, "
               "and travel voyage launch_updraft --generation 1 --trusted-local-operator. "
               "Use play voyage --trusted-local-operator for a numbered menu. Other commands accept --json.",
    )
    commands = cli.add_subparsers(dest="action", required=True)
    for name, help_text in {
        "preview": "simulate a winning route from the harbor",
        "qa": "exercise seven weather and player scenarios",
        "review": "inspect release blockers and gameplay checks",
        "start": "create a private save directory",
        "resume": "replay a saved voyage and show available choices",
        "play": "continue a saved voyage with a numbered menu",
        "travel": "take a connected route",
        "rest": "recover stamina at a rest site",
        "interact": "visit a landmark or collect an item",
        "look": "inspect the current location in game time",
        "choose": "pick an offered line of dialogue",
        "ending": "reveal the story ending earned by a winning voyage",
        "export": "save the playable Godot route map in a new subfolder, without journal or story",
    }.items():
        parser = commands.add_parser(name, allow_abbrev=False, help=help_text)
        if name not in _REPORTS:
            parser.add_argument("workspace", type=Path, help="private local save directory")
        if name in _REPORTS or name == "start":
            parser.add_argument("--seed", type=int, help="0–99999, default 84")
            parser.add_argument("--islands", type=int, choices=range(5, 10), help="default 7")
            parser.add_argument("--design", type=Path, help="take seed and island count from Sky Atlas JSON")
        if name == "start":
            parser.add_argument("--mode", choices=("story", "scout"), default="story")
        if name in _MOVES:
            parser.add_argument("--generation", required=True, type=int, help="current checkpoint number")
        if name == "choose":
            parser.add_argument("scene")
            parser.add_argument("choice")
        if name == "travel":
            parser.add_argument("edge")
        if name == "export":
            parser.add_argument("folder", help="new game folder name inside the workspace")
        parser.add_argument("--trusted-local-operator", action="store_true", help="allow local file access")
        if name != "play":
            parser.add_argument("--json", dest="as_json", action="store_true")
        else:
            parser.set_defaults(as_json=False)


def _sources(settings):
    from skeleton.app.sky_workshop import _json
    from skeleton.jeeves.game_frontier_expedition_campaign import original_campaign_sources

    if (type(settings) is not dict or set(settings) != {"schema", "seed", "islands", "mode"}
            or settings["schema"] != _SCHEMA or settings["mode"] not in ("story", "scout")
            or type(settings["seed"]) is not int or not 0 <= settings["seed"] <= 99999
            or type(settings["islands"]) is not int or not 5 <= settings["islands"] <= 9):
        raise ValueError("Expected Sky Atlas settings with seed 0–99999 and 5–9 islands.")
    brief = dict(project="sky_atlas", seed=settings["seed"], islands=settings["islands"])
    return original_campaign_sources(
        "sky_atlas", gdd_digest=sha256(_json(brief).encode()).hexdigest(),
        seed=settings["seed"], islands=settings["islands"],
    )


def _invoke(handlers, project, operation, **payload):
    """One local instruction, one registered handler, one fingerprint-bound grant."""
    from skeleton.jeeves.agent.tools import ToolExecutionContext, ToolExecutor, ToolGrant, ToolRegistry
    from skeleton.jeeves.agent.types import RiskTier, ToolCall, stable_fingerprint
    from skeleton.jeeves.game_studio_tools import StudioCommand, register_studio_tools

    command = StudioCommand("expedition." + operation, project, payload)
    digest = command.digest
    context = ToolExecutionContext("voyage", "local_operator", digest)
    registry = ToolRegistry()
    name, = register_studio_tools(
        registry, handlers={command.operation: handlers[command.operation]},
        authorize=lambda given, ctx: ctx is context and given.digest == digest,
    )
    call = ToolCall(digest, name, dict(operation=command.operation, project_id=project, payload=payload))
    risk = RiskTier.MUTATING if command.mutates else RiskTier.READ_ONLY
    grant = ToolGrant(name, (risk,), argument_fingerprint=stable_fingerprint(call.arguments))
    result = ToolExecutor(registry).execute(call, context, grants=(grant,))
    if not result.ok:
        if result.error and result.error.startswith(("ExpeditionError:", "ExpeditionSave", "ProductionSessionConflict:")):
            raise ValueError(result.error.split(": ", 1)[-1])
        raise ValueError("Studio could not verify this operation. Resume before retrying.")
    return result.payload


def _board(world, player, snapshot):
    from skeleton.jeeves.game_frontier_expedition import assess_travel

    state = snapshot["game"] if "game" in snapshot else snapshot["state"]
    here = world.by_id[state["position"]]
    moves = []
    if not state["won"] and state["health"] > 0:
        for key, edge in world.by_edge.items():
            if edge.source != state["position"]:
                continue
            cost = assess_travel(world, edge, player, current_flags=frozenset(state["flags"]))
            if cost.allowed and cost.stamina <= state["stamina"]:
                moves.append(dict(edge=key, target=edge.target, mode=edge.mode, stamina=cost.stamina,
                                  damage=cost.damage, seconds=cost.duration_s))
    return dict(state=state, generation=snapshot["generation"], checkpoint=snapshot["receipt"],
                landmark=here.landmark, rest_site=here.safe_rest, routes=moves,
                dialogue=snapshot.get("dialogue", []), quests=snapshot.get("quest_progress", {}))


def _play(args, root, settings, sources):
    from skeleton.jeeves.game_frontier_expedition_production_store import ProductionSessionStore
    from skeleton.jeeves.game_frontier_expedition_production_tools import production_studio_handlers
    from skeleton.jeeves.game_frontier_expedition_save_store import ExpeditionSaveStore
    from skeleton.jeeves.game_frontier_expedition_studio_tools import expedition_studio_handlers

    world, player, _, _ = sources
    project, action = world.project_id, args.action
    report = dict(settings=settings, world_digest=world.digest, goal=world.destinations[0])
    if action in _REPORTS or action == "export":
        with ExpeditionSaveStore(":memory:") as store:
            handlers = expedition_studio_handlers({project: (world, player)}, save_store=store, export_root=root)
            params = {}
            if action == "qa":
                params.update(seeds=[settings["seed"]], islands=settings["islands"])
            if action == "review":
                params.update(seed=settings["seed"], islands=settings["islands"])
            if action == "export":
                params.update(folder=args.folder)
            return dict(report, receipt=_invoke(handlers, project, _REPORTS.get(action, action), **params))

    story = settings["mode"] == "story"
    if not story and action in ("choose", "ending"):
        raise ValueError("Dialogue and endings require a story voyage.")
    db = root / "voyage.sqlite3"
    with (ProductionSessionStore if story else ExpeditionSaveStore)(db) as store:
        if story:
            handlers = production_studio_handlers({project: sources}, store=store)
        else:
            handlers = expedition_studio_handlers({project: (world, player)}, save_store=store, export_root=root)

        def issue(name, **details):
            op = "production." + name if story else name
            return _invoke(handlers, project, op, run_id="voyage", **details)

        if action == "ending":
            return dict(report, receipt=issue("ending"))
        if action == "start":
            report["mutation"] = issue("start")
        elif action == "choose":
            report["mutation"] = issue("choose", scene_id=args.scene, choice_id=args.choice,
                                       expected_generation=args.generation)
        elif action in _MOVES:
            report["mutation"] = issue("act" if story else "action", kind="inspect" if action == "look" else action,
                                       edge_id=getattr(args, "edge", ""), expected_generation=args.generation)
        report["receipt"] = issue("inspect")
        result = report["receipt"]["result"]
        if not (result.get("exists") if story else result.get("session")):
            raise ValueError("No saved voyage in this workspace.")
        report["board"] = _board(world, player, result if story else result["session"])
        return report


def inspect_world(action, *, seed=84, islands=7):
    """Run a local preview, QA sweep or release review without a save file."""
    if action not in _REPORTS:
        raise ValueError("Choose preview, qa or review.")
    settings = dict(schema=_SCHEMA, mode="story", seed=seed, islands=islands)
    return _play(Namespace(action=action), Path.cwd(), settings, _sources(settings))


def _run(args):
    from skeleton.app.creator_design import _read, load
    from skeleton.app.gameforge_campaign_cli import _private_file
    from skeleton.jeeves.native_fabric.laptop_ops.strict_json import decode

    if (args.action not in _REPORTS or getattr(args, "design", None)) and not args.trusted_local_operator:
        raise ValueError("Supply --trusted-local-operator for local file access.")
    if args.action in _REPORTS or args.action == "start":
        seed, islands = args.seed, args.islands
        if args.design:
            from skeleton.app.creator_workshops import SKY

            if seed is not None or islands is not None or args.design.suffix.lower() != ".json":
                raise ValueError("Use a Sky Atlas design JSON without seed or island overrides.")
            mode, fields = load(args.design)
            if mode != SKY:
                raise ValueError("Select a Sky Atlas design.")
            seed, islands = int(fields["seed"]), int(fields["islands"])
        seed = 84 if seed is None else seed
        islands = 7 if islands is None else islands
        if args.action in _REPORTS:
            return inspect_world(args.action, seed=seed, islands=islands)
        settings = dict(schema=_SCHEMA, mode=args.mode, seed=seed, islands=islands)
        sources = _sources(settings)

    path = args.workspace.expanduser().absolute()
    if (".." in path.parts or not path.name or str(path).startswith(("//", "\\\\"))
            or path.parent.resolve(strict=True) != path.parent or ":" in path.name):
        raise ValueError("Choose a real local workspace with an existing parent.")
    if args.action == "start":
        if path.exists() or path.is_symlink():
            raise ValueError("Choose a new workspace or resume this voyage.")
        with TemporaryDirectory(dir=path.parent) as temp:
            root = Path(temp)
            for name in ("voyage.sqlite3", "settings.json"):
                (root / name).touch(mode=0o600, exist_ok=False)
            (root / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
            report = _play(args, root, settings, sources)
            os.rename(root, path)
            return report

    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or path.resolve(strict=True) != path
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o077)):
        raise ValueError("Select an owner-private voyage directory.")
    _private_file(path / "settings.json")
    _private_file(path / "voyage.sqlite3")
    for suffix in ("-journal", "-wal", "-shm"):
        sidecar = path / ("voyage.sqlite3" + suffix)
        if sidecar.exists() or sidecar.is_symlink():
            _private_file(sidecar)
    settings = decode(_read(path / "settings.json", ".json", 1024), maximum=1024)
    sources = _sources(settings)
    if args.action == "export":
        _play(Namespace(action="resume"), path, settings, sources)
    return _play(args, path, settings, sources)


def _display(report):
    print("Sky Atlas   /   Seed", report["settings"]["seed"], "  /  Goal", report["goal"])
    result = report["receipt"]["result"]
    if "board" not in report:
        if "route" in result:
            print("Winning simulation", " → ".join(result["route"]))
        elif "title" in result:
            print(result["title"])
        elif "folder" in result:
            print("Import", result["folder"] + "/project.godot", "in Godot 4. Native checks remain open.")
        elif "blocked_axes" in result:
            print("Release", result["status"], " / ", ", ".join(result["blocked_axes"]))
        else:
            print(result["scenarios_executed"], "scenarios,", result["routes_executed"],
                  "simulated routes,", result["blocked_cases"], "blocked cases")
        return
    board = report["board"]
    state = board["state"]
    print(board["landmark"] or state["position"], " / Health", state["health"], " / Stamina", state["stamina"])
    print("Checkpoint saved. Use --generation", board["generation"], "for your next move.")
    for scene in board["dialogue"]:
        print(scene["speaker"], "—", scene["opening"])
        for c in scene["choices"]:
            print("  choose <workspace>", scene["scene"], c["choice"], "—", c["line"])
    for route in board["routes"]:
        print("  travel <workspace>", route["edge"], "→", route["target"], route["mode"],
              " / stamina", route["stamina"], " / damage", route["damage"])
    if state["won"]:
        print("Destination reached.", "Use ending to reveal your story." if board["quests"] else "")
    elif not state["health"]:
        print("Voyage ended. Start in a new workspace to try again.")
    else:
        print("Also available", "look, interact, rest" if board["rest_site"] else "look, interact")


def _interactive(args):
    """Select from the current replay only. Each turn retains its own exact grant."""
    def issue(action, **payload):
        return _run(Namespace(action=action, workspace=args.workspace,
                              trusted_local_operator=args.trusted_local_operator, **payload))

    report = issue("resume")
    while True:
        board = report["board"]
        state = board["state"]
        print(board["landmark"] or state["position"], " / Health", state["health"],
              " / Stamina", state["stamina"], " / Checkpoint", board["generation"])
        if not state["health"]:
            print("Voyage ended. Start a new voyage to try again.")
            return 0
        if state["won"]:
            if report["settings"]["mode"] == "story":
                print(issue("ending")["receipt"]["result"]["title"])
            else:
                print("Destination reached.")
        moves = []
        for scene in board["dialogue"]:
            print(scene["speaker"], "—", scene["opening"])
            for choice in scene["choices"]:
                moves.append((choice["line"], "choose", dict(scene=scene["scene"], choice=choice["choice"])))
        for route in board["routes"]:
            label = (f"{route['target']} by {route['mode']} / {route['stamina']} stamina, "
                     f"{route['damage']} damage, {route['seconds']:g} s")
            moves.append((label, "travel", dict(edge=route["edge"])))
        if not state["won"]:
            moves.append(("Interact with this landmark", "interact", {}))
            if board["rest_site"]:
                moves.append(("Rest for 60 seconds", "rest", {}))
        if not moves:
            return 0
        for index, (label, _, _) in enumerate(moves, 1):
            print(f"  {index}. {label}")
        try:
            answer = input("Choose a number or Q to leave with progress saved > ").strip()
        except (EOFError, KeyboardInterrupt):
            return 0
        if answer.lower() == "q":
            return 0
        if answer not in {str(n) for n in range(1, len(moves) + 1)}:
            print("Choose an available action.")
            continue
        _, action, payload = moves[int(answer) - 1]
        report = issue(action, generation=board["generation"], **payload)


def run(args):
    try:
        if args.action == "play":
            return _interactive(args)
        report = _run(args)
    except (ValueError, RuntimeError, OSError, sqlite3.Error) as exc:
        reason = str(exc) if isinstance(exc, ValueError) else "Check the local files and workspace permissions."
        if args.as_json:
            print(json.dumps({"status": "invalid", "error": reason}))
        else:
            print("Voyage blocked.", reason, file=sys.stderr)
        return 2
    if args.as_json:
        print(json.dumps(report, sort_keys=True))
    else:
        _display(report)
    if args.action == "review" and not report["receipt"]["result"]["production_release_approved"]:
        return 1
    return 0
