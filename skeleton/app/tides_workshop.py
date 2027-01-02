"""Tides. Deterministic sailing course with offline browser and native players."""
from __future__ import annotations

from dataclasses import replace
from hashlib import sha256
from io import BytesIO
import json
import math
import random
import re
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


# Forward speed, maximum lateral speed and rudder acceleration in mm per tick.
_HULL = {"skiff": (245, 226, 28), "cutter": (282, 201, 18), "catamaran": (332, 232, 15)}
# Maximum half-width, number of attempts.
_LEVEL = {"training": (5100, 6), "patrol": (3670, 4), "gale": (2310, 2)}
_LENGTH = {"sprint": 5, "passage": 9, "voyage": 14}
_COAST = {"fjord": ("Larch Sound", 6), "atoll": ("Glasswater Cay", 28), "volcanic": ("Cinder Reach", 19)}
_WEATHER = {"breeze": (.17, .0007, 0), "gusts": (.37, .002, 0), "squall": (.69, .004, 18)}
_SKY = {
    "daybreak": (1.5, "748ec1", "ffdbba", "246890", "ffe5bc"),
    "noon": (6, "348bd2", "c7f1f9", "147497", "fffae6"),
    "sunset": (11.5, "694e91", "ffaf85", "384f83", "ffd896"),
    "midnight": (18, "0a1536", "3a6694", "102b54", "dbf1ff"),
}
_SAIL = {"coral": "ff654b", "amber": "ffb729", "mint": "2ee5aa", "indigo": "858aff"}


def options() -> list:
    return [
        ("coast", "Coastline", tuple(_COAST), "fjord"),
        ("sky", "Light", tuple(_SKY), "sunset"),
        ("weather", "Wind", tuple(_WEATHER), "gusts"),
        ("hull", "Boat", tuple(_HULL), "skiff"),
        ("length", "Course", tuple(_LENGTH), "sprint"),
        ("difficulty", "Difficulty", tuple(_LEVEL), "training"),
        ("sail", "Sail color", tuple(_SAIL), "coral"),
        ("seed", "Seed", (0, 99999), "84"),
    ]


def _validate(fields):
    if type(fields) is not dict or set(fields) != {k for k, *_ in options()}:
        raise ValueError("complete Tides settings required")
    for key, _, choices, _ in options():
        val = fields[key]
        if type(val) is not str or not (re.fullmatch("0|[1-9][0-9]{0,4}", val)
                                       if key == "seed" else val in choices):
            raise ValueError("invalid Tides setting")


def _ocean(fields, count, rng):
    """Sample the in-game boundary layer, coastal water and light at launch."""
    from skeleton.frontier_body.shoreline import step_coastal_liquid
    from skeleton.frontier_weather import build_boundary_layer, reference_boundary_spec, step_turbulence
    from skeleton.jeeves.game_frontier import compile_frontier_scene
    from skeleton.jeeves.game_frontier_dynamics import Cloud, WindField, WindLayer, WindVector, WorldAxis
    from skeleton.jeeves.game_frontier_ecosystem import AirConditions, CelestialCycle, LiquidGrid
    from skeleton.jeeves.game_frontier_lighting import LightSource, SurfaceSample
    from skeleton.jeeves.game_frontier_production import (
        AnimationClip, AnimationKeyframe, Bone, BonePose, CharacterSkeleton, Percept, Vec3,
    )
    seed = int(fields["seed"])
    wind, fog, rain = _WEATHER[fields["weather"]]
    temp = _COAST[fields["coast"]][1]
    hour = _SKY[fields["sky"]][0]
    air = AirConditions(0, temp, .8, fog, rain)
    slope = rng.choice((-1, 1)) * rng.uniform(.48, 1.15)
    # Use a lower, smoother ridge around a coral lagoon.
    ridge = {"atoll": .33, "volcanic": 1.6, "fjord": 1.1}[fields["coast"]]
    base = reference_boundary_spec()
    wind_spec = replace(base, seed=seed, direction_x=slope, direction_y=1,
                        terrain_m=tuple(z * ridge for z in base.terrain_m),
                        friction_velocity_m_s=wind, air=air)
    boundary = build_boundary_layer(wind_spec)
    field = WindField((WindLayer(0, WindVector(boundary.velocity_u[0][3], boundary.velocity_v[0][3]),
                                  turbulence_mps=wind*7, cell_size_m=45),), seed=seed)
    pose = BonePose(Vec3(0, 0, 0))
    mast = Bone("mast", -1, Vec3(0, 0, .25), Vec3(0, 0, 5.1), .075)
    amplitude = .16 if fields["coast"] == "atoll" else .65
    water = LiquidGrid(6, 4, 2, (-3.,) * 24, tuple(3 + rng.uniform(-.08, .08) for _ in range(24)))
    scene = compile_frontier_scene(
        world_axes=WorldAxis(seed, .6, .85, temp / 35, ridge / 2, 0, wind),
        cell_x=0, cell_y=0, wind_field=field, clouds=(Cloud("bank", 1, 6, 50, wind),),
        time_s=0, delta_s=1/30, skeleton=CharacterSkeleton((mast,)),
        animation=AnimationClip("rig", (AnimationKeyframe(0, (pose,)), AnimationKeyframe(1000, (pose,)))),
        animation_time_ms=0, era="fixed_3d", fps=30, air_conditions=air,
        evidence=(Percept("mast", "object", True, 6, .9, sha256(repr(mast).encode()).hexdigest()),),
        world_goal_kind="object", available_actions=("inspect", "interact"),
        celestial_cycle=CelestialCycle(hour, moon_phase_cycles=rng.random(), lunar_amplitude_m=amplitude),
        liquid_grid=water,
        lighting_surfaces=(SurfaceSample("sea", Vec3(0, 0, 0), Vec3(0, 0, 1), wetness=1),),
        light_sources=(LightSource("orb", Vec3(5, 8, 12), 30 if hour == 18 else 480, 1.5),),
    )
    m = scene.manifest
    if not m["realism_audit"]["reference_checks_passed"]:
        raise ValueError("Frontier environment check failed")
    tide = m["tides"]
    sea = step_coastal_liquid(grid=water, shore_column=1.5 - tide["water_height_m"], delta_s=1/30)
    if sea.volume_error_m3 > sea.epsilon_m3:
        raise ValueError("coastal water check failed")
    result = []
    for i in range(count):
        step = step_turbulence(boundary, dt_s=1/30)
        boundary = step.field
        gust = field.sample(0, i * 45, 0, i * 5)
        # Convert windage and tidal set to millimetres of leeway per physics tick.
        east = (boundary.velocity_u[i % 8][3] + gust.east_mps) * .5
        north = (boundary.velocity_v[i % 8][3] + gust.north_mps) * .5
        leeway = round(east * m["atmosphere"]["density_kg_m3"] * 4 + tide["rise_rate_m_s"] * 35000)
        result.append(dict(east=round(east, 2), north=round(north, 2),
                           drift=max(-46, min(46, leeway)), drive=round(north * 7)))
    report = dict(scene=m, scene_sha256=scene.manifest_digest, displacement_m3=sea.displaced_volume_m3,
                  volume_error_m3=sea.volume_error_m3, depth_m=sea.grid.water_depth_m,
                  max_error_m3=sea.epsilon_m3, wind=result)
    return scene, report


def _verify(game):
    """Generate a playable input trace at cruising trim. Keep only player commands."""
    x = pos = rudder = score = 0
    route = []
    results = []
    for gate in game["gates"]:
        while pos < gate["z"]:
            # Aim ahead to compensate for rudder inertia.
            err = gate["x"] - x - (rudder + gate["drift"]) * 5
            steer = 1 if err > 200 else -1 if err < -200 else 0
            route.append("L.R"[steer+1])
            delta = steer * game["turn"] - rudder
            rudder += max(-game["accel"], min(game["accel"], delta))
            x = max(-16000, min(16000, x + rudder + gate["drift"]))
            pos += game["speed"] + gate["drive"]
        distance = abs(x - gate["x"])
        if distance > gate["width"]:
            raise ValueError("Tides course failed steering check")
        score += 100 + (30 if distance <= 900 else 0)
        results.append(dict(tick=len(route), x=x, distance=distance, score=score))
    return dict(ticks=len(route), steps="".join(route), crossings=results, score=score)


def _project(fields):
    from .tides_models import build_models

    rng = random.Random(int(fields["seed"]))
    count = _LENGTH[fields["length"]]
    scene, evidence = _ocean(fields, count, rng)
    speed, turn, accel = _HULL[fields["hull"]]
    width, lives = _LEVEL[fields["difficulty"]]
    title = _COAST[fields["coast"]][0]
    _, top, horizon, water, sun = _SKY[fields["sky"]]
    x = z = 0
    gates = []
    for i, flow in enumerate(evidence["wind"]):
        depth = evidence["depth_m"][i % 4 * 6 + 3]
        opening = width + round((depth - 3) * 200)
        target = rng.choice((-1, 1)) * rng.randint(38, 92) * 100
        x = max(x-12000, min(x+12000, target))
        z += rng.randint(43, 52) * 1000
        gates.append(dict(z=z, x=x, width=opening, **flow))
    sea = scene.manifest
    game = dict(title=title, settings=fields, speed=speed, turn=turn, accel=accel, lives=lives, gates=gates,
                top=top, horizon=horizon, water=water, sun=sun, sail=_SAIL[fields["sail"]],
                visibility=min(190, round(sea["atmosphere"]["visibility_m"])),
                tide=round(sea["tides"]["water_height_m"], 2),
                shine=round(sea["ray_lighting"][0]["rgb"][0], 3),
                waves=round(_WEATHER[fields["weather"]][0] * .38, 3))
    models = build_models(game, scene)
    game["islands"] = [
        [side * rng.randint(26, 37), k * 21 + rng.randint(-5, 5), rng.randint(0, 2)]
        for k in range(-1, z // 21000 + 5) for side in (-1, 1)
    ]
    return game, models, evidence


def _bytes(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def build(fields: dict[str, str]) -> tuple[bytes, str]:
    _validate(fields)
    from .creator_design import document
    from .tides_player import browser
    from .tides_native import PROJECT, SCENE, GODOT

    game, models, evidence = _project(dict(fields))
    proof = _verify(game)
    game_data = _bytes(game)
    proof["course_sha256"] = sha256(game_data).hexdigest()
    data = {
        "design.json": _bytes(document("Tides", fields)), "course.json": game_data,
        "models.json": _bytes(models), "ocean.json": _bytes(evidence), "route.json": _bytes(proof),
        "project.godot": PROJECT.encode(), "main.tscn": SCENE.encode(), "main.gd": GODOT.encode(),
        "PLAY.txt": _PLAY.encode(), "index.html": browser(game, models),
    }
    output = BytesIO()
    with ZipFile(output, "w") as package:
        for name, raw in sorted(data.items()):
            entry = ZipInfo(name)
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            package.writestr(entry, raw, compress_type=ZIP_DEFLATED)
    return output.getvalue(), (
        f"{game['title']}   /   {fields['hull'].title()}   /   Seed {fields['seed']}\n"
        f"{len(game['gates'])} rescues over {game['gates'][-1]['z']//1000} m   /   {game['lives']} attempts\n"
        f"{fields['weather'].title()}   /   Tide {game['tide']:+.2f} m\n"
        f"Verified run {proof['ticks']/30:.1f} s   /   {proof['score']} points\n\n"
        "Steer between every pair of buoys. Hold A or D to turn and W or S for speed. "
        "The ZIP contains the browser game, a Godot 4 project and the route replay."
    )


def standalone(payload: bytes) -> bytes:
    from .creator_design import replay
    return replay(payload, expected="Tides")[2]


_PLAY = """TIDES
Open index.html offline or import project.godot into Godot 4 and press F5.
Steer through each pair of buoys to pick up a drifting crew. Earn 100 points
per rescue, 30 for the center line, and 20 for crossing at full sail.
Missing a rescue costs an attempt. You resume at the previous checkpoint.
A / D or arrow keys turn. W sets full sail and S slows you down.
Space starts or pauses. R restarts. H toggles the alignment guide.

The two games use the same course, models and 30 Hz simulation. The HTML
stores its own copy. Reopen design.json in Skeleton to regenerate both.
Include *.json in the non-resource filter when exporting from Godot.
route.json records a successful run at cruising speed. Use L for port,
R for starboard and . for a neutral rudder, one character per tick.
ocean.json contains simulated weather and tide data for this game only.
"""
