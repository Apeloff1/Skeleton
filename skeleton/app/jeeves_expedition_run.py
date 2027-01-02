"""Portable Signal Deep checkpoints. Recreate the world and replay only moves."""
from __future__ import annotations

from hashlib import sha256
import json
import re

from skeleton.jeeves.studio.achievement_optical_tracker import track_milestones
from skeleton.jeeves.studio.bestiary import Bestiary
from skeleton.jeeves.studio.codex import Codex
from skeleton.jeeves.studio.ending_sequencer import EndingSequencer
from skeleton.jeeves.studio.lore_entry import LoreEntry
from skeleton.jeeves.studio.progress_tracker import ProgressTracker
from skeleton.jeeves.studio.replay_recorder import ReplayRecorder
from skeleton.jeeves.studio.statistics import Statistics

SCHEMA = "skeleton.expedition.run.v1"
MAX_MOVES = 8192


def source(game):
    return json.dumps(game, sort_keys=True, separators=(",", ":")).replace("<", "\\u003c")


def fields_for(game):
    return {k: str(v) for k, v in {"contract": "classic", **game["settings"]}.items()}


def checkpoint(game, moves):
    return dict(schema=SCHEMA, project=sha256(source(game).encode()).hexdigest(),
                settings=fields_for(game), moves=moves)


def from_fields(fields):
    from skeleton.app import creator_design, creator_desktop, jeeves_studio_tools

    creator_design._validate(creator_desktop.JEEVES, fields)
    settings = dict(fields)
    for k in ("rooms", "seed", "signal"):
        settings[k] = int(settings[k])
    if settings["contract"] == "classic":
        del settings["contract"]
    return jeeves_studio_tools._build(settings)


def decode_run(raw):
    from skeleton.app.creator_design import LIMIT
    from skeleton.jeeves.native_fabric.laptop_ops.strict_json import decode

    data = decode(raw, maximum=LIMIT)
    if type(data) is not dict or set(data) != {"schema", "project", "settings", "moves"}:
        raise ValueError("expected a Signal Deep run")
    if (data["schema"] != SCHEMA or type(data["moves"]) is not str
            or type(data["settings"]) is not dict or type(data["project"]) is not str):
        raise ValueError("invalid run fields")
    game = from_fields(data["settings"])
    if data != checkpoint(game, data["moves"]):
        raise ValueError("run belongs to a different expedition")
    return game, data["moves"], verify(game, data["moves"])


def load(path):
    from skeleton.app.creator_design import _read, LIMIT

    return decode_run(_read(path, ".json", LIMIT))


def verify(game, moves):
    """Check a possibly unfinished trail independently of either player."""
    if (type(moves) is not str or len(moves) > MAX_MOVES
            or re.fullmatch("[UDLR]*", moves) is None):
        raise ValueError("invalid move log")
    rooms = game["rooms"]
    width = game["width"]
    offsets = {"U": -width, "D": width, "R": 1, "L": -1}
    stats, seen, journal = Statistics(), Bestiary(), Codex()
    log = ReplayRecorder()
    progress = ProgressTracker(len(rooms))
    entrances = []
    index = score = 0
    ending = ""
    cleared = []
    while True:
        room = rooms[index]
        entrances.append(dict(room=index + 1, move=log.length(), score=score, name=room["name"]))
        journal.add(LoreEntry(room["name"]).unlock())
        pos, left, hp, key, haul, phase = room["start"], room["turns"], 100, False, 0, 0
        task = room.get("contract", {})
        kind = task.get("kind")
        signal = task.get("start_signal", 0)
        taken = set()
        while log.length() < len(moves):
            direction = moves[log.length()]
            dest = pos + offsets[direction]
            if (not 0 <= dest < len(room["tiles"]) or room["tiles"][dest] == 1
                    or abs(pos % width - dest % width) + abs(pos // width - dest // width) != 1):
                raise ValueError("move blocked")
            if dest == room["exit"]:
                if (not key or (kind == "salvage_rush" and haul < task["target"])
                        or (kind == "high_optical" and signal < task["target"])
                        or (kind == "boss_only" and phase < task["target"])):
                    raise ValueError("exit locked")
            log.record(direction, {"room": index, "cell": dest})
            pos = dest
            left -= 1
            key = key or pos == room["rune"]
            fresh = pos not in taken
            enemy = fresh and pos in room["enemies"]
            if enemy:
                seen.encounter("Guard")
            hit = room["spikes"] if room["tiles"][pos] == 2 else room["enemies"][pos] if enemy else 0
            if kind == "boss_only" and pos in task["cells"]:
                seal = task["cells"].index(pos)
                if seal == phase:
                    phase += 1
                    progress.advance_boss(phase, phase == task["target"])
                    if progress.boss_defeated:
                        stats.inc("bosses")
                        seen.encounter("Sentinel")
                elif seal > phase:
                    hit = task["backlash"]
            hp = max(0, hp - hit)
            if hit and kind == "no_damage":
                ending = "Contract failed"
                break
            if not hp:
                stats.inc("deaths")
                ending = "Suit offline"
                break
            if fresh:
                taken.add(pos)
                if kind == "high_optical" and pos in task["cells"]:
                    signal = min(100, signal + task["gain"])
                if pos in room["loot"]:
                    progress.clear_pack()
                    score += room["loot"][pos]
                    haul += room["loot"][pos]
            if pos == room["exit"]:
                score += room["chest"] + task.get("bonus", 0)
                progress.clear_room()
                cleared.append({"room": index + 1, "score": score, "hp": hp, "moves_left": left})
                if index == len(rooms) - 1:
                    ending = "Extracted"
                    stats.inc("extracts")
                break
            if not left:
                ending = "Out of moves"
                break
        if ending or pos != room["exit"]:
            break
        index += 1
    if log.length() != len(moves):
        raise ValueError("moves after terminal state")
    # Room completion is independent of optional boss challenges. Avoid using
    # the tracker's fixed five-phase weighting for these variable contracts.
    counts = stats.get()
    counts["packs"] = progress.packs_cleared
    milestones = track_milestones(game["optical"], progress.packs_cleared)["unlocked"]
    if ending == "Extracted":
        ending_card = EndingSequencer().select(score, game["optical"], len(cleared) * 10, True)
    else:
        ending_card = None
    return dict(room=index + 1, score=score, hp=hp, remaining=left, moves=log.length(), cell=pos,
                rune=key, phase=phase, signal=signal, ending=ending, cleared=cleared, counts=counts,
                entrances=entrances, rooms_cleared=progress.rooms_cleared,
                locations=journal.all(), encountered=sorted(seen.seen), medals=milestones, epilogue=ending_card)
