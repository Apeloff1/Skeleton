"""Sky Atlas workshop. Derive the browser voyage from canonical campaign sessions."""
from __future__ import annotations

from hashlib import sha256
from io import BytesIO
import json
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


def options() -> list:
    from skeleton.jeeves.game_frontier_expedition_controllers import controller_profiles

    return [
        ("islands", "Islands", (5, 9), "7"),
        ("controller", "Godot controls", tuple(p.profile_id for p in controller_profiles()), "dual_stick"),
        ("detail", "Rock detail (%)", (0, 100), "40"),
        ("foliage", "Foliage (%)", (0, 100), "65"),
        ("shadow", "Shadow (%)", (0, 100), "70"),
        ("navigation", "Chart aids", ("guided", "compass", "expert"), "compass"),
        ("seed", "World seed", (0, 99999), "84"),
    ]


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _voyages(game):
    from skeleton.game.production_campaign_acceptance import accept_original_campaign
    from skeleton.jeeves.game_frontier_expedition import find_route
    from skeleton.jeeves.game_frontier_expedition_session import ProductionInput, ProductionSession

    world, player, story, quests = (game[k] for k in ("world", "player", "story", "questbook"))
    points = {p.waypoint_id: p for p in world.waypoints}
    edges = {e.edge_id: e for e in world.edges}
    journals, voyages = [], []
    for oath in (*story.scenes[0].choices, None):
        run = ProductionSession(world, player, story, quests)
        steps = []

        def sail(target):
            if run.game.position == target:
                return
            path = find_route(world, player, target, start=run.game.position)
            for key in path.edge_ids:
                start = run.game.position
                run.submit(ProductionInput("gameplay", "travel", key))
                end = run.game.position
                steps.append(dict(start=start, target=end, mode=edges[key].mode.replace("_", " "),
                                  metres=round(edges[key].length_m), stamina=run.game.stamina,
                                  altitude=round(points[end].altitude_m)))

        if oath:
            for scene in story.scenes:
                sail(scene.waypoint)
                choice = oath if scene == story.scenes[0] else scene.choices[0]
                run.submit(ProductionInput("dialogue", scene_id=scene.scene_id, choice_id=choice.choice_id))
                if scene != story.scenes[0]:
                    steps.append(dict(start=run.game.position, speaker=scene.speaker.replace("_", " "),
                                      line=scene.opening, reply=choice.spoken_line))
        if not run.game.won:
            sail(world.destinations[0])
        journals.append(run.snapshot())
        voyages.append(dict(promise=oath.spoken_line if oath else "I will follow the wind alone.",
                            ending=run.ending()["title"], steps=steps, receipt=run.head))
    report = accept_original_campaign(world, player, story, quests, journals)
    if (len(report["verified_sessions"]) != len(voyages)
            or report["authored_endings"] != report["earned_endings"]):
        raise ValueError("incomplete Sky Atlas replay")
    chart = dict(points={k: [round(v.x_m, 2), round(v.y_m, 2)] for k, v in points.items()},
                 routes=[[e.source, e.target] for e in world.edges], start=world.arrival,
                 intro=story.scenes[0].opening, voyages=voyages)
    return chart, journals, report


def build(fields: dict[str, str]) -> tuple[bytes, str]:
    from skeleton.app.creator_design import _validate, document
    from skeleton.app.creator_workshops import SKY
    from skeleton.jeeves.game_frontier_expedition_assets import VisualDesign
    from skeleton.jeeves.game_frontier_expedition_campaign import compile_original_campaign

    _validate(SKY, fields)
    seed, count = int(fields["seed"]), int(fields["islands"])
    design = document(SKY, fields)
    # The native game and the browser chart share a world irrespective of display aids.
    brief = _json(dict(project="sky_atlas", seed=seed, islands=count))
    game = compile_original_campaign(
        "sky_atlas", gdd_digest=sha256(brief.encode()).hexdigest(), seed=seed, islands=count,
        controller_id=fields["controller"], visual_design=VisualDesign(
            seed=seed, detail_scale=int(fields["detail"]) / 100,
            foliage_density=int(fields["foliage"]) / 100, shadow_strength=int(fields["shadow"]) / 100,
        ),
    )
    chart, journals, report = _voyages(game)
    chart.update(seed=seed, aid=fields["navigation"])
    from skeleton.app.sky_player import browser
    data = {**game["files"], "design.json": _json(design), "index.html": browser(chart),
            "voyages.json": _json(journals), "replay-check.json": _json(report)}
    result = BytesIO()
    with ZipFile(result, "w") as archive:
        for name, text in sorted(data.items()):
            entry = ZipInfo(name)
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, text, compress_type=ZIP_DEFLATED)
    manifest = game["manifest"]
    return result.getvalue(), (
        f"Sky Atlas   /   {count} islands   /   Seed {seed}\n"
        f"{len(report['earned_endings'])} endings replayed   /   {manifest['unique_game_assets']} assets\n"
        f"{manifest['dragon_verified_route_checks']} Dragon route checks\n\n"
        "Choose a promise and follow the chart in index.html. Import project.godot in Godot 4 "
        "to explore freely. Native device checks and release approval remain open."
    )


def standalone(payload: bytes) -> bytes:
    from skeleton.app.creator_design import replay
    from skeleton.app.creator_workshops import SKY
    return replay(payload, expected=SKY)[2]
