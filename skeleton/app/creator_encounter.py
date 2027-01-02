"""Run an isolated loot-and-escape encounter with the live Forge ECS."""
from __future__ import annotations

import json
import math
import re
import sys

_HZ = 20
_ROUTES = {"direct": 0, "north": 5, "south": -5}
_CONTROLS = {
    "seed": (0, 999999, 9, "repeatable guard placement and salvage rolls"),
    "guards": (1, 6, 3, "guards along the corridor"),
    "sight": (2, 16, 7, "distance that alerts a guard"),
    "guard_speed": (1, 9, 4, "guard speed in units per second"),
    "runner_speed": (1, 10, 7, "runner speed in units per second"),
    "distance": (10, 48, 24, "distance to the exit"),
    "cargo": (0, 12, 4, "parts needed before departure"),
    "seconds": (1, 12, 9, "escape deadline in seconds"),
}

# The built-in player rolls for a part every other tick. Stop those rolls once
# the hold is full. This fixed game rule has no user-supplied source or I/O.
_PACK = """def on_tick():
    for row in query('stats', 'intent'):
        if row[1]['haul'] >= resource('cargo') and row[2]['rate'] == 2:
            patch(row[0], 'intent', {'rate': 1000})
            store('packed', tick)
"""


def add_parser(sub):
    parser = sub.add_parser(
        "encounter-lab", allow_abbrev=False,
        help="balance and replay a salvage run against pursuing guards offline",
        description="Collect parts and reach the exit before contact or timeout. "
                    "Guards win ties with the exit. The last tick counts. "
                    "Use the same seed to compare routes on the same map.",
    )
    for key, (low, high, default, label) in _CONTROLS.items():
        parser.add_argument("--" + key.replace("_", "-"), default=str(default), metavar="N",
                            help=f"{label} ({low}–{high}, default {default})")
    parser.add_argument("--route", default="direct", metavar="PATH", help="direct, north or south")
    parser.add_argument("--tactic", default="pursue", metavar="MODE",
                        help="guards pursue the predicted intercept or seek the current position")
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--json", dest="as_json", action="store_true", help="print replay data and integrity checks")
    output.add_argument("--html", action="store_true",
                        help="simulate all three routes and print an offline interactive replay page to stdout")


def _arena(settings):
    from skeleton.ecs import build_ecs
    from skeleton.ecs.ai import agent_component, brain_component, install_ai
    from skeleton.ecs.physics import PhysicsConfig, body_components, install_physics

    source = {
        "blueprint_id": "salvage-run",
        "components": {
            "runner": {"kind": "player", "config": {"intent": {"rate": 2}}},
            "companion": {"kind": "jeeves"},
            "deadline": {"kind": "collapse", "config": {"clock": {"remaining": settings["seconds"] * _HZ}}},
        },
        "wires": [{"from": ["runner", "state"], "to": ["companion", "telemetry"]}],
    }
    build = build_ecs(source, seed=settings["seed"], fixed_dt=1 / _HZ, scripts={
        "runner": {"source": _PACK, "reads": ["stats", "res:cargo"], "writes": ["intent", "res:packed"]},
    })
    world = build.world
    world.set_resource("cargo", settings["cargo"])
    install_physics(build.scheduler, world, PhysicsConfig(gravity=(0, 0)))
    install_ai(build.scheduler, world, view_radius=settings["sight"], before=("physics.integrate",))
    runner = build.entities["runner"]
    distance = settings["distance"]
    lane = _ROUTES[settings["route"]]
    goal = [distance / 2, lane] if lane else [distance, 0]
    world.insert_many(runner, {
        **body_components(r=0.5, layer=1, mask=2, sensor=True),
        "agent": agent_component(goal=goal, max_speed=settings["runner_speed"], max_force=40,
                                 behavior="idle" if settings["cargo"] else "seek", response=0.12),
    })
    if not settings["cargo"]:
        world.set_resource("packed", 0)
        world.patch(runner, "intent", {"rate": 1000})
    gate = world.spawn(body_components(distance, 0, static=True, layer=2, mask=1, r=0.75, sensor=True))
    actors = {"runner": runner}
    rng = world.rng.fork("guards")
    for i in range(settings["guards"]):
        x = distance * (i + rng.uniform(0.3, 0.7)) / settings["guards"]
        y = rng.choice([-1, 1]) * rng.uniform(3, 8)
        actors[f"guard{i+1}"] = world.spawn({
            **body_components(x, y, r=0.5, layer=2, mask=1, sensor=True),
            "agent": agent_component(target=runner, max_speed=settings["guard_speed"], max_force=24),
            "brain": brain_component("watch", [
                {"from": "watch", "to": "chase", "when": {"op": "le", "key": "dist", "value": settings["sight"]}},
            ], behaviors={"watch": "idle", "chase": settings["tactic"]}),
        })
    return build, actors, gate


def _audit(frames, closest, distance):
    """Index actual samples for scrubbing and inspect the tightest encounter."""
    from skeleton.simulation.ecs.diagnostics import diagnose
    from skeleton.simulation.ecs.partitions import WorldPartitionIndex
    from skeleton.simulation.ecs.profiles import profile_registry
    from skeleton.simulation.ecs.relations import RelationGraph
    from skeleton.simulation.ecs.selectors import SelectionEngine, SelectorSpec
    from skeleton.simulation.ecs.store import EntityStore
    from skeleton.simulation.ecs.timeline import StateTimeline
    from skeleton.simulation.ecs.world import WorldSession

    store = EntityStore(profile_registry())
    session = WorldSession("salvage", store)
    timeline = StateTimeline()
    tags = RelationGraph(store)
    for name in frames[0]["positions"]:
        store.create_entity(name)
        tags.add_tag(name, "courier" if name == "runner" else "guard")
    for frame in frames:
        store.advance_tick(frame["tick"])
        for name, (x, y) in frame["positions"].items():
            zone = min(2, max(0, int(3 * x / distance)))
            store.set_component(name, "profile.position", {"x": x, "y": y, "zone": zone})
        if not frame["tick"]:
            session.checkpoint("spawn")
        timeline.append(store, metadata={key: frame[key] for key in ("parts", "chasing", "cue")})
    delta = session.diff_checkpoint("spawn")
    verification = timeline.verify()
    if not verification.valid:
        raise RuntimeError("Encounter replay verification failed.")
    peak, = timeline.at_tick(closest["tick"])
    timeline.seek(store, peak.sequence)
    sectors = ("start", "middle", "exit")
    partitions = WorldPartitionIndex(store)
    for name in store.entity_ids():
        partitions.assign(name, sectors[store.get_component(name, "profile.position").data["zone"]])
    sector = partitions.partition_of("runner")
    selector = SelectionEngine(store, relations=tags, partitions=partitions)
    nearby = selector.ids(SelectorSpec(all_tags=("guard",), partitions=(sector,)))
    checks = diagnose(store, journal=session.journal, partitions=partitions)
    if not checks.ok:
        raise RuntimeError("Encounter telemetry diagnostics failed.")
    return {
        "verified_frames": verification.frames, "timeline_digest": verification.head_digest,
        "changed_actors": list(delta.changed_entities), "closest_sector": sector,
        "guards_in_sector": list(nearby), "checks": [item.code for item in checks.findings],
    }


def simulate(*, seed=9, guards=3, sight=7, guard_speed=4, runner_speed=7, distance=24,
             cargo=4, seconds=9, route="direct", tactic="pursue") -> dict:
    """Return the measured run. A capture or timeout is a valid simulation."""
    settings = dict(seed=seed, guards=guards, sight=sight, guard_speed=guard_speed,
                    runner_speed=runner_speed, distance=distance, cargo=cargo, seconds=seconds)
    for key, value in settings.items():
        low, high, _, _ = _CONTROLS[key]
        if type(value) is not int or not low <= value <= high:
            raise ValueError(f"--{key.replace('_', '-')} requires an integer from {low} to {high}")
    if type(route) is not str or route not in _ROUTES:
        raise ValueError("--route must be direct, north or south")
    if type(tactic) is not str or tactic not in ("pursue", "seek"):
        raise ValueError("--tactic must be pursue or seek")
    settings.update(route=route, tactic=tactic)

    from skeleton.ecs.physics import contacts_for

    build, actors, gate = _arena(settings)
    world = build.world
    runner = actors["runner"]
    guards_by_id = {entity: name for name, entity in actors.items() if name != "runner"}
    alerts = {}
    frames = []
    waypoint = _ROUTES[route]
    status = None
    closest = None
    caught_by = []
    for step in range(seconds * _HZ + 1):
        if world.tick != step:
            raise RuntimeError("Encounter clock diverged.")
        positions = {}
        for name, entity in actors.items():
            tf = world.get(entity, "transform")
            positions[name] = [tf["x"], tf["y"]]
        for entity, name in guards_by_id.items():
            if world.get(entity, "brain")["state"] == "chase":
                alerts.setdefault(name, world.tick)
            gap = math.dist(positions["runner"], positions[name]) - 1.0
            if closest is None or gap < closest["clearance"]:
                closest = {"tick": world.tick, "guard": name, "clearance": gap}
        parts = build.component("runner", "stats")["haul"]
        packed = world.get_resource("packed", None)
        # Forge's generic companion assumes a four-part hold. Adapt the cue
        # to this encounter's actual cargo target before presenting it.
        companion = dict(build.component("companion", "advisor"))
        if parts >= cargo:
            companion["advice"] = "extract now"
        elif companion["advice"] == "extract now":
            companion["advice"] = "keep scavenging"
        frames.append({"tick": world.tick, "positions": positions, "parts": parts,
                       "chasing": sorted(alerts), "cue": companion["advice"]})
        contacts = contacts_for(world, "encounter")
        touched = {c["b"] if c["a"] == runner else c["a"] for c in contacts if runner in (c["a"], c["b"])}
        caught_by = sorted(guards_by_id[e] for e in touched if e in guards_by_id)
        if caught_by:
            status = "caught"
        elif gate in touched:
            status = "escaped"
        elif build.component("deadline", "clock")["failed"]:
            status = "timeout"
        if status:
            break
        if packed == world.tick:
            world.patch(runner, "agent", {"behavior": "seek"})
        if waypoint and math.dist(positions["runner"], (distance / 2, waypoint)) <= 1:
            world.patch(runner, "agent", {"goal": [distance, 0]})
            waypoint = 0
        build.step()
    else:
        raise RuntimeError("Encounter missed the deadline.")

    world.check_integrity()
    audit = _audit(frames, closest, distance)
    if status == "caught":
        advice = ("Reduce the cargo target or shorten guard sight." if packed is None or packed == world.tick
                  else "Try another route or reduce guard speed.")
    elif status == "timeout":
        advice = ("Reduce the cargo target or extend the deadline." if packed is None
                  else "Shorten the route or extend the deadline.")
    elif not alerts:
        advice = "No guards gave chase. Increase sight to add pressure."
    else:
        advice = "Test another seed at the same speeds before adjusting the route."
    return {
        "schema": "skeleton.creator.encounter_lab.v1", "settings": settings, "hz": _HZ,
        "ok": True, "status": status, "tick": world.tick, "parts": parts, "packed_tick": packed,
        "alerts": alerts, "caught_by": caught_by, "closest": closest, "advice": advice,
        "companion": companion, "frames": frames, "audit": audit,
        "world_digest": world.state_digest, "plan_digest": build.scheduler.fingerprint(),
    }


def compare_routes(*, route="direct", **settings) -> list[dict]:
    """Keep the requested route first and compare with identical guard placement and rolls."""
    primary = simulate(route=route, **settings)
    return [primary] + [simulate(route=other, **settings) for other in _ROUTES if other != route]


def run(args) -> int:
    from skeleton.simulation.ecs.errors import ECSError

    values = {}
    for key in _CONTROLS:
        value = getattr(args, key)
        values[key] = int(value) if isinstance(value, str) and re.fullmatch(r"[0-9]{1,6}", value) else value
    try:
        if args.html:
            routes = compare_routes(**values, route=args.route, tactic=args.tactic)
        else:
            report = simulate(**values, route=args.route, tactic=args.tactic)
    except (ValueError, RuntimeError, ECSError) as exc:
        invalid = isinstance(exc, ValueError)
        message = str(exc) if invalid else "Encounter verification failed. No replay was exported."
        if args.as_json:
            print(json.dumps({"ok": False, "status": "invalid" if invalid else "failed", "error": message}))
        else:
            print(message, file=sys.stderr)
        return 2 if invalid else 1
    if args.as_json:
        print(json.dumps(report, sort_keys=True, allow_nan=False))
    elif args.html:
        from skeleton.app.encounter_replay import page
        print(page(routes))
    else:
        near = report["closest"]
        print(f"Salvage run   /   {report['status']} at {report['tick'] / _HZ:.2f}s   /   {args.route}")
        print(f"Parts {report['parts']}/{args.cargo}   /   Guards alerted {len(report['alerts'])}/{args.guards}")
        print(f"Closest guard {near['guard']} at {near['tick'] / _HZ:.2f}s in the "
              f"{report['audit']['closest_sector']} sector, clearance {near['clearance']:.2f} units.")
        print(f"Verified {report['audit']['verified_frames']} replay samples.")
        print(report["advice"])
    return 0
