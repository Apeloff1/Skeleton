"""Build and replay a self-contained Jeeves Studio expedition."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import random
from pathlib import Path
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

from skeleton.app.jeeves_expedition_contracts import (
    CONTRACTS, add_contracts, replay_contract, turn_limit,
)

SIZES = {"compact": (11, 11), "standard": (15, 11), "wide": (19, 13)}
KITS = {"guard": ["tough"], "runner": ["swift", "keen"],
        "seer": ["swift", "keen", "optical_attune"]}
ERAS = {"crystal": "#62f4c5", "ash": "#ffb86b", "void": "#b4a2ff"}
DIFFICULTIES = ("easy", "normal", "hard", "ash")


def add_expedition_parser(sub) -> None:
    parser = sub.add_parser("expedition", allow_abbrev=False,
                            help="preview or build a playable offline Jeeves expedition")
    parser.add_argument("--seed", type=int, default=84, help="0 through 2147483647")
    parser.add_argument("--rooms", type=int, default=4, help="1 through 10")
    parser.add_argument("--size", choices=SIZES, default="standard")
    parser.add_argument("--era", choices=ERAS, default="crystal")
    parser.add_argument("--difficulty", choices=DIFFICULTIES, default="normal")
    parser.add_argument("--kit", choices=KITS, default="runner")
    parser.add_argument("--contract", choices=CONTRACTS, default="classic",
                        help="require a room objective for bonus points, or seeded to mix objectives")
    parser.add_argument("--signal", type=int, default=90, help="80 through 100, affects weather and loot")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--out", type=Path, help="create a new .zip archive")
    group.add_argument("--list", action="store_true", help="inspect available settings")
    parser.add_argument("--json", dest="as_json", action="store_true")


def _neighbours(index, width, height):
    x = index % width
    if x:
        yield index - 1
    if x + 1 < width:
        yield index + 1
    if index >= width:
        yield index - width
    if index + width < width * height:
        yield index + width


def _connect(tiles, width, height, start, end, blocked=None):
    from skeleton.jeeves.studio.pathfinder import Pathfinder

    # Try the natural map first. If disconnected, carve only a shortest corridor.
    for carve in (False, True):
        cells = {i for i, t in enumerate(tiles) if i != blocked and (carve or t != 1)}
        graph = {i: [j for j in _neighbours(i, width, height) if j in cells] for i in cells}
        path = Pathfinder().path(start, end, graph)
        if path:
            for i in path:
                tiles[i] = 0
            return path
    raise ValueError("unreachable")


def _room(node, settings, mods, difficulty, biome):
    from skeleton.jeeves.studio.allin_combat_resolve import combat_allin
    from skeleton.jeeves.studio.enemy_spawner import EnemySpawner
    from skeleton.jeeves.studio.event_generator import EventGenerator
    from skeleton.jeeves.studio.level_generator import LevelGenerator
    from skeleton.jeeves.studio.loot_roller import LootRoller
    from skeleton.jeeves.studio.reward_chest import RewardChest
    from skeleton.jeeves.studio.secret_area import SecretArea
    from skeleton.jeeves.studio.weather_optical_modifier import modify_weather

    index, optical = node["id"], node["optical"]
    seed = settings["seed"] + 7919 * index
    rng = random.Random(seed ^ 0x35AC)
    w, h = SIZES[settings["size"]]
    weather = modify_weather(optical)["hazard"]
    level = LevelGenerator(seed).generate(w, h, {
        "optical_classes": {"tile_wall": .16 + .06 * difficulty,
                            "tile_hazard": .10 * weather * difficulty},
        "pack": {"density": .85},
    })
    tiles = [t for row in level["tiles"] for t in row]
    start = rng.randrange(h) * w
    rune = rng.randrange(h) * w + w // 2
    exit_cell = rng.randrange(h) * w + w - 1
    for i in (start, rune, exit_cell):
        tiles[i] = 0
    route = (_connect(tiles, w, h, start, rune, exit_cell)[:-1]
             + _connect(tiles, w, h, rune, exit_cell))
    # Hide isolated pockets and keep all optional encounters on accessible tiles.
    reachable, pending = {start}, [start]
    while pending:
        for i in _neighbours(pending.pop(), w, h):
            if i not in reachable and i != exit_cell and tiles[i] != 1:
                reachable.add(i)
                pending.append(i)
    for i in range(w*h):
        if i not in reachable and i != exit_cell:
            tiles[i] = 1
    optional = sorted(reachable.difference(route))
    rng.shuffle(optional)
    loot, enemies = {}, {}
    roller = LootRoller()

    def reward(source):
        return round(roller.roll(source, optical)["value"] * (1 + mods["crit"]))

    def damage(power):
        return max(1, round(combat_allin(power, mods["armor"], optical)["effective"]))

    packs = [e for e in level["entities"] if e["type"] == "pack"]
    for pack in packs:
        pos = pack["y"] * w + pack["x"]
        if pos in reachable and pos not in (start, rune) and tiles[pos] == 0:
            loot[pos] = reward("pack") + pack["value"]
    if not loot:
        loot[route[1]] = reward("pack")
    optional = [i for i in optional if i not in loot]
    pulse, bonus = 0, 1
    patrols = EnemySpawner().spawn(optical, difficulty, index)
    events = EventGenerator(seed).next_events(optical, difficulty, index)
    for event in events:
        kind = event["type"]
        if kind == "salvage_cache" and optional:
            loot[optional.pop()] = event["value"]
        elif kind == "hazard_pulse":
            pulse = event["damage"]
        elif kind == "elite_spawn":
            patrols.insert(0, event)
        elif kind == "optical_rift":
            bonus = event["reward_mult"]
    if SecretArea().reveal(optical) and optional:
        loot[optional.pop()] = reward("rift")
    for enemy, pos in zip(patrols, optional):
        enemies[pos] = damage(enemy["health"])
        loot[pos] = reward("elite")
    for pos in loot:
        tiles[pos] = 0
    directions = {-w: "U", w: "D", 1: "R", -1: "L"}
    return {
        "name": biome.replace("_", " ").title(), "start": start, "exit": exit_cell, "rune": rune,
        "tiles": tiles, "loot": loot, "enemies": enemies, "spikes": damage(19*difficulty*weather + pulse),
        "chest": round(RewardChest().open(difficulty)["value"] * bonus),
        "events": [e["type"] for e in events],
        "route": "".join(directions[b-a] for a, b in zip(route, route[1:])),
        "turns": turn_limit(len(route), difficulty, mods["speed"]),
    }


def _replay(game):
    """Validate the emitted directions against final geometry, locks and loot."""
    from skeleton.jeeves.studio.checkpoint_manager import CheckpointManager
    from skeleton.jeeves.studio.door import Door
    from skeleton.jeeves.studio.exit_portal import ExitPortal
    from skeleton.jeeves.studio.key_item import KeyItem
    from skeleton.jeeves.studio.resource_node import ResourceNode

    w, h = game["width"], game["height"]
    steps = {"U": -w, "D": w, "L": -1, "R": 1}
    checkpoints = CheckpointManager()
    total = 0
    results = []
    for index, room in enumerate(game["rooms"]):
        rune, door = KeyItem("rune"), Door(locked=True)
        resources = {int(i): ResourceNode(index, value) for i, value in room["loot"].items()}
        pos = room["start"]
        path, bank = [pos], total
        for turn, step in enumerate(room["route"], 1):
            dest = pos + steps[step]
            if (dest not in _neighbours(pos, w, h) or room["tiles"][dest] != 0
                    or dest in map(int, room["enemies"]) or turn > room["turns"]):
                raise ValueError("unsafe route")
            pos = dest
            path.append(pos)
            if pos == room["rune"]:
                rune.pickup()
            if pos in resources:
                total += resources[pos].harvest()
            if pos == room["exit"] and (turn != len(room["route"]) or not door.open(rune.held)):
                raise ValueError("early exit")
        if pos != room["exit"] or door.locked:
            raise ValueError("incomplete route")
        progress = {"turns": len(room["route"])}
        contract = replay_contract(game, room, index, path, total - bank)
        if contract:
            progress["contract"] = contract
            total += contract["bonus"]
        total += room["chest"]
        name = checkpoints.save(str(index), progress, total, game["optical"])
        results.append(checkpoints.load(name))
    return {"checkpoints": results, **ExitPortal(len(results)-1).use(total)}


def _build(settings):
    from skeleton.jeeves.studio.difficulty_preset import DifficultyPreset
    from skeleton.jeeves.studio.era_bound_palette import bind_palette
    from skeleton.jeeves.studio.level_graph import LevelGraph
    from skeleton.jeeves.studio.proc_biome_expander import expand_biomes
    from skeleton.jeeves.studio.skill_tree import SkillTree

    tree = SkillTree()
    for skill in KITS[settings["kit"]]:
        if not tree.unlock(skill, 100):
            raise ValueError("invalid skill")
    mods = tree.modifiers()
    signal = min(1, round(settings["signal"]/100 + mods["optical_gain"], 2))
    count, era = settings["rooms"], settings["era"]
    graph = LevelGraph().build(count, signal, era)
    biomes = expand_biomes(era, signal, count)["biomes"]
    difficulty = DifficultyPreset().apply(settings["difficulty"])
    w, h = SIZES[settings["size"]]
    game = {
        "schema": "skeleton.expedition.v1", "settings": settings, "width": w, "height": h,
        "optical": signal, "accent": ERAS[era], "wall": bind_palette(era)["palette"],
        "skills": tree.unlocked, "modifiers": mods,
        "rooms": [_room(n, settings, mods, difficulty, biomes[n["id"] % len(biomes)])
                  for n in graph["nodes"]],
    }
    add_contracts(game)
    game["replay"] = _replay(game)
    return game


_PAGE = """<!doctype html>
<html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'sha256-@HASH@'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>Signal Deep</title>
<style>
*{box-sizing:border-box}body{background:radial-gradient(ellipse at 20% 0,#1c2736,#090f16 70%);color:#e6eeff;
min-height:100vh;margin:0;font:15px/1.45 system-ui;display:grid;place-items:center;padding:14px}
main{width:min(calc(100vw - 28px),920px)}header,.line,nav{display:flex;align-items:center;justify-content:space-between;gap:6px;flex-wrap:wrap}
header{border-bottom:1px solid #394453;margin-bottom:16px;padding-bottom:14px}
h1,h2,p{margin:0}h1{letter-spacing:-.05em;font-size:30px}h2{font-size:21px}
small,strong,#log{color:var(--glow);font:700 13px/1.5 monospace;text-transform:uppercase;letter-spacing:1px}
article{display:grid;grid-template-columns:1fr 254px;gap:20px;align-items:start}
#grid{display:grid;gap:2px;padding:6px;background:#070d14;border:1px solid #354554;border-radius:10px}
#grid i{display:grid;place-items:center;aspect-ratio:1;background:#152132;border-radius:3px;
color:#c8e2ff;font:700 clamp(12px,3vw,21px)/1 system-ui;cursor:pointer;user-select:none}
#grid .wall{background:var(--wall);box-shadow:inset 0 3px #ffffff14;cursor:default}
#grid .hero{background:var(--glow);color:#111b24;box-shadow:0 0 13px var(--glow)}
#grid .danger,.danger{color:#ff867d}#grid .gold,.gold{color:#ffd578}#grid .trace{box-shadow:inset 0 0 0 2px var(--glow)}
#grid .signal{background:#153d49;color:#93f6ff}
#grid .seal{background:#4e2e59;color:#e9c7ff}
#grid .next{color:#141b2b;background:#ffd578}
#contract[hidden]{display:none}
#contract{border-left:3px solid var(--glow);padding-left:10px;font-size:14px}
#progress{font:600 14px monospace}
aside{display:grid;gap:14px}section{display:grid;gap:8px}p{color:#a6b7cc}
button{background:#1a293a;color:#e4ecff;border:1px solid #344962;font:600 14px system-ui;
border-radius:8px;padding:9px 12px;touch-action:manipulation;cursor:pointer}
button:hover,button[aria-pressed=true]{border-color:var(--glow);color:var(--glow)}
button:disabled{opacity:.5}#pad{display:grid;grid-template-columns:repeat(3,1fr);gap:6px}
#pad button{font-size:18px}#pad button:first-child{grid-column:2}#pad button:nth-child(2){grid-column:1}
#log{min-height:40px}#stats{font:600 15px monospace}#brief{font-size:13px}
@media(max-width:700px){article{grid-template-columns:1fr;gap:10px}aside{gap:10px}header{margin-bottom:10px}
h1{font-size:24px}#grid{gap:1px}#log{min-height:20px}aside section{gap:3px}}
</style>
<main><header><h1>Signal Deep</h1><small id="meta"></small></header>
<article><section><div class="line"><h2 id="area"></h2><span id="stats"></span></div>
<div id="grid" role="img" aria-label="Expedition map"></div>
<div class="line"><strong>◆ You</strong><span class="gold">✦ Rune · ● Loot</span>
<span class="danger">▲ Spikes · × Guard</span><span>⇧ Exit</span></div></section>
<aside><section><small id="stage"></small><h2 id="goal"></h2><p id="log" role="status"></p></section>
<section id="contract" hidden><small id="objective"></small><p id="task"></p>
<output id="progress"></output></section>
<div id="pad"><button data-move="U" aria-label="Up">↑</button>
<button data-move="L" aria-label="Left">←</button><button data-move="D" aria-label="Down">↓</button>
<button data-move="R" aria-label="Right">→</button></div>
<nav><button id="undo">Undo</button><button id="retry">Retry room</button><button id="hint" aria-pressed="false">Trail</button></nav>
<p id="brief"></p><p>Move with arrows, WASD or tap a neighbouring cell. Trail shows a safe route from the entrance.</p>
<button id="restart">Restart expedition</button></aside></article></main>
<script>@SCRIPT@</script></html>"""

_SCRIPT = """'use strict';
const game=@GAME@, cfg=game.settings, w=game.width, by=id=>document.getElementById(id);
const offsets={U:-w,D:w,L:-1,R:1}, keys={w:'U',a:'L',s:'D',d:'R',ArrowUp:'U',ArrowLeft:'L',ArrowDown:'D',ArrowRight:'R'};
document.body.style.setProperty('--glow',game.accent);
document.body.style.setProperty('--wall',game.wall);
by('meta').textContent=[cfg.kit,cfg.difficulty,'Seed '+cfg.seed,'Signal '+Math.round(game.optical*100)+'%'].join(' / ');
by('grid').style.gridTemplateColumns='repeat('+w+',1fr)';
let n,room,bank,state,historyLog,task,trail=false;
function progress(){
  if(!task)return '';
  if(task.kind==='speedrun')return state.steps+' moves left';
  if(task.kind==='no_damage')return state.hp===100?'Suit intact':'Suit damaged';
  if(task.kind==='salvage_rush')return state.haul+' / '+task.target+' loot pts';
  if(task.kind==='high_optical')return state.signal+'% / '+task.target+'% signal';
  if(state.phase===task.target)return 'Sentinel defeated';
  return 'Next seal '+(state.phase+1)+' · '+task.phases[state.phase].replaceAll('_',' ');
}
function ready(){
  if(!task)return true;
  if(task.kind==='salvage_rush')return state.haul>=task.target;
  if(task.kind==='high_optical')return state.signal>=task.target;
  if(task.kind==='boss_only')return state.phase===task.target;
  return true;
}
function enter(index,score){
  n=index; bank=score; room=game.rooms[n]; historyLog=[];
  state={pos:room.start,steps:room.turns,hp:100,score:bank,key:false,taken:[],end:''};
  task=room.contract;
  by('contract').hidden=!task;
  if(task){
    state.haul=0;state.phase=0;state.signal=task.start_signal;
    by('objective').textContent=task.kind.replaceAll('_',' ')+' · +'+task.bonus+' pts';
    by('task').textContent=task.goal;
  }
  draw('Chamber online');
}
function draw(message){
  by('log').textContent=message;
  by('stage').textContent='Room '+(n+1)+' / '+game.rooms.length;
  by('area').textContent=room.name;
  by('goal').textContent=state.end || (!state.key?'Find the rune':ready()?'Reach the exit':'Complete the contract');
  if(task)by('progress').textContent=progress();
  by('stats').textContent=state.hp+' HP · '+state.steps+' moves · '+state.score+' pts';
  by('brief').textContent='Spikes cost '+room.spikes+' HP. Guards pay loot once. Exit earns '+room.chest+
    ' pts and restores health. '+(room.events.length?'Events · '+room.events.join(', ').replaceAll('_',' '):'');
  by('undo').disabled=!historyLog.length;
  by('hint').setAttribute('aria-pressed',String(trail));
  let cursor=room.start;
  const marked=new Set([cursor]);
  for(const step of room.route) marked.add(cursor+=offsets[step]);
  const cells=room.tiles.map((tile,i)=>{
    const cell=document.createElement('i');
    let symbol='',style='';
    if(i===state.pos){symbol='◆';style='hero'}
    else if(tile===1)style='wall';
    else if(i===room.exit)symbol='⇧';
    else if(i===room.rune && !state.key){symbol='✦';style='gold'}
    else if(tile===2){symbol='▲';style='danger'}
    else if(task?.kind==='boss_only' && task.cells.indexOf(i)>=state.phase){
      const j=task.cells.indexOf(i);
      symbol=String(j+1);style=j===state.phase?'next':'seal';
      cell.title='Seal '+symbol+' · '+task.phases[j].replaceAll('_',' ');
    }
    else if(task?.kind==='high_optical' && task.cells.includes(i) && !state.taken.includes(i)){
      symbol='◇';style='signal';cell.title='+'+task.gain+'% signal';
    }
    else if(!state.taken.includes(i)){
      if(room.enemies[i]){symbol='×';style='danger';cell.title='Guard · −'+room.enemies[i]+' HP'}
      else if(room.loot[i]){symbol='●';style='gold';cell.title='+'+room.loot[i]+' pts'}
    }
    cell.textContent=symbol; cell.className=style+(trail&&marked.has(i)?' trace':'');
    cell.onclick=()=>move(i);
    return cell;
  });
  by('grid').replaceChildren(...cells);
}
function move(dest){
  if(state.end || dest<0 || dest>=room.tiles.length ||
     Math.abs(dest%w-state.pos%w)+Math.abs(Math.floor(dest/w)-Math.floor(state.pos/w))!==1) return;
  if(room.tiles[dest]===1){by('log').textContent='Wall ahead';return}
  if(dest===room.exit && !state.key){by('log').textContent='Rune required';return}
  if(dest===room.exit && !ready()){by('log').textContent=progress();return}
  historyLog.push({...state,taken:[...state.taken]});
  state.pos=dest;state.steps--;
  let message='Scanning';
  if(dest===room.rune && !state.key){state.key=true;message=ready()?'Exit unlocked':'Rune collected'}
  const fresh=!state.taken.includes(dest);
  let hit=room.tiles[dest]===2?room.spikes:(fresh&&room.enemies[dest])||0;
  if(task?.kind==='boss_only'){
    const seal=task.cells.indexOf(dest);
    if(seal===state.phase){state.phase++;message='Seal '+state.phase+' broken'}
    else if(seal>state.phase)hit=task.backlash;
  }
  state.hp=Math.max(0,state.hp-hit);
  if(hit)message='−'+hit+' HP';
  if(hit && task?.kind==='no_damage'){state.end='Contract failed';draw('Hit taken · Undo or retry');return}
  if(!state.hp){state.end='Suit offline';draw('Undo or retry');return}
  if(fresh){
    const shard=task?.kind==='high_optical' && task.cells.includes(dest);
    if(shard || room.loot[dest])state.taken.push(dest);
    if(shard){state.signal=Math.min(100,state.signal+task.gain);message='Signal '+state.signal+'%'}
    if(room.loot[dest]){
      state.score+=room.loot[dest];
      if(task)state.haul+=room.loot[dest];
      message=(message==='Scanning'?'':message+' · ')+'+'+room.loot[dest]+' pts';
    }
  }
  if(dest===room.exit){
    state.score+=room.chest+(task?.bonus||0);
    if(n+1<game.rooms.length){enter(n+1,state.score);return}
    state.end='Extracted';message='Final score '+state.score;
  }else if(!state.steps){state.end='Out of moves';message='Undo or retry'}
  draw(message);
}
function step(dir){move(state.pos+offsets[dir])}
document.addEventListener('keydown',e=>{
  if(e.ctrlKey||e.metaKey||e.altKey)return;
  const dir=keys[e.key]||keys[e.key.toLowerCase()];
  if(dir){e.preventDefault();step(dir)}
});
for(const button of by('pad').children)button.onclick=()=>step(button.dataset.move);
by('hint').onclick=()=>{trail=!trail;draw(by('log').textContent)};
by('undo').onclick=()=>{if(historyLog.length){state=historyLog.pop();draw('Move undone')}};
by('retry').onclick=()=>enter(n,bank);
by('restart').onclick=()=>enter(0,0);
enter(0,0);
"""


def _archive(game):
    source = json.dumps(game, sort_keys=True, separators=(",", ":")).replace("<", "\\u003c")
    script = _SCRIPT.replace("@GAME@", source)
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode("ascii")
    page = _PAGE.replace("@HASH@", digest).replace("@SCRIPT@", script)
    command = "python -m skeleton app expedition " + " ".join(
        f"--{k} {v}" for k, v in sorted(game["settings"].items()))
    objectives = "".join(
        f"Room {n}   {r['contract']['goal']} Bonus +{r['contract']['bonus']} pts.\n"
        for n, r in enumerate(game["rooms"], 1) if "contract" in r
    )
    guide = (
        "SIGNAL DEEP\nExtract the ZIP and open index.html locally in a modern browser.\n"
        "Collect the rune, then reach the exit before moves or health run out.\n"
        "Each guard takes health once. Spikes deal damage on every visit.\n"
        + (objectives or "Loot is optional.\n")
        + "All progress resets when you retry the current room.\n"
        "Undo and Retry room work until you leave that room. Reload resets the game.\n"
        "The safe route from each entrance is in expedition.json under rooms[].route.\n"
        "U/D/L/R mean up/down/left/right. Cell numbers start at zero, row by row.\n"
        "Terrain codes are 0 floor, 1 wall and 2 spikes. The HTML embeds its own copy.\n"
        "Run this command in Skeleton with a fresh filename to regenerate the game.\n"
        + command + " --out replay.zip\n"
    )
    stream = io.BytesIO()
    with ZipFile(stream, "w") as bundle:
        for name, data in (("index.html", page), ("expedition.json", source), ("README.txt", guide)):
            bundle.writestr(ZipInfo(name), data.encode(), compress_type=ZIP_DEFLATED)
    return stream.getvalue()


def run_expedition(args) -> int:
    from skeleton.app.mechanic_build import publish_archive

    if args.list:
        catalog = {"contracts": CONTRACTS, "kits": KITS, "eras": list(ERAS), "difficulty": DIFFICULTIES,
                   "sizes": SIZES, "rooms": [1, 10], "signal": [80, 100], "seed": [0, 2147483647]}
        print(json.dumps(catalog, indent=None if args.as_json else 2))
        return 0
    if not (0 <= args.seed <= 2147483647 and 1 <= args.rooms <= 10 and 80 <= args.signal <= 100):
        error = "Use seed 0–2147483647, rooms 1–10 and signal 80–100."
    else:
        settings = {k: getattr(args, k) for k in ("seed", "size", "rooms", "era", "kit", "signal", "difficulty")}
        if args.contract != "classic":
            settings["contract"] = args.contract
        try:
            game = _build(settings)
            result = {"settings": settings, "replay": game["replay"],
                      "rooms": [{"name": r["name"], "turns": r["turns"], "loot": len(r["loot"]),
                                 "guards": len(r["enemies"]), "events": r["events"]} for r in game["rooms"]],
                      "created": False}
            if args.contract != "classic":
                for row, room in zip(result["rooms"], game["rooms"], strict=True):
                    row["contract"] = room["contract"]
            if args.out:
                raw = _archive(game)
                publish_archive(args.out, raw)
                result.update(created=True, sha256=hashlib.sha256(raw).hexdigest(), bytes=len(raw))
            if args.as_json:
                print(json.dumps(result))
            else:
                print("Signal Deep |", args.rooms, "rooms | Safe route score", game["replay"]["salvage"])
                for i, r in enumerate(result["rooms"], 1):
                    print(i, r["name"], "|", r["turns"], "moves |", r["loot"], "loot |", r["guards"], "guards")
                    if "contract" in r:
                        print("  ", r["contract"]["goal"], "| Bonus", r["contract"]["bonus"], "pts")
                print("Extract the ZIP and open index.html." if args.out else "Preview only. Use --out NAME.zip to play.")
            return 0
        except FileExistsError:
            error = "Archive exists. Choose a new filename."
        except (OSError, ValueError):
            error = "Build failed. Choose a new .zip file in a writable directory."
    print(json.dumps({"error": error}) if args.as_json else error)
    return 2
