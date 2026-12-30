"""Turn a seeded Forge dungeon into a playable, reproducible local expedition."""
from __future__ import annotations

from io import BytesIO
import re
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

_SIZES = {"crypt": (29, 21, 6), "vault": (37, 27, 9), "citadel": (45, 33, 13)}
_TERRAIN = {
    "karst": dict(method="value", scale=6.0, thermal_iterations=2),
    "caldera": dict(method="diamond_square", roughness=.72, thermal_iterations=5),
    "atoll": dict(method="value", scale=11.0, island=.88, thermal_iterations=4),
}
_COLORS = {
    "jade": ["#0b1c24", "#214453", "#27575b", "#336d63", "#448270"],
    "ember": ["#201625", "#532c3e", "#703a44", "#874943", "#9f6145"],
    "violet": ["#15132d", "#352954", "#453864", "#574377", "#705391"],
    "glacier": ["#0b1b35", "#203d64", "#27537b", "#35698a", "#4d839a"],
}
# Spare health after following the reference route and extra light as a percentage of its length.
_RESERVES = {"story": (50, 160), "daring": (16, 65), "peril": (3, 20)}
_TREASURE = {"scarce": 1.6, "bountiful": 3.8}
_NAMES = {"swarm": "Flint flies", "skirmisher": "Rill fox", "brute": "Quartz bull",
          "caster": "Veil moth", "elite": "Stone knight", "boss": "Vault warden"}


def options() -> list:
    return [
        ("layout", "Room layout", ("bsp", "graph"), "bsp"),
        ("size", "Dungeon size", tuple(_SIZES), "vault"),
        ("terrain", "Terrain", tuple(_TERRAIN), "karst"),
        ("locks", "Keyed doors", ("1", "2", "3"), "2"),
        ("difficulty", "Health and light", tuple(_RESERVES), "daring"),
        ("treasure", "Treasure", tuple(_TREASURE), "bountiful"),
        ("palette", "Palette", tuple(_COLORS), "jade"),
        ("seed", "Seed", (0, 99999), "84"),
    ]


def _validate(fields):
    controls = options()
    if type(fields) is not dict or set(fields) != {name for name, *_ in controls}:
        raise ValueError("complete Delve settings required")
    for name, _, choices, _ in controls:
        value = fields[name]
        if type(value) is not str or not (re.fullmatch(r"0|[1-9][0-9]{0,4}", value)
                                         if name == "seed" else value in choices):
            raise ValueError("invalid Delve " + name)


def _relics():
    """Use the simulator's vendor table to price each cache and weight rare drops."""
    from skeleton.forge.ai_builder.procgen import EconomyLootSource
    from skeleton.simulation.economy.sim import CurrencySpec, EconomySim, ItemSpec

    return EconomyLootSource(EconomySim(
        [CurrencySpec("gold")],
        [ItemSpec("amber", "gold", 4, vendor_sell_price=5),
         ItemSpec("pearl", "gold", 3, vendor_sell_price=15),
         ItemSpec("opal", "gold", 2, vendor_sell_price=35)],
    ))


def _room_check(plan):
    """Check the exported directed exits independently of the original undirected layout."""
    from types import SimpleNamespace

    from skeleton.forge.ai_builder.procgen import ProcgenCompletabilitySolver

    rooms = []
    for level in plan["levels"]:
        info = level["procgen"]
        exits = [SimpleNamespace(to=dest, requires=info["locks"].get(dest)) for dest in level["exits"]]
        rooms.append(SimpleNamespace(key=level["id"], doors=exits, keys=info["keys"],
                                     goal=level["id"] in plan["goal_levels"]))
    verdict = ProcgenCompletabilitySolver().check(rooms, plan["start_level"], frozenset())
    if not verdict.completable or verdict.softlocked:
        raise ValueError("Delve room graph failed verification")
    return vars(verdict)


def _route(layout):
    """Recover the shortest tile walk, including any backtracking after each pickup."""
    from skeleton.frontier.worldsim.navigation import GateSpec, NavGrid, gated_states

    grid = NavGrid.from_rows(layout.tiles())
    spec = GateSpec(gates={d.cell: d.key for d in layout.doors if d.key},
                    keys={cell: key for key, cell in layout.key_cells().items()})
    start = layout.room(layout.start).rect.center
    goal = layout.room(layout.goal).rect.center
    parents = gated_states(grid, spec, start)
    last = (goal, frozenset(layout.keys))
    if last not in parents or any(cell == goal and held != last[1] for cell, held in parents):
        raise ValueError("the exit must require every key")
    steps = []
    while last is not None:
        steps.append(last[0])
        last = parents[last]
    return steps[::-1]


def _populate(result, route):
    """Place every fight and every room's haul on a distinct walkable cell."""
    layout = result.layout
    occupied = {route[0], *layout.key_cells().values()}
    coins, enemies = [], []
    path = set(route)
    for room in layout.rooms:
        cells = [cell for cell in room.rect.cells() if cell not in occupied]
        # Anchor the first encounter at the room centre, including the boss on the exit.
        # Mix the rest through the room. A chest off the direct path rewards exploration.
        rng = result.streams.stream("delve/" + room.id)
        rng.shuffle(cells)
        cells.sort(key=lambda cell: cell != room.rect.center)
        for fight in result.encounters.rooms[room.id].encounters:
            x, y = cells.pop(0)
            enemies.append(dict(pos=x + y * layout.width, damage=max(1, round(fight.damage)),
                                name=_NAMES[fight.role], id=fight.id))
        amount = result.loot.rooms[room.id].value
        if amount:
            x, y = min(cells, key=lambda cell: cell in path)
            coins.append(dict(pos=x + y * layout.width, value=amount, room=room.id))
    return coins, enemies


def _project(fields):
    from skeleton.forge.ai_builder import procgen as pg
    from skeleton.forge.validator import Severity

    w, h, rooms = _SIZES[fields["size"]]
    config = pg.ProcgenConfig(
        dungeon=fields["layout"], locks=int(fields["locks"]), strict_locks=True, max_attempts=48,
        bsp=pg.BspConfig(width=w, height=h, min_leaf=7, loops=.05),
        graph=pg.GraphConfig(width=w, height=h, rooms=rooms, min_size=4, max_size=6, loops=.04),
        terrain=pg.TerrainConfig(width=w, height=h, droplets=80, **_TERRAIN[fields["terrain"]]),
        encounters=pg.EncounterConfig(max_per_room=3),
        loot=pg.LootConfig(budget_medians=_TREASURE[fields["treasure"]], min_risk=.25, currency_share=0),
    )
    title = (fields["palette"] + " " + fields["size"]).title()
    source = _relics()
    result = pg.generate({"title": title, "player": {"hp": 50, "dps": 10}},
                         int(fields["seed"]), config=config, loot_source=source)
    layout = result.layout
    checks = pg.check_procgen(result.plan)
    report = result.plan["procgen"]["layout"]["tile_check"]
    if (not result.solution.solvable or not report["ok"] or report["unreached_rooms"]
            or any(issue.severity == Severity.ERROR for issue in checks)):
        raise ValueError("Delve verification failed")
    rooms_check = _room_check(result.plan)
    walk = _route(layout)
    coins, encounters = _populate(result, walk)
    route = [x + w*y for x, y in walk]
    keys = layout.key_cells()
    doors = {d.key: d.cell for d in layout.doors if d.key}
    order = sorted(keys)

    def positions(cells):
        return [cells[k][0] + w*cells[k][1] for k in order]

    ground = "".join(layout.tiles())
    tiles = [0 if cell == "#" else 1 + min(3, int(4 * height))
             for cell, height in zip(ground, result.terrain.height.cells)]
    # Damage and pickups apply just once, even when a key requires backtracking.
    visited = set(route)
    damage = sum(e["damage"] for e in encounters if e["pos"] in visited)
    gold = sum(c["value"] for c in coins if c["pos"] in visited)
    health, extra = _RESERVES[fields["difficulty"]]
    steps = len(route) - 1
    torch = steps + max(1, steps * extra // 100)
    game = dict(title=title, settings=fields, width=w, height=h, colors=_COLORS[fields["palette"]],
                tiles=tiles, route=route, start=route[0], goal=route[-1], keys=positions(keys),
                doors=positions(doors), hp=damage + health, torch=torch, coins=coins, encounters=encounters)
    proof = dict(plan_sha256=result.digest(), game_sha256=pg.digest(game), solution=result.solution.as_dict(),
                 tile_check=report, rooms_check=rooms_check,
                 warnings=[issue.message for issue in checks], key_ids=order,
                 steps=steps, hp_remaining=health, light_remaining=torch-steps, damage=damage,
                 gold=gold, score=100*len(order) + 200 + health + gold, route=route,
                 streams=result.streams.as_dict())
    loot = result.loot.as_dict()
    loot["catalog"] = [vars(entry) for entry in source.entries()]
    return game, {"plan.json": result.plan, "layout.json": layout.as_dict(),
                  "terrain.json": result.terrain.as_dict(), "loot.json": loot,
                  "proof.json": proof, "game.json": game}


_PLAY = """Delve
Open index.html offline or import project.godot in Godot 4 and press F5.
Move with the arrow keys or WASD. H shows the route. U undoes a step.
R restarts. M changes the zoom. P replays your moves.
Find each numbered key to pass its door. Every step costs one light.
Enemies deal damage once. Keep at least one health after the final encounter.
Coins add the exchange value of the room's relics. Each key adds 100 points.
Surviving the warden adds 200 points and your remaining health.

To edit your generation settings, reopen design.json in Skeleton.
Both players use the same game data. The HTML contains its own copy.
The Forge room plan, terrain, layout and loot tables are included.
proof.json records the tile path, checks and expected result of that path.
"""


def build(fields: dict[str, str]) -> tuple[bytes, str]:
    _validate(fields)
    from skeleton.app.creator_design import document
    from skeleton.app.creator_workshops import DELVE
    from skeleton.app.delve_player import GODOT, PROJECT, SCENE, browser
    from skeleton.forge.ai_builder.procgen import canonical_bytes

    # Preserve option order in the embedded player even when loading sorted JSON.
    settings = {name: fields[name] for name, *_ in options()}
    game, data = _project(settings)
    data["design.json"] = document(DELVE, settings)
    files = {name: canonical_bytes(obj) for name, obj in data.items()}
    files.update({"project.godot": PROJECT.encode(), "main.tscn": SCENE.encode(),
                  "main.gd": GODOT.encode(), "index.html": browser(game), "PLAY.txt": _PLAY.encode()})
    output = BytesIO()
    with ZipFile(output, "w") as archive:
        for name, content in sorted(files.items()):
            entry = ZipInfo(name)
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, content, compress_type=ZIP_DEFLATED)
    return output.getvalue(), (
        f"{game['title']} · Seed {fields['seed']}\n"
        f"{len(data['layout.json']['rooms'])} rooms · {len(game['keys'])} keys · "
        f"{len(game['encounters'])} encounters · {data['loot.json']['total']} gold\n"
        f"{game['hp']} health · {game['torch']} light · {len(game['route'])-1} verified steps\n\n"
        "Find the keys and survive the warden. Press H for a route or U to undo. "
        "Play offline or import project.godot in Godot 4."
    )


def standalone(payload: bytes) -> bytes:
    from skeleton.app.creator_design import replay
    from skeleton.app.creator_workshops import DELVE

    return replay(payload, expected=DELVE)[2]
