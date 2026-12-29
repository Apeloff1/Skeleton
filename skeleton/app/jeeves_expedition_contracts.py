"""Optional, deterministic room objectives for Signal Deep."""
from __future__ import annotations

import json

from skeleton.jeeves.studio.boss_door import BossDoor
from skeleton.jeeves.studio.boss_phase_expander import expand_phases
from skeleton.jeeves.studio.collectible import Collectible
from skeleton.jeeves.studio.daily_challenge import DailyChallenge
from skeleton.jeeves.studio.difficulty_preset import DifficultyPreset
from skeleton.jeeves.studio.hazard_optical_tick import tick_hazard
from skeleton.jeeves.studio.loot_optical_gate import gate_loot
from skeleton.jeeves.studio.loot_table import LootTable
from skeleton.jeeves.studio.puzzle_lock import PuzzleLock


# Direct choices use the same targets as the seeded studio challenge.
_TARGETS = {"speedrun": 120, "no_damage": 0, "salvage_rush": 60, "high_optical": .96, "boss_only": 1}
CONTRACTS = ("classic", "seeded", *_TARGETS)


def turn_limit(path_length: int, difficulty: float, speed: float) -> int:
    return round((path_length + 12 / difficulty) * speed)


def _markers(cells: list[int], count: int) -> list[int]:
    """Spread markers over first visits so returning to an old tile is harmless."""
    if len(cells) < count:
        raise ValueError("not enough distinct objective cells")
    return [cells[(2 * i + 1) * len(cells) // (2 * count)] for i in range(count)]


def plan_contract(game: dict, room: dict, index: int, path: list[int]) -> dict:
    """Bind a contract to this room's safe path without changing the map."""
    settings, optical = game["settings"], game["optical"]
    kind = settings["contract"]
    if kind == "seeded":
        challenge = DailyChallenge(settings["seed"] + 7919 * index).generate()
        kind, target, multiplier = challenge["kind"], challenge["target"], challenge["reward_mult"]
    elif kind in _TARGETS:
        target = _TARGETS[kind]
        multiplier = 1.5 if kind == "high_optical" else 1.2
    else:
        raise ValueError("unknown expedition contract")
    rarity = gate_loot(optical)
    if not rarity["ok"]:
        raise ValueError("ineligible expedition signal")
    # The normal exit chest stays intact. The contract pays a separate premium.
    bonus = round(room["chest"] * (multiplier - 1)) + {
        "uncommon": 5, "rare": 10, "epic": 15,
    }[rarity["rarity"]]
    spec = {"kind": kind, "bonus": bonus, "rarity": rarity["rarity"]}
    blocked = {room["start"], room["exit"], room["rune"]}
    cells = list(dict.fromkeys(pos for pos in path if pos not in blocked))

    if kind == "speedrun":
        # Interpret the studio pace target as a percentage of the route length.
        ceiling = (len(room["route"]) * target + 99) // 100
        difficulty = DifficultyPreset().apply(settings["difficulty"])
        turns = min(ceiling, turn_limit(len(path), difficulty, game["modifiers"]["speed"]))
        spec.update(target=turns, goal=f"Reach the exit in {turns} moves or fewer.")
    elif kind == "no_damage":
        spec.update(target=target, goal="Stay at full health. Any hit ends the attempt.")
    elif kind == "salvage_rush":
        table = LootTable().roll(optical, count=3)
        if not table["ok"]:
            raise ValueError("missing salvage drops")
        spec.update(target=target, cells=_markers(cells, table["count"]),
                    values=[item["value"] for item in table["items"]],
                    goal=f"Gather {target} loot points in this room before exiting.")
    elif kind == "high_optical":
        threshold = round(target * 100)
        spec.update(target=threshold, cells=_markers(cells, 3),
                    start_signal=round(optical * 100) - 10, gain=9,
                    goal=f"Restore {threshold}% signal. Each ◇ adds 9 percentage points.")
    else:
        phases = expand_phases(settings["era"], optical)
        backlash = tick_hazard(room["spikes"], optical)
        if not (phases["ok"] and backlash["ok"] and target == 1):
            raise ValueError("invalid boss encounter")
        count = len(phases["phases"])
        damage = max(1, round(backlash["applied"]))
        spec.update(target=count, cells=_markers(cells, count), phases=phases["phases"], backlash=damage,
                    goal=f"Break the sentinel seals in order, 1 to {count}. A wrong seal costs {damage} HP.")
    return spec


def add_contracts(game: dict) -> None:
    if game["settings"].get("contract", "classic") == "classic":
        return
    w = game["width"]
    offsets = {"U": -w, "D": w, "L": -1, "R": 1}
    for index, room in enumerate(game["rooms"]):
        path = [room["start"]]
        for direction in room["route"]:
            path.append(path[-1] + offsets[direction])
        spec = plan_contract(game, room, index, path)
        room["contract"] = spec
        if spec["kind"] == "speedrun":
            room["turns"] = spec["target"]
        elif spec["kind"] == "salvage_rush":
            for pos, amount in zip(spec["cells"], spec["values"], strict=True):
                room["loot"][pos] = max(room["loot"].get(pos, 0), amount)


def replay_contract(game: dict, room: dict, index: int, path: list[int], haul: int) -> dict:
    """Replay the objective from visited tiles and the room's actual loot."""
    if game["settings"].get("contract", "classic") == "classic":
        if "contract" in room:
            raise ValueError("unexpected room contract")
        return {}
    spec = plan_contract(game, room, index, path)
    if json.dumps(spec, sort_keys=True) != json.dumps(room.get("contract"), sort_keys=True):
        raise ValueError("room contract differs from the planned challenge")

    kind, target = spec["kind"], spec["target"]
    # The route checker has already excluded spikes, walls and enemy tiles.
    if kind == "no_damage":
        achieved = 0
        complete = achieved == target
    elif kind == "speedrun":
        achieved = len(path) - 1
        complete = achieved <= target == room["turns"]
    elif kind == "salvage_rush":
        achieved = haul
        complete = haul >= target
    elif kind == "high_optical":
        shards = {i: Collectible(str(i), spec["gain"] / 100) for i in spec["cells"]}
        gain = sum(shards[pos].collect() for pos in path if pos in shards)
        achieved = min(100, spec["start_signal"] + round(gain * 100))
        complete = achieved >= target
    else:
        lock = PuzzleLock(spec["cells"])
        defeated = False
        for pos in path:
            if pos in spec["cells"] and pos not in lock.progress:
                defeated = lock.input(pos)
        achieved = len(lock.progress)
        complete = defeated and BossDoor().check(achieved, target)
    if not complete:
        raise ValueError("route failed the expedition contract")
    return {"kind": kind, "achieved": achieved, "target": target, "bonus": spec["bonus"]}
