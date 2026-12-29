"""Publish a playable, offline fork of a Studio quest as a reviewed local project."""
from __future__ import annotations

from base64 import b64encode
from hashlib import sha256
from html import escape
from io import BytesIO
import json
from random import Random
import re
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

_SIZES = {"cove": (11, 7), "island": (15, 9), "continent": (19, 11)}
_RESERVE = {"relaxed": 20, "survey": 10, "expert": 6}
_PALETTES = {
    "mangrove": ["#102c37", "#2c6764", "#538e75", "#9cddaf"],
    "aurora": ["#161c3d", "#384579", "#5364a8", "#b8c6ff"],
    "amber": ["#392234", "#88503e", "#ad7052", "#ffc791"],
    "glacier": ["#102642", "#285b87", "#3883a9", "#9de5fd"],
}


def options() -> list:
    from skeleton.forge.game_frontier_studio_biome_factory import BIOME_ACTIONS
    from skeleton.forge.game_frontier_studio_quest_blueprint_factory import QUEST_BLUEPRINT_ACTIONS

    return [
        ("quest", "Campaign", tuple(q.removeprefix("quest_") for q in QUEST_BLUEPRINT_ACTIONS), "moon_tide_survey"),
        ("terrain", "Terrain", tuple(b.removeprefix("terrain_") for b in BIOME_ACTIONS), "reef_atolls"),
        ("size", "Chart size", tuple(_SIZES), "island"),
        ("difficulty", "Fuel budget", tuple(_RESERVE), "survey"),
        ("palette", "Palette", tuple(_PALETTES), "mangrove"),
        ("seed", "Seed", (0, 99999), "84"),
    ]


def _encode(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _validate(fields):
    choices = options()
    if type(fields) is not dict or set(fields) != {k for k, *_ in choices}:
        raise ValueError("campaign settings required")
    for key, _, values, _ in choices:
        value = fields[key]
        if type(value) is not str or not (re.fullmatch(r"0|[1-9][0-9]{0,4}", value)
                                         if key == "seed" else value in values):
            raise ValueError("invalid campaign " + key)


def _project(fields):
    from skeleton.forge.game_frontier_studio import compile_studio_native_quest_graph
    from skeleton.forge.game_frontier_studio_authoring import apply_authoring_batch
    from skeleton.forge.game_frontier_studio_document import (
        authored_document, create_authoring_project, load_authored_document,
    )
    from skeleton.forge.game_frontier_studio_route_assurance import (
        audit_route_playthroughs, verify_route_playthroughs,
    )

    w, h = _SIZES[fields["size"]]
    seed = int(fields["seed"])
    rng = Random(seed)
    project = create_authoring_project("frontier_survey", width=w, height=h)
    steps, scenarios = [], []

    def add(action, **parameters):
        steps.append({"action": action, "parameters": parameters})

    # Place a guide whose asset digest is tied to the exported marker artwork.
    add("prefab_add", prefab_id="guide", kind="npc", era="tile",
        asset_digest=sha256(_GUIDE.encode()).hexdigest(), interaction_type="dialogue")
    add("placement_add", prefab_id="guide", x=0, y=0, z=0)
    add("quest_" + fields["quest"], quest_id="chart", event_id="briefing")
    for chapter in range(6):
        layer = "ground" if not chapter else f"chart_{chapter}"
        if chapter:
            add("layer_add", layer=layer, width=w, height=h,
                palette=["ground", "stone", "water"], fill=-1)
        else:
            add("layer_clear", layer=layer)
        add("terrain_" + fields["terrain"], layer=layer, x=0, y=0, width=w, height=h,
            floor=0, wall=2, seed=seed + chapter, angle_deg=rng.randrange(360), threshold=.45)
        # Connect three landmarks before asking the Studio verifier to find a route.
        a, b = rng.sample(range(1, h - 1), 2)
        mid = rng.randint(w // 2 - 1, w // 2 + 1)
        c = rng.choice([y for y in range(1, h - 1) if y != b])
        points = [(1, a), (mid - 2, a), (mid - 2, b), (mid, b),
                  (mid + 2, b), (mid + 2, c), (w - 2, c)]
        for (x, y), (x2, y2) in zip(points, points[1:]):
            add("line_draw", layer=layer, x=x, y=y, x2=x2, y2=y2, tile=1)
        for label, start, goal in [("signal", points[0], points[3]), ("gate", points[3], points[-1])]:
            scenarios.append(dict(scenario_id=f"{label}_{chapter}", layer=layer, start=start,
                                  goal=goal, require_alternate=False))
    batch = apply_authoring_batch(project, steps)
    document = authored_document(batch["project"])
    restored = load_authored_document(document, project_id=project.project_id)
    graph = compile_studio_native_quest_graph(restored)
    audit = audit_route_playthroughs(restored, scenarios)
    if (audit["failed_count"] or audit["project_sha256"] != batch["receipt"]["candidate_sha256"]
            or not verify_route_playthroughs(restored, scenarios, audit)):
        raise ValueError("campaign route verification failed")
    quest = graph["quests"][0]
    chapters = []
    positions = {stage["id"]: i for i, stage in enumerate(quest["stages"])}
    for i, stage in enumerate(quest["stages"]):
        chart = restored.layers[i]
        route = []
        for leg in audit["scenarios"][i * 2:i * 2 + 2]:
            path = [x + y * w for x, y in leg["primary"]["path_sample"]]
            route.extend(path[1:] if route else path)
        signal = route[audit["scenarios"][2 * i]["primary"]["steps"]]
        # Optional treasure costs at most a two-move detour from the tested path.
        side = {j for cell in route[:-1] for j in (cell - w, cell + w, cell - 1, cell + 1)
                if 0 <= j < w*h and abs(cell % w - j % w) <= 1 and chart.data[j] != 2} - set(route)
        extras = sorted(side)
        rng.shuffle(extras)
        coins = extras[:3]
        if len(coins) < 3:
            candidates = sorted(set(route[1:-1]) - {signal, route[0], route[-1]})
            coins += rng.sample(candidates, 3 - len(coins))
        storms = [j for j, value in enumerate(chart.data)
                  if value != 2 and j not in route and j not in coins and rng.random() < .16]
        chapters.append(dict(objective=stage["objective"], exits=[positions[n] for n in stage["next"]],
                             tiles=list(chart.data), route=route, fuel=len(route)-1 + _RESERVE[fields["difficulty"]],
                             coins=coins, storms=storms, signal=signal))
    game = dict(title=quest["title"], width=w, height=h, colors=_PALETTES[fields["palette"]],
                start=positions[quest["start"]], chapters=chapters, settings=fields)
    return game, {
        "studio.json": document, "quests.json": _encode(graph), "routes.json": _encode(audit),
        "operations.json": _encode(steps), "authoring.json": _encode(batch["receipt"]),
    }


_GUIDE = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
          '<path fill="#fff2d3" d="M13 1h6v5h6v5h4v14h-5v6h-6v-6h-4v6H8v-6H3V11h4V6h6z"/>'
          '<path fill="#14263d" d="M7 12h18v8H7z"/><path fill="#98ffdf" d="M10 14h3v4h-3zm9 0h3v4h-3z"/></svg>')


def build(fields: dict[str, str]) -> tuple[bytes, str]:
    from skeleton.app.creator_design import document
    from skeleton.app.creator_workshops import FRONTIER
    from skeleton.app.frontier_player import GODOT, PAGE, PROJECT, SCENE, SCRIPT

    _validate(fields)
    game, files = _project(fields)
    source = _encode(game)
    script = SCRIPT.replace("@DATA@", source.replace("<", r"\u003c"))
    digest = b64encode(sha256(script.encode()).digest()).decode("ascii")
    page = PAGE.replace("@TITLE@", escape(game["title"])).replace("@HASH@", digest)
    page = page.replace("@GUIDE@", _GUIDE).replace("@SCRIPT@", script)
    files.update({"design.json": _encode(document(FRONTIER, fields)),
                  "index.html": page, "project.godot": PROJECT, "main.tscn": SCENE,
                  "main.gd": GODOT, "campaign.json": source, "guide.svg": _GUIDE,
                  "PLAY.txt": (
                      "Open index.html or import project.godot in Godot 4 and press F5.\n"
                      "Use arrow keys or WASD. Reach the gold signal, then the mint gate.\n"
                      "Collect diamonds for extra points. Red storms cost two extra fuel.\n"
                      "Choose a chapter with 1, 2 or 3 after a crossing.\n"
                      "H shows a route. U undoes one move. R retries this chapter. N starts over.\n"
                      "Studio route receipts describe the reference tile paths.\n")})
    buf = BytesIO()
    with ZipFile(buf, "w") as z:
        for name, text in sorted(files.items()):
            member = ZipInfo(name)
            member.create_system = 3
            member.external_attr = 0o100644 << 16
            z.writestr(member, text.encode(), compress_type=ZIP_DEFLATED)
    forks = sum(len(ch["exits"]) > 1 for ch in game["chapters"])
    return buf.getvalue(), (
        f"{game['title']}\n{fields['terrain'].replace('_', ' ').title()} · Seed {fields['seed']}\n"
        f"6 authored chapters · {forks} {'fork' if forks == 1 else 'forks'} · 12 verified route segments\n\n"
        "Collect the gold signal and reach the mint gate. Explore side paths for diamonds. "
        "Press H for a route. Play in your browser or import project.godot in Godot 4."
    )


def standalone(payload: bytes) -> bytes:
    from skeleton.app.creator_design import replay
    from skeleton.app.creator_workshops import FRONTIER

    return replay(payload, expected=FRONTIER)[2]
