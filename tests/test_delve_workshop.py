"""Delve's play layer must agree with the canonical dungeon, economy and proofs."""
from __future__ import annotations

from hashlib import sha256
from io import BytesIO
import json
from zipfile import ZipFile

import pytest

from skeleton.app import delve_workshop as workshop


def settings(**overrides):
    return {**{k: default for k, _, _, default in workshop.options()}, **overrides}


@pytest.mark.parametrize("change", [
    {"seed": "00"}, {"seed": "00084"}, {"seed": "-1"}, {"seed": "100000"}, {"seed": 1},
    {"terrain": "<script>"}, {"layout": "custom"}, {"locks": "4"}, {"palette": None},
    {"treasure": "free"}, {"extra": "unknown"},
])
def test_generator_rejects_invalid_controls(change):
    with pytest.raises(ValueError):
        workshop.build(settings(**change))


def test_project_is_portable_and_tamper_evident(tmp_path):
    from skeleton.app.creator_design import load
    from skeleton.app.creator_workshops import DELVE

    fields = settings()
    payload, summary = workshop.build(fields)
    assert "Jade Vault" in summary
    assert workshop.build(dict(reversed(list(fields.items()))))[0] == payload
    assert workshop.build(settings(seed="99999"))[0] != payload
    with ZipFile(BytesIO(payload)) as z:
        assert z.testzip() is None and z.read("index.html") == workshop.standalone(payload)
        assert b"main.tscn" in z.read("project.godot")
        assert b"game.json" in z.read("main.gd")
        proof = json.loads(z.read("proof.json"))
        assert proof["plan_sha256"] == sha256(z.read("plan.json")).hexdigest()
        assert proof["game_sha256"] == sha256(z.read("game.json")).hexdigest()
        z.extract("design.json", tmp_path)
    assert load(tmp_path / "design.json") == (DELVE, fields)
    with pytest.raises(ValueError):
        workshop.standalone(payload + b"trailing data")


@pytest.mark.parametrize("method", ["graph", "bsp"])
@pytest.mark.parametrize("size", ["crypt", "vault", "citadel"])
@pytest.mark.parametrize("index", [0, 1, 2])
def test_seeded_routes_are_winnable_and_match_source(method, size, index):
    from skeleton.forge.ai_builder.procgen import check_procgen
    from skeleton.forge.validator import Severity

    values = settings(layout=method, size=size, terrain=("karst", "caldera", "atoll")[index],
                      difficulty=("story", "daring", "peril")[index], seed=("0", "498", "99999")[index],
                      locks=str(index+1), treasure="scarce" if index == 0 else "bountiful")
    game, docs = workshop._project(values)
    proof = docs["proof.json"]
    plan = docs["plan.json"]
    meta = plan["procgen"]
    assert not any(p.severity == Severity.ERROR for p in check_procgen(plan))
    assert meta["layout"]["method"] == method and meta["solution"]["solvable"]
    assert proof["rooms_check"]["completable"] and not proof["rooms_check"]["softlocked"]
    assert proof["tile_check"]["ok"] and not proof["tile_check"]["unreached_rooms"]
    assert meta["terrain"]["receipt"] == docs["terrain.json"]["receipt"]
    width = game["width"]
    assert len(game["tiles"]) == width * game["height"]
    for symbol, tile in zip("".join(meta["layout"]["tiles"]), game["tiles"], strict=True):
        assert tile in range(len(game["colors"])) and (tile == 0) == (symbol == "#")
    assert len(game["doors"]) == len(game["keys"]) == index+1
    assert meta["locks_requested"] == len(meta["locks"]) == len(game["doors"])
    enemies = {e["pos"]: e for e in game["encounters"]}
    coins = {c["pos"]: c["value"] for c in game["coins"]}
    assert set(e["id"] for e in game["encounters"]) == {e["id"] for e in plan["encounters"]}
    assert "boss" in enemies[game["goal"]]["id"]
    locations = [game["start"], *game["doors"], *game["keys"], *enemies, *coins]
    assert len(locations) == len(set(locations)) and all(game["tiles"][p] for p in locations)
    loot = docs["loot.json"]
    assert sum(coins.values()) == loot["total"] > 0
    prices = {x["item_id"]: x["value"] for x in loot["catalog"]}
    for c in game["coins"]:
        assert c["value"] == sum(prices[d["item"]] * d["qty"] for d in loot["rooms"][c["room"]]["drops"])
    route = game["route"]
    assert route == proof["route"] and route[0] == game["start"] and route[-1] == game["goal"]
    hp, light, points = game["hp"], game["torch"], 0
    for a, b in zip(route, route[1:]):
        assert abs(a // width - b // width) + abs(a % width - b % width) == 1
        assert game["tiles"][b]
        light -= 1
        hp -= enemies.pop(b, {}).get("damage", 0)
        points += coins.pop(b, 0)
        assert hp > 0 and light >= 0
    for key, door in zip(game["keys"], game["doors"]):
        assert route.index(key) < route.index(door)
        points += 100
    assert proof["light_remaining"] == light and proof["hp_remaining"] == hp
    assert proof["score"] == points + 200 + hp


def test_independent_controls_and_broken_exit_detection():
    game, data = workshop._project(settings())
    variant, other = workshop._project(settings(palette="glacier", difficulty="peril", treasure="scarce"))
    assert game["route"] == variant["route"] and game["tiles"] == variant["tiles"]
    assert game["colors"] != variant["colors"]
    assert game["hp"] > variant["hp"] and game["torch"] > variant["torch"]
    assert data["loot.json"]["total"] > other["loot.json"]["total"]
    plan = data["plan.json"]
    next(level for level in plan["levels"] if level["id"] == plan["start_level"])["exits"] = []
    with pytest.raises(ValueError):
        workshop._room_check(plan)
