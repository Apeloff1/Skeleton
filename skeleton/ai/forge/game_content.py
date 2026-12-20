"""Systems and content for a compiled game design spec.

Reuses the forge game-logic, animation, and dialogue pipelines, the
deterministic combat and economy simulators, the room graph already emitted
by Godot materialisation, the render particle contract, and the kinematic
physics body. Numbers the playable loop executes are the encounter, economy,
platform, and narrative tables returned here. ``longform`` is a five-act
campaign walked to a completed ending.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping

from skeleton.forge.pipelines.animation import AnimationPipeline
from skeleton.forge.pipelines.dialogue import DialogueEdge, DialogueNode, DialogueTree, DialogueWalker
from skeleton.forge.pipelines.game_logic import GameLogicPipeline
from skeleton.forge.expedition_profiles import expedition
from skeleton.forge.game_design_spec import gameplay_for_spec

CONTENT_SCHEMA = "skeleton.game_content_bundle.v1"

_SCOPE_ENCOUNTERS = {"small": 3, "medium": 5, "large": 8}
_SCOPE_PLATFORMS = {"small": (2, 3, 2), "medium": (2, 3, 2, 3, 2), "large": (2, 2, 3, 2, 3, 2, 2, 3)}
_SCOPE_LEVELS = {"small": 4, "medium": 6, "large": 8}
_SCOPE_CHAPTERS = {"small": 8, "medium": 32, "large": 120}
_ACTS = (
    ("arrival", "The road opens."),
    ("trials", "The rooms answer back."),
    ("fracture", "The hook splits."),
    ("reckoning", "What was owed comes due."),
    ("return", "The way home is the last room."),
)
LONGFORM_SCHEMA = "skeleton.game_longform.v1"


def _seed(spec_id: str) -> int:
    raw = int.from_bytes(hashlib.sha256(spec_id.encode("utf-8")).digest()[:4], "big")
    return raw & 0x7FFFFFFF


def _levels(files: Mapping[str, str], limit: int) -> list[dict[str, str]]:
    raw = files.get("data/rooms.json") if isinstance(files, Mapping) else None
    rooms: list[Any] = []
    if isinstance(raw, str) and raw.strip():
        try:
            graph = json.loads(raw)
        except json.JSONDecodeError:
            graph = {}
        if isinstance(graph, dict) and isinstance(graph.get("rooms"), list):
            rooms = graph["rooms"]
    levels: list[dict[str, str]] = []
    for index, room in enumerate(rooms):
        if not isinstance(room, dict):
            continue
        room_id = str(room.get("id") or f"r{index:02d}")
        kind = str(room.get("kind") or "combat")
        levels.append({"id": room_id, "kind": kind})
        if len(levels) >= limit:
            break
    if not levels:
        levels = [{"id": f"r{index:02d}", "kind": "combat"} for index in range(limit)]
    return levels


def _encounters(count: int, gameplay: Mapping[str, Any]) -> list[dict[str, int | str]]:
    rows: list[dict[str, int | str]] = []
    difficulty = gameplay["difficulty"]
    style = gameplay["encounter_style"]
    base_hp = {"easy": 8, "normal": 12, "hard": 16}[difficulty]
    base_hp += {"swarm": -2, "patrol": 0, "ranged": 2}[style]
    enemy_damage = {"easy": 0, "normal": 1, "hard": 2}[difficulty]
    base_reward = {"easy": 8, "normal": 10, "hard": 14}[difficulty]
    base_reward += {"swarm": 1, "patrol": 0, "ranged": 2}[style]
    roles = {
        "swarm": ("skirmisher", "flanker", "overseer"),
        "patrol": ("sentry", "scout", "captain"),
        "ranged": ("archer", "spotter", "artillerist"),
    }[style]
    for index in range(count):
        rows.append({
            "id": f"e{index}",
            # Progression changes executable combat/economy values, not just
            # design notes. Even hard/large/ranged stays winnable under the
            # deterministic core-loop oracle (100 HP, six damage per hit).
            "hp": base_hp + index,
            "player_damage": 6,
            "enemy_damage": enemy_damage,
            "loot": base_reward + 3 * index,
            "style": style,
            "role": roles[index % len(roles)],
            "reward_tier": 1 + index // 2,
        })
    return rows


def _platforms(gaps: tuple[int, ...]) -> tuple[list[dict[str, int]], int, int]:
    steps = [{"gap": gap, "height": 1} for gap in gaps]
    return steps, sum(gaps), 4


def _combat_design(seed: int, description: str, *, root) -> dict[str, Any]:
    from skeleton.simulation.game.mechanics_depth.combat_engine import CombatEngine

    logic = GameLogicPipeline(root=root).run(description, title="playable", max_level=8, curve="linear")
    engine = CombatEngine(seed)
    engine.spawn("player", hp=30, atk=8, defense=2, crit=0.0)
    engine.spawn("raider", hp=12, atk=4, defense=1, crit=0.0)
    duel = engine.duel("player", "raider", max_rounds=16)
    designed = logic.to_dict()
    return {
        "formula": designed["combat"]["damage_formula"],
        "stats": designed["combat"]["stats"],
        "base_values": designed["combat"]["base_values"],
        "duel_winner": duel.winner,
        "duel_frames": len(duel.frames),
        "duel_digest": duel.digest,
        "pipeline_run_id": designed["run_id"],
    }


def _economy(seed: int, encounters: list[Mapping[str, Any]], *, currency: str) -> dict[str, Any]:
    from skeleton.simulation.game.mechanics_depth.economy_sim import EconomySim

    starting = 50
    sink = 5
    sim = EconomySim(seed)
    sim.open("player", starting)
    for row in encounters:
        sim.transact("player", int(row["loot"]), "loot")
    sim.transact("player", -sink, "vendor")
    snap = sim.snapshot()
    return {
        "currency": currency,
        "starting_balance": starting,
        "sink_cost": sink,
        "taps": ["loot"],
        "sinks": ["vendor"],
        "closing_balance": int(dict(snap.balances)["player"]),
        "ledger_digest": sim.replay_digest(),
    }


def _act_index(chapter: int, total: int) -> int:
    return min(len(_ACTS) - 1, chapter * len(_ACTS) // total)


def _beat_line(fantasy: str, act_id: str, chapter: int, beat: str) -> str:
    return " ".join(f"{beat} {chapter + 1} in {act_id}: {fantasy}".split())[:180]


def _longform(spec: Mapping[str, Any], scope: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Walk a five-act campaign to a terminal ending.

    Small is a complete arc. Large is the massive campaign. Every chapter is
    a dialogue tree that must finish; the bundle is not returned unfinished.
    """
    fantasy = str(spec.get("fantasy") or "the delve")
    total = _SCOPE_CHAPTERS[scope]
    chapters: list[dict[str, Any]] = []
    beats: list[dict[str, Any]] = []
    per_act = {act_id: 0 for act_id, _title in _ACTS}
    for index in range(total):
        act_id, _title = _ACTS[_act_index(index, total)]
        per_act[act_id] += 1
        arrive_id = "hook-0" if index == 0 else f"c{index}-open"
        turn_id = f"c{index}-turn"
        end_id = f"c{index}-end"
        close = "completed" if index == total - 1 else "close"
        tree = DialogueTree(
            tree_id=f"chapter-{index}",
            entry=arrive_id,
            nodes={
                arrive_id: DialogueNode(
                    arrive_id,
                    "guide",
                    _beat_line(fantasy, act_id, index, "open"),
                    edges=[DialogueEdge("continue", turn_id, effects={"chapter": index})],
                ),
                turn_id: DialogueNode(
                    turn_id,
                    "guide",
                    _beat_line(fantasy, act_id, index, "turn"),
                    edges=[DialogueEdge("finish the chapter", end_id)],
                ),
                end_id: DialogueNode(
                    end_id,
                    "guide",
                    _beat_line(fantasy, act_id, index, close),
                    terminal=True,
                ),
            },
        )
        for node_id in (arrive_id, turn_id, end_id):
            node = tree.nodes[node_id]
            beats.append({
                "chapter": index,
                "act": act_id,
                "node": node_id,
                "line": node.line,
            })
        walker = DialogueWalker(tree)
        walker.choose(0)
        walker.choose(0)
        if not walker.finished or walker.node.node_id != end_id:
            raise RuntimeError(f"longform chapter {index} did not complete")
        chapters.append({
            "id": "hook-0" if index == 0 else f"chapter-{index}",
            "speaker": walker.node.speaker,
            "line": walker.node.line,
            "tree_id": tree.tree_id,
            "act": act_id,
            "chapter": index,
        })
    if chapters[-1]["act"] != "return":
        raise RuntimeError("longform campaign did not end on the return act")
    transcript = [
        {"id": row["id"], "act": row["act"], "line": row["line"]}
        for row in chapters
    ]
    digest = hashlib.sha256(
        json.dumps(transcript, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    story = {
        "schema_version": LONGFORM_SCHEMA,
        "acts": [
            {"id": act_id, "title": title, "chapters": per_act[act_id]}
            for act_id, title in _ACTS
        ],
        "chapters": total,
        "beats": beats,
        "beat_count": len(beats),
        "completed": True,
        "opening_id": "hook-0",
        "ending_id": "return",
        "digest": digest,
    }
    return chapters, story


def _animation(description: str, genre: str) -> dict[str, Any]:
    actions = {
        "platformer": ("idle", "walk", "jump", "attack"),
        "rpg_roguelike": ("idle", "walk", "attack", "cast"),
    }.get(genre, ("idle", "walk", "run", "attack"))
    spec = AnimationPipeline().run(description, actions=actions)
    payload = spec.to_dict()
    return {
        "run_id": payload["run_id"],
        "clips": [clip["name"] for clip in payload["clips"]],
        "states": [state["name"] for state in payload["state_machine"]],
        "blend": payload["blend_tree"]["parameter"],
    }


def _vfx(spec_id: str) -> list[dict[str, Any]]:
    from skeleton.game.render.flgb_render_runtime import ParticleEmitter

    catalog = (
        ("muzzle", 250_000, 64, 180),
        ("impact", 180_000, 32, 220),
        ("dust", 90_000, 48, 400),
    )
    rows = []
    for name, rate, limit, life in catalog:
        emitter_id = f"{name}-{spec_id[:8]}"
        digest = hashlib.sha256(emitter_id.encode("utf-8")).hexdigest()
        emitter = ParticleEmitter(
            emitter_id=emitter_id,
            seed_digest=digest,
            rate_milli_per_second=rate,
            max_particles=limit,
            lifetime_ms=life,
        )
        rows.append({
            "emitter_id": emitter.emitter_id,
            "seed_digest": emitter.seed_digest,
            "rate_milli_per_second": emitter.rate_milli_per_second,
            "max_particles": emitter.max_particles,
            "lifetime_ms": emitter.lifetime_ms,
            "burst": emitter.emitted_count(1000),
        })
    return rows


def _vehicle(speed: float) -> dict[str, Any]:
    from skeleton.simulation.physics.body import BodyType, RigidBody
    from skeleton.simulation.physics.math3d import Vec3
    from skeleton.simulation.physics.shapes import SphereShape

    body = RigidBody(
        body_id="skiff",
        shape=SphereShape(0.5),
        body_type=BodyType.KINEMATIC,
        linear_velocity=Vec3(float(speed), 0.0, 0.0),
    )
    dt = 0.1
    steps = 5
    for _ in range(steps):
        body.integrate_velocity(dt)
    return {
        "body_id": body.body_id,
        "kind": "kinematic_vehicle",
        "steps": steps,
        "dt": dt,
        "speed": float(speed),
        "position": [round(body.position.x, 6), round(body.position.y, 6), round(body.position.z, 6)],
    }


def generate_content(spec: Mapping[str, Any], files: Mapping[str, str] | None = None, *, root=None) -> dict[str, Any]:
    """Build the content bundle the genre runtime executes."""
    if not isinstance(spec, Mapping) or spec.get("schema_version") != "skeleton.game_design_spec.v1":
        raise ValueError("a skeleton.game_design_spec.v1 spec is required")
    genre = str(spec.get("genre") or "")
    scope = str(spec.get("scope") or "small")
    if genre not in _LOOP_GENRES():
        raise ValueError(f"unsupported genre {genre!r}")
    if scope not in _SCOPE_ENCOUNTERS:
        raise ValueError(f"unsupported scope {scope!r}")
    spec_id = str(spec.get("spec_id") or "")
    if len(spec_id) != 64:
        raise ValueError("spec_id must be a sha256 hex digest")
    description = str(spec.get("brief") or spec.get("fantasy") or genre)
    seed = _seed(spec_id)
    gameplay = gameplay_for_spec(spec)
    encounters = _encounters(_SCOPE_ENCOUNTERS[scope], gameplay)
    gaps = _SCOPE_PLATFORMS[scope]
    if gameplay["difficulty"] == "easy":
        gaps = tuple(min(2, gap) for gap in gaps)
    elif gameplay["difficulty"] == "hard":
        gaps = tuple(min(4, gap + 1) for gap in gaps)
    platforms, goal_x, jump_reach = _platforms(gaps)
    economy = _economy(seed, encounters, currency="salvage" if genre == "top_down_shooter" else "gold")
    narrative, longform = _longform(spec, scope)
    bundle = {
        "schema_version": CONTENT_SCHEMA,
        "spec_id": spec_id,
        "genre": genre,
        "scope": scope,
        "gameplay": gameplay,
        "player_hp": 100,
        "jump_reach": jump_reach,
        "goal_x": goal_x,
        "platforms": platforms,
        "levels": _levels(files or {}, _SCOPE_LEVELS[scope]),
        "encounters": encounters,
        "economy": economy,
        "combat_design": _combat_design(seed, description, root=root),
        "narrative": narrative,
        "longform": longform,
        "expedition": expedition(spec, gameplay),
        "animation": _animation(description, genre),
        "vfx": _vfx(spec_id),
        "physics": _vehicle(6.0 if genre != "platformer" else 4.5),
    }
    if genre == "puzzle":
        bundle["puzzle"] = _puzzle(spec_id, scope, gameplay)
    return bundle


def _LOOP_GENRES() -> frozenset[str]:
    return frozenset({"top_down_shooter", "platformer", "rpg_roguelike", "puzzle"})


_SCOPE_PUZZLE_ROOMS = {"small": (3, 4, 5), "medium": (3, 4, 5, 5), "large": (3, 4, 4, 5, 5, 6)}
PUZZLE_GLYPHS = ("SUN", "MOON", "STAR", "EYE", "KEY", "WAVE")
PUZZLE_MAX_PADS = len(PUZZLE_GLYPHS)


def _ordering(seed_material: str, count: int) -> list[int]:
    """Deterministic Fisher-Yates over a SHA-256 stream (interpreter independent)."""
    order = list(range(count))
    counter = 0
    for index in range(count - 1, 0, -1):
        digest = hashlib.sha256(f"{seed_material}:{counter}".encode("utf-8")).digest()
        counter += 1
        swap = int.from_bytes(digest[:4], "big") % (index + 1)
        order[index], order[swap] = order[swap], order[index]
    return order


def _puzzle(spec_id: str, scope: str, gameplay: Mapping[str, Any]) -> dict[str, Any]:
    """Solvable-by-construction pad-sequence chambers for the puzzle genre.

    Every chamber has ``pads`` labelled pads and a ``sequence`` of distinct pad
    indices. A decoy pad is always present (``pads == len(sequence) + 1``
    until the glyph alphabet is exhausted) so the order is a real choice.
    """
    lengths = _SCOPE_PUZZLE_ROOMS[scope]
    if gameplay["difficulty"] == "easy":
        lengths = tuple(max(2, n - 1) for n in lengths)
    elif gameplay["difficulty"] == "hard":
        lengths = tuple(min(PUZZLE_MAX_PADS, n + 1) for n in lengths)
    rooms: list[dict[str, Any]] = []
    for index, length in enumerate(lengths):
        pads = min(PUZZLE_MAX_PADS, length + 1)
        sequence = _ordering(f"{spec_id}:chamber:{index}", pads)[:length]
        rooms.append({
            "id": f"chamber-{index + 1}",
            "pads": pads,
            "glyphs": list(PUZZLE_GLYPHS[:pads]),
            "sequence": sequence,
        })
    encoded = json.dumps(rooms, sort_keys=True, separators=(",", ":"))
    return {
        "rooms": rooms,
        "mistake_damage": 12,
        "moves": sum(len(room["sequence"]) for room in rooms),
        "digest": hashlib.sha256(encoded.encode("utf-8")).hexdigest(),
    }
