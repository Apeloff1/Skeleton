"""Local design experiments using the original Jeeves ecosystem rules.

A trusted family owns the call signature, static scenario and output labels.
Neither a project nor user-supplied code, text or module names enter the rules.
Outputs illustrate a design decision. No live provider, network, account,
game runtime or persistence operation is requested or certified.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import re
from types import MappingProxyType, ModuleType
from typing import Any, Callable

from .variants_a import VARIANTS as _A
from .variants_m import VARIANTS as _M

_VARIANTS = MappingProxyType({**_A, **_M})
_HERO, _FOE = "Scout", "Warden"
_BRIEF = "Cross a flooded ruin and recover its signal lantern."
_PARTY = [_HERO, "Keeper", "Ranger", "Medic", "Smith", "Bard", "Sailor", "Sage"]
_MATERIALS = ["copper", "ember", "moss", "crystal"]


class InvalidMechanic(ValueError):
    """Invalid selection or controls. No variant has executed."""


@dataclass(frozen=True)
class _Control:
    key: str
    label: str
    initial: int
    maximum: int = 100
    minimum: int = 0

    def describe(self) -> dict[str, Any]:
        return dict(key=self.key, label=self.label, min=self.minimum, max=self.maximum, step=1, initial=self.initial)


@dataclass(frozen=True)
class _Rule:
    title: str
    run: Callable[..., dict[str, Any]]
    controls: tuple[_Control, ...] = ()


_POWER = _Control("power", "Power (%)", 90)
_ATTACK = _Control("attack", "Attack", 35, 250)
_DEFENSE = _Control("defense", "Defense", 20, 250)
_GOLD = _Control("gold", "Gold", 50, 1000)
_SKILL = _Control("skill", "Skill (%)", 50)
_DISTANCE = _Control("distance", "Distance", 6)
_STACKS = _Control("stacks", "Stacks", 2, 5, 1)
_MOOD = _Control("mood", "Mood (0 calm, 1 tense, 2 joyful)", 0, 2)
_MOODS = ("calm", "tense", "joyful")
_HP = _Control("hp", "Health", 100, 1000, 1)
_PROGRESS = _Control("progress", "Progress", 8, 1000)
_TARGET = _Control("target", "Target", 10, 1000, 1)
_ERA = _Control("era", "Era (0 ash, 1 arcade, 2 crystal)", 0, 2)
_ERAS = ("ash", "arcade", "crystal")
_CONTACT = _Control("contact", "Contact (1 yes)", 1, 1)
_KEY = _Control("key", "Has key (1 yes)", 1, 1)
_ROOM_COUNT = _Control("rooms", "Rooms", 6, 12, 2)
_CHANGE = _Control("change", "Change", -20, 100, -100)
_CLOCK = _Control("hour", "Hour", 12, 23)
_BUDGET = _Control("budget", "Budget", 100, 10000, 1)


def _damage(module: ModuleType, attack: int, defense: int, power: int) -> dict:
    loss = module.resolve(attack, defense, power / 100)["damage"]
    return {"damage": loss, "hits to remove 100 HP": math.ceil(100 / loss), "health after three hits": max(0, 100 - 3 * loss)}


def _route(module: ModuleType, power: int, count: int | None = None) -> dict:
    if count is None:
        rooms = module.rooms(power / 100)
        layout = {"links": len(module.connections(len(rooms))), "room weight": rooms[0]["optical"]}
    else:
        rooms = module.rooms(count, power / 100)
        links = module.edges(count)
        layout = {"seed": rooms[0]["seed"], "links": len(links), "shortcut to boss": [0, count - 1] in links,
                  "loot": module.loot(power / 100), "last room weight": rooms[-1]["weight"]}
    return {"route": " → ".join(row["kind"] for row in rooms), "rooms": len(rooms), **layout}


def _material(module: ModuleType, era: int) -> dict:
    src = module.describe()
    result = module.respray(_ERAS[era])
    return {"target era": result["to"], "original era": src["era"], "fidelity": result["fidelity"],
            "level of detail": src["lod"]}


def _scale(module: ModuleType, era: int, power: int) -> dict:
    result = module.run_scale(_BRIEF, _ERAS[era], power / 100)
    return {"rooms": result["rooms"], "era": result["era"], "layout method": result["level"]["method"],
            "planned assets": result["export"]["paths"]}


def _browse(module: ModuleType, index: int) -> dict:
    names = module.all_ids()
    return {**module.get(names[index - 1]), "choices": names}


def _vendor(module: ModuleType, gold: int, index: int) -> dict:
    items = module.stock()
    item = items[index - 1]
    affordable = item["price"] <= gold
    return {"can buy": affordable, "item": item["id"], "price": item["price"],
            "gold left": gold - item["price"] if affordable else gold,
            "stock prices": [row["price"] for row in items]}


def _asset(title: str) -> _Rule:
    return _Rule(title, _material, (_ERA,))


# Only these explicit adapters can invoke an operation. Integer controls are
# divided into fractions at the receiving boundary, never rounded on input.
_RULES = MappingProxyType({
    "combat": _Rule("Combat damage", _damage, (_ATTACK, _DEFENSE, _POWER)),
    "bosses": _Rule("Boss durability", lambda m, p, a: {
        "hits to defeat": math.ceil(m.hp(p / 100) / a), "health": m.hp(p / 100), "phases": m.phases(p / 100)},
        (_POWER, _Control("damage", "Damage per hit", 24, 250, 1))),
    "procedural": _Rule("Procedural dungeon", _route, (_POWER, _ROOM_COUNT)),
    "a11y": _Rule("Accessibility switches", lambda m, v: m.apply(bool(v)), (_Control("enabled", "Enabled (1 yes)", 1, 1),)),
    "abilities": _Rule("Ability costs", lambda m, b: {
        "available casts": b // m.cost(), "cost": m.cost(), **m.apply(_HERO, _FOE)}, (_BUDGET,)),
    "achievements": _Rule("Achievement thresholds", lambda m, p: m.unlock(p / 100), (_Control("progress", "Progress (%)", 85),)),
    "agents": _Rule("Specialist brief routing", lambda m, e: m.run(_BRIEF, _ERAS[e]), (_ERA,)),
    "alchemy": _Rule("Potion brewing", lambda m, n: m.mix(_MATERIALS[:n]), (_Control("count", "Reagents", 2, 4),)),
    "ambient": _Rule("Ambient event thresholds", lambda m, p: m.trigger(p / 100), (_Control("chance", "Chance (%)", 60),)),
    "ammo": _Rule("Ammunition", lambda m, h, n: m.consume(h, n), (
        _Control("stock", "Ammunition", 20, 250), _Control("cost", "Cost per attack", 3, 50, 1))),
    "arenas": _Rule("Arena matchmaking seed", lambda m: m.queue(_HERO)),
    "armor": _Rule("Armor defense", lambda m, a: {"damage after armor": max(0, a - m.defense()), **m.equip("chest")}, (_ATTACK,)),
    "assets_animation": _asset("Animation conversion"),
    "assets_material": _asset("Material conversion"),
    "assets_mesh": _asset("Mesh conversion"),
    "assets_texture": _asset("Texture conversion"),
    "audio": _Rule("Sound cue gain", lambda m: m.cue("lantern pickup")),
    "banks": _Rule("Inventory deposits", lambda m: {**m.deposit("lantern"), **m.withdraw("lantern")}),
    "barriers": _Rule("Energy barriers", lambda m, p: m.blocks(p / 100), (_Control("energy", "Energy (%)", 95, 150),)),
    "battlepass": _Rule("Level reward track", lambda m, n: m.reward(n), (_Control("level", "Level", 10, 100, 1),)),
    "biomes": _Rule("Biome hazards", lambda m: {"hazards": m.hazards(), **m.climate()}),
    "bounties": _Rule("Bounty rewards", lambda m, g: m.post(_FOE, g), (_GOLD,)),
    "buffs": _Rule("Buff stacking", lambda m, n: m.apply(_HERO, n), (_STACKS,)),
    "cameras": _Rule("Follow camera", lambda m, d: m.follow(_HERO, d), (_DISTANCE,)),
    "caravans": _Rule("Caravan cargo", lambda m, n: m.depart(_MATERIALS[:n]), (_Control("count", "Goods", 3, 4),)),
    "catalogs": _Rule("Catalog rarity", _browse, (_Control("entry", "Entry", 1, 3, 1),)),
    "checkpoints": _Rule("Checkpoint activation", lambda m: m.activate(_HERO)),
    "chests": _Rule("Chest locks", lambda m, k: m.open_chest(bool(k)), (_KEY,)),
    "clips": _Rule("Animation timing", lambda m, s: {
        "seconds at speed": m.duration() / (s / 100), **m.play(s / 100)}, (_Control("speed", "Playback (%)", 100, 300, 10),)),
    "collectibles": _Rule("Pickup scores", lambda m, n: {"total points": n * m.pickup(_HERO)["points"], **m.pickup(_HERO)},
                          (_Control("count", "Pickups", 4),)),
    "companions": _Rule("Companion decisions", lambda m, t, l: {"action": m.decide(t / 100, l / 100)}, (
        _Control("threat", "Threat (%)", 65), _Control("loyalty", "Loyalty (%)", 80))),
    "consumables": _Rule("Consumable healing", lambda m: m.use(_HERO)),
    "contracts": _Rule("Contract completion", lambda m, p, t: {
        "earned": m.accept(_HERO)["reward"] if m.complete(p, t)["ok"] else 0, **m.complete(p, t)}, (_PROGRESS, _TARGET)),
    "cooking": _Rule("Cooking requirements", lambda m, n: m.cook(["mint", "carrot", "onion"][:n]),
                     (_Control("count", "Ingredients", 2, 3),)),
    "cosmetics": _Rule("Cosmetic equipment", lambda m: m.equip("head")),
    "cover": _Rule("Cover availability", lambda m, n: m.available(bool(n)), (_Control("occupied", "Occupied (1 yes)", 0, 1),)),
    "crafting": _Rule("Crafting recipes", lambda m, n: {
        **m.craft(m.inputs()[:n]), "materials": m.inputs()}, (_Control("have", "Materials present", 2, 2),)),
    "credits": _Rule("Credit sequence", lambda m: {"order": m.entries()}),
    "cutscenes": _Rule("Cutscene timing", lambda m: {"seconds": m.duration(), "beats": m.sequence()}),
    "cycles": _Rule("Day and night", lambda m, h: {"phase": m.phase(h)}, (_CLOCK,)),
    "debuffs": _Rule("Debuff stacking", lambda m, n: m.apply(_FOE, n), (_STACKS,)),
    "decals": _Rule("Decal placement", lambda m: m.place("stone")),
    "destructibles": _Rule("Breakable objects", lambda m, h, a: m.hit(h, a), (_HP, _ATTACK)),
    "dialogue": _Rule("Dialogue tone", lambda m, n: {**m.line(_FOE, _MOODS[n]), "choices": m.choices()}, (_MOOD,)),
    "dialogue_trees": _Rule("Dialogue branching", lambda m, n: {
        **m.choose(m.nodes()[0], n), "nodes": m.nodes()}, (_Control("option", "Branch", 0, 1),)),
    "difficulty": _Rule("Difficulty scaling", lambda m, h, a: {
        "scaled health": m.scale_hp(h), "scaled damage": m.scale_damage(a)}, (_HP, _ATTACK)),
    "diplomacy": _Rule("Treaty outcomes", lambda m: m.sign("Tide guild", "Dune guild")),
    "doors": _Rule("Door locks", lambda m, k: m.open_door(bool(k)), (_KEY,)),
    "dungeons": _Rule("Dungeon floors", lambda m, n: m.enter(_PARTY[:n]), (_Control("size", "Party size", 2, 4, 1),)),
    "economy": _Rule("Shop prices", lambda m, b, p: {"price": m.price(b, p / 100), **m.stock("lantern")},
                     (_Control("base", "Base price", 25, 1000, 1), _POWER)),
    "effects": _Rule("Status effects", lambda m, n, t: {**m.apply(_FOE, n), **m.tick(t)},
                     (_STACKS, _Control("remaining", "Seconds before tick", 4, 30))),
    "elevators": _Rule("Elevator travel", lambda m, n: m.go_to(n), (_Control("floor", "Floor", 2, 50),)),
    "embeddings": _Rule("Item tag similarity sample", lambda m: {
        "sample score": m.similarity("lantern", "torch"), "dimensions": len(m.vector("lantern"))}),
    "emotes": _Rule("Emote timing", lambda m: m.play(_HERO)),
    "enchanting": _Rule("Enchantment bonuses", lambda m, p: m.apply("sword", p / 100), (_POWER,)),
    "encounters": _Rule("Encounter pressure", lambda m, p: {
        "difficulty": m.difficulty(p / 100), "composition": m.composition()}, (_POWER,)),
    "endings": _Rule("Ending sequences", lambda m, p: {"beats": m.sequence(p / 100)}, (_POWER,)),
    "enemies": _Rule("Enemy detection", lambda m, d: {"aggro": m.aggro(d), **m.combat_stats()}, (_DISTANCE,)),
    "eras": _Rule("Era palettes", lambda m: {"palette": m.palette(), "abilities": m.abilities(), "scale": m.scale()}),
    "espionage": _Rule("Infiltration thresholds", lambda m, s: m.infiltrate("ruin", s / 100), (_SKILL,)),
    "events": _Rule("Event windows", lambda m, h: {**m.active(h, 6, 12), "hours": "06–12"}, (_CLOCK,)),
    "explosions": _Rule("Blast damage", lambda m, r: m.detonate(r), (_Control("radius", "Blast radius", 4, 50, 1),)),
    "factions": _Rule("Faction relations", lambda m: {"relation": m.relation("Tide guild"), "roster": m.roster()}),
    "farming": _Rule("Farm harvests", lambda m: {**m.plant("mint"), **m.harvest()}),
    "fishing": _Rule("Fishing success", lambda m, s: m.cast(s / 100), (_SKILL,)),
    "footsteps": _Rule("Footstep cues", lambda m: m.cue("stone")),
    "fortresses": _Rule("Fortress defense", lambda m, a: m.hold(a), (_ATTACK,)),
    "gardens": _Rule("Garden planting", lambda m: m.plant("poppy")),
    "guilds": _Rule("Guild recruitment", lambda m: m.join(_HERO)),
    "hazards": _Rule("Hazard contact", lambda m, c: m.damage(bool(c)), (_CONTACT,)),
    "housing": _Rule("Furnishings", lambda m: m.furnish("lantern")),
    "hud": _Rule("HUD meter", lambda m, p: m.render(p / 100), (_Control("fill", "Fill (%)", 75),)),
    "i18n": _Rule("Menu text keys", lambda m, k: {"lookup": m.t(m.keys()[k - 1]), "keys": m.keys()},
                  (_Control("entry", "Menu entry", 2, 4, 1),)),
    "inputs": _Rule("Input bindings", lambda m: {"default jump": m.defaults()["jump"], **m.bind("jump", "w")}),
    "interactables": _Rule("Prop interaction", lambda m: m.interact(_HERO)),
    "items": _Rule("Item values", lambda m: {**m.stats(), **m.use(_HERO)}),
    "jewels": _Rule("Gem cutting", lambda m: m.cut("quartz")),
    "keys": _Rule("Key destinations", lambda m: {"unlocks": m.unlocks()}),
    "ladders": _Rule("Ladder direction", lambda m, u: m.climb(1 if u else -1), (_Control("up", "Climb up (1 yes)", 1, 1),)),
    "leaderboards": _Rule("Score entry sample", lambda m, s: m.submit(_HERO, s), (_Control("score", "Score", 1200, 10000),)),
    "levels": _Rule("Room progression", _route, (_POWER,)),
    "lights": _Rule("Light colors", lambda m, p: {"intensity": m.intensity(p / 100), "color": m.color()}, (_POWER,)),
    "logistics": _Rule("Supply delivery", lambda m, g, d: m.deliver(g, d), (_Control("goods", "Goods", 4), _DISTANCE)),
    "loot": _Rule("Loot rarity", lambda m, p: m.roll(p / 100), (_POWER,)),
    "mail": _Rule("Message template", lambda m: m.send(_HERO, "The lantern awaits")),
    "maps": _Rule("Map reveal", lambda m, n: {"fog fraction": m.fog(12, m.reveal(n, [0, 1])),
                                             "known rooms": m.reveal(n, [0, 1])}, (_Control("room", "Reveal room", 3, 11),)),
    "microservices": _Rule("Local message shape", lambda m: m.handle({"op": "preview", "payload": {"room": 2}})),
    "minigames": _Rule("Minigame accuracy", lambda m, h, f: m.score(h, f),
                      (_Control("hits", "Hits", 10), _Control("misses", "Misses", 3))),
    "mining": _Rule("Ore yields", lambda m: m.strike("pickaxe")),
    "morale": _Rule("Party morale", lambda m, p, d: {"state": m.state(m.adjust(p, d)), "morale": m.adjust(p, d)},
                    (_Control("morale", "Current morale", 65), _CHANGE)),
    "mounts": _Rule("Mount speed", lambda m: m.ride(_HERO)),
    "multiplayer": _Rule("Co-op update sample", lambda m, n: {
        **m.open_session(_HERO), **m.pack_delta({"hp": 90}, _PARTY[1:n + 1])}, (_Control("peers", "Other players", 2, 3, 1),)),
    "music": _Rule("Music tempo", lambda m, n: m.play(_MOODS[n]), (_MOOD,)),
    "navmesh": _Rule("Navigation mesh size", lambda m, n: m.bake(n), (_ROOM_COUNT,)),
    "npcs": _Rule("NPC greetings", lambda m: {"can trade": m.can_trade(), **m.greet(_HERO)}),
    "objectives": _Rule("Objective progress", lambda m, n, t: m.progress(n, t), (_PROGRESS, _TARGET)),
    "particles": _Rule("Particle bursts", lambda m, n: m.burst(n), (_Control("count", "Particles", 12, 100, 1),)),
    "pathfinding": _Rule("Path traversal", lambda m, s, e: {"route": m.path(s, e), "adjacent": m.neighbors(s, 16)},
                         (_Control("start", "Start", 0, 15), _Control("end", "End", 5, 15))),
    "pets": _Rule("Pet loyalty", lambda m: m.follow(_HERO)),
    "photomode": _Rule("Photo mode", lambda m, v: m.capture(v), (_Control("fov", "Field of view (°)", 60, 120, 30),)),
    "platforms": _Rule("Moving platforms", lambda m, d: m.move(d / 10), (_Control("delta", "Movement (tenths)", 10, 100, -100),)),
    "projectiles": _Rule("Projectile damage", lambda m, s: m.fire("bow", s), (_Control("speed", "Speed", 12, 100, 1),)),
    "puzzles": _Rule("Puzzle keys", lambda m, k: {"hint": m.hint(), **m.check(f"key_{k}")}, (_Control("key", "Key number", 1, 79),)),
    "quest_rewards": _Rule("Quest payouts", lambda m, n: m.payout(("common", "rare", "epic")[n]),
                           (_Control("tier", "Tier (0 common, 1 rare, 2 epic)", 1, 2),)),
    "quests": _Rule("Quest paths", lambda m: m.graph()),
    "raids": _Rule("Raid party", lambda m, n: m.start(_PARTY[:n]), (_Control("size", "Party size", 4, 8, 1),)),
    "ranks": _Rule("Rank promotion", lambda m, n: m.promote(n), (_Control("rep", "Reputation", 100, 1000),)),
    "reputation": _Rule("Reputation tiers", lambda m, r, d: {"tier": m.tier(m.adjust(r, d)), "reputation": m.adjust(r, d)},
                        (_Control("rep", "Current reputation", 20, 100, -100), _CHANGE)),
    "research": _Rule("Research progress", lambda m, p, c: m.progress(p, c),
                      (_Control("points", "Points", 80, 1000), _Control("cost", "Cost", 100, 1000, 1))),
    "respawn": _Rule("Respawn binding", lambda m: m.bind(_HERO)),
    "rewards": _Rule("Reward drops", lambda m: m.grant(_HERO)),
    "rooms": _Rule("Room layout", lambda m: {"spawns": m.spawn_count(), **m.layout()}),
    "runtime": _Rule("Frame timing sample", lambda m, fps: {"frame time (ms)": 1000 * m.tick({"hp": 100}, 1 / fps)["dt"]},
                     (_Control("fps", "Frames per second", 60, 240, 1),)),
    "saves": _Rule("Save data shape", lambda m: m.write_slot({"hp": 100, "lantern": True})),
    "scale": _Rule("Level planning overview", _scale, (_ERA, _POWER)),
    "seasons": _Rule("Season tiers", lambda m, p: m.track(p), (_PROGRESS,)),
    "seeds": _Rule("Region features", lambda m: {"features": m.features(), **m.climate()}),
    "shaders": _Rule("Shader uniforms", lambda m, n: m.compile(_ERAS[n]), (_ERA,)),
    "sieges": _Rule("Siege strength", lambda m, a: m.assault(a), (_ATTACK,)),
    "skills": _Rule("Skill tree access", lambda m, r: {
        "branch available": m.can_unlock("branch_a", ["root"] if r else []), "nodes": m.nodes()},
        (_Control("root", "Root skill owned (1 yes)", 1, 1),)),
    "smithing": _Rule("Weapon forging", lambda m: m.craft("copper")),
    "spawners": _Rule("Spawn waves", lambda m, n: m.emit(n), (_Control("count", "Enemies", 3, 8, 1),)),
    "stables": _Rule("Mount boarding", lambda m: m.board("pony")),
    "stealth": _Rule("Noise detection", lambda m, n: m.detect(n / 100), (_Control("noise", "Noise (%)", 60),)),
    "subtitles": _Rule("Subtitle sample", lambda m: m.show("The signal lantern is fading.")),
    "switches": _Rule("Switch states", lambda m, n: m.toggle(bool(n)), (_Control("on", "Starts on (1 yes)", 0, 1),)),
    "tailoring": _Rule("Cloth armor", lambda m: m.stitch("linen")),
    "teleporters": _Rule("Warp destination", lambda m, n: m.warp(f"room_{n}"), (_Control("room", "Room number", 4, 99),)),
    "titles": _Rule("Player titles", lambda m: m.grant(_HERO)),
    "tokenizers": _Rule("Token budget sample", lambda m, n: {"tokens": m.tokenize(_BRIEF, n)},
                        (_Control("limit", "Token limit", 8, 24, 1),)),
    "trade": _Rule("Trade margin", lambda m, b, s: m.profit(b, s),
                   (_Control("buy", "Buy price", 10, 1000), _Control("sell", "Sell price", 15, 1000))),
    "traps": _Rule("Trap damage", lambda m: m.trigger(_HERO)),
    "triggers": _Rule("Trigger events", lambda m: m.fire(_HERO)),
    "tutorials": _Rule("Tutorial progression", lambda m, n: {
        "instruction": m.prompt(), **m.complete(bool(n))}, (_Control("done", "Completed (1 yes)", 1, 1),)),
    "validators": _Rule("Sample thresholds", lambda m, n: m.check(n / 100), (_Control("value", "Test value (%)", 90),)),
    "vehicles": _Rule("Vehicle stats", lambda m: {"can mount": m.can_mount(_HERO), **m.stats()}),
    "vendors": _Rule("Vendor affordability", _vendor, (_GOLD, _Control("entry", "Stock entry", 2, 4, 1))),
    "vfx": _Rule("Visual effect timing", lambda m, p: {"lifetime": m.lifetime(), **m.spawn("lantern", p / 100)}, (_POWER,)),
    "voice": _Rule("Voice line timing", lambda m: m.play(_HERO)),
    "weapons": _Rule("Weapon damage", lambda m, hp: {"hits to defeat": math.ceil(hp / m.damage()), **m.swing(_FOE)}, (_HP,)),
    "weather": _Rule("Weather effects", lambda m, p: {"intensity": m.intensity(p / 100), **m.modifiers()}, (_POWER,)),
    "world_bosses": _Rule("World boss timer", lambda m: {"damage per second needed": math.ceil(m.spawn()["hp"] / m.spawn()["window"]), **m.spawn()}),
    "worlds": _Rule("World encounters", lambda m: {"spawns": m.spawn_table(), **m.describe()}),
    "zones": _Rule("Zone boundaries", lambda m, x, y: {"inside": m.contains(x, y), "zone": m.name()},
                   (_Control("x", "Horizontal position", 40, 150, -50), _Control("y", "Vertical position", 80, 150, -50))),
})


def mechanic_catalog() -> dict[str, Any]:
    if _VARIANTS.keys() != _RULES.keys() or _A.keys() & _M.keys():
        raise RuntimeError("Mechanic family registry drift")
    return {
        "schema_version": "skeleton.jeeves.mechanics.v1",
        "families": [
            dict(key=key, title=rule.title, count=len(_VARIANTS[key]), controls=[c.describe() for c in rule.controls])
            for key, rule in _RULES.items()
        ],
    }


def _display(value: Any) -> str:
    if value is None:
        return "none"
    if type(value) is bool:
        return "yes" if value else "no"
    if type(value) is float and math.isfinite(value):
        return f"{value:.4f}".rstrip("0").rstrip(".")
    if type(value) in (int, str):
        return str(value).replace("_", " ")
    if type(value) is list and len(value) <= 24:
        return ", ".join(_display(part) for part in value) or "none"
    raise RuntimeError("Unsupported mechanic output")


# Surface the useful result first, without opaque table and template IDs.
_LABELS = {"hp": "Health", "atk": "Attack", "def": "Defense", "eta": "Travel time", "xp": "XP", "qty": "Quantity",
           "bpm": "Tempo (BPM)", "fov": "Field of view", "dir": "Direction", "polys": "Polygons", "temp": "Temperature",
           "max_peers": "Maximum peers", "left": "Remaining", "dt": "Time step", "op": "Operation"}
_PRIORITY = {
    "a11y": "enabled", "arenas": "rating", "leaderboards": "score", "endings": "beats",
    "agents": "method", "audio": "gain", "buffs": "bonus", "debuffs": "penalty",
    "consumables": "heal", "destructibles": "broken", "dialogue": "text", "dialogue_trees": "next",
    "dungeons": "floors", "effects": "remaining", "enchanting": "bonus", "explosions": "damage",
    "footsteps": "volume", "items": "rarity", "logistics": "eta", "minigames": "accuracy",
    "mounts": "speed", "multiplayer": "priority", "music": "bpm", "objectives": "done",
    "projectiles": "damage", "quests": "reward", "raids": "bosses", "rewards": "xp",
    "seasons": "tier", "sieges": "breach", "traps": "damage", "voice": "duration",
}


def _result_lines(family: str, fields: dict) -> list[str]:
    ordered = {}
    first = "condition met" if "condition met" in fields else _PRIORITY.get(family)
    if first in fields:
        ordered[_LABELS.get(first, first.replace("_", " "))] = fields[first]
    for key, value in fields.items():
        # The name and variant already identify the source record.
        if len(fields) > 1 and isinstance(value, str) and re.fullmatch(r"[a-z][a-z0-9]*_[0-9]{2,4}", value):
            if key not in {"output", "item", "loot", "potion", "ore", "room", "unlocks", "stored"}:
                continue
        label = _LABELS.get(key, key.replace("_", " "))
        ordered[label] = value
    return [f"{label[0].upper() + label[1:]} · {_display(value)}" for label, value in ordered.items()]


def mechanic_preview(family: str, variant: int, controls: dict[str, int]) -> dict[str, Any]:
    """Preview a built-in, 1-based choice. Revalidate non-HTTP callers too."""
    if type(family) is not str or family not in _RULES:
        raise InvalidMechanic("Choose a listed mechanic family")
    if type(variant) is not int or not 1 <= variant <= len(_VARIANTS[family]):
        raise InvalidMechanic("Choose a variant in the selected family")
    rule = _RULES[family]
    if type(controls) is not dict or controls.keys() != {item.key for item in rule.controls}:
        raise InvalidMechanic("Supply the selected family's exact controls")
    args = []
    inputs = []
    for item in rule.controls:
        n = controls[item.key]
        if type(n) is not int or not item.minimum <= n <= item.maximum:
            raise InvalidMechanic("Choose an integer inside the control range")
        args.append(n)
        inputs.append(f"{item.label} {n}")

    module = _VARIANTS[family][variant - 1]()
    values = rule.run(module, *args)
    # An unmet condition is a valid simulated outcome. A rule's internal
    # success flag must never be presented as engine or project readiness.
    fields = {key: value for key, value in values.items() if key not in ("ok", "payload")}
    if "ok" in values and (values["ok"] is False or family in {"contracts", "validators", "espionage", "tutorials"}):
        fields = {"condition met": values["ok"], **fields}
    if not 1 <= len(fields) <= 16:
        raise RuntimeError("Unexpected mechanic result size")
    lines = _result_lines(family, fields)
    if not lines or any(not line.isprintable() or len(line) > 200 for line in lines):
        raise RuntimeError("Invalid mechanic result")
    name = module.__name__.rsplit(".", 1)[1].replace("_", " ").title()
    note = "\n".join([
        f"Mechanic preview · {rule.title} · #{variant} · {name}",
        *([" / ".join(inputs)] if inputs else []),
        *lines,
    ])
    if len(note) > 1500:
        raise RuntimeError("Mechanic note too large")
    return dict(schema_version="skeleton.jeeves.mechanic_preview.v1", family=family, variant=variant,
                name=name, summary=lines[0], lines=lines, note=note)
