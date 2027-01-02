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

from ..studio import rehearsals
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
    controls: tuple[_Control, ...]
    accepts_empty_preset: bool = False


def _preset(title: str, run: Callable[..., dict[str, Any]], *controls: _Control) -> _Rule:
    """These v1 families used to accept exactly {}. Keep that request valid."""
    return _Rule(title, run, controls, accepts_empty_preset=True)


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
_PLAYER = _Control("player", "Player (0 Scout, 1 Keeper, 2 Ranger, 3 Medic)", 0, 3)
_SURFACE = _Control("surface", "Surface (0 stone, 1 sand, 2 wood, 3 snow)", 0, 3)
_SURFACES = ("stone", "sand", "wood", "snow")
_RATE = _Control("speed", "Playback speed (%)", 100, 300, 25)
_ROUTE_LENGTH = _Control("distance", "Route distance", 120, 10000, 1)
_ITEM = _Control("item", "Item (0 lantern, 1 rope, 2 map, 3 compass)", 0, 3)
_ITEMS = ("lantern", "rope", "map", "compass")
_PARTY_SIZE = _Control("size", "Party size", 4, 8, 1)
_QUANTITY = _Control("quantity", "Quantity", 12, 999, 1)
_THRESHOLD = _Control("threshold", "Minimum loyalty (%)", 75)


def _damage(module: ModuleType, attack: int, defense: int, power: int) -> dict:
    loss = module.resolve(attack, defense, power / 100)["damage"]
    return {"damage": loss, "hits to remove 100 HP": math.ceil(100 / loss), "health after three hits": max(0, 100 - 3 * loss),
            **rehearsals.combo(loss, defense)}


def _route(module: ModuleType, power: int, count: int | None = None) -> dict:
    if count is None:
        rooms = module.rooms(power / 100)
        layout = {"links": len(module.connections(len(rooms))), "room weight": rooms[0]["optical"]}
    else:
        rooms = module.rooms(count, power / 100)
        links = module.edges(count)
        layout = {"seed": rooms[0]["seed"], "links": len(links), "shortcut to boss": [0, count - 1] in links,
                  "loot": module.loot(power / 100), "last room weight": rooms[-1]["weight"]}
    return {"route": " → ".join(row["kind"] for row in rooms), "rooms": len(rooms), **layout,
            **rehearsals.layout(rooms, power)}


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
    "bosses": _Rule("Boss durability", rehearsals.boss,
        (_POWER, _Control("damage", "Damage per hit", 24, 250, 1))),
    "procedural": _Rule("Procedural dungeon", _route, (_POWER, _ROOM_COUNT)),
    "a11y": _Rule("Accessibility switches", rehearsals.hazard, (_Control("enabled", "Enabled (1 yes)", 1, 1),)),
    "abilities": _Rule("Ability costs", lambda m, b: {
        "available casts": b // m.cost(), "cost": m.cost(), **m.apply(_HERO, _FOE)}, (_BUDGET,)),
    "achievements": _Rule("Achievement thresholds", rehearsals.expedition, (_Control("progress", "Progress (%)", 85),)),
    "agents": _Rule("Specialist brief routing", lambda m, e: m.run(_BRIEF, _ERAS[e]), (_ERA,)),
    "alchemy": _Rule("Potion brewing", lambda m, n: m.mix(_MATERIALS[:n]), (_Control("count", "Reagents", 2, 4),)),
    "ambient": _Rule("Ambient event thresholds", lambda m, p: m.trigger(p / 100), (_Control("chance", "Chance (%)", 60),)),
    "ammo": _Rule("Ammunition", rehearsals.ammo, (
        _Control("stock", "Ammunition", 20, 250), _Control("cost", "Cost per attack", 3, 50, 1))),
    "arenas": _preset("Arena matchmaking seed", rehearsals.arena, _Control("opponent", "Opponent rating", 1050, 3000),
                      _Control("gap", "Allowed rating difference", 100, 1000)),
    "armor": _Rule("Armor defense", lambda m, a: {"damage after armor": max(0, a - m.defense()), **m.equip("chest")}, (_ATTACK,)),
    "assets_animation": _asset("Animation conversion"),
    "assets_material": _asset("Material conversion"),
    "assets_mesh": _asset("Mesh conversion"),
    "assets_texture": _asset("Texture conversion"),
    "audio": _preset("Sound cue gain", rehearsals.sound, _Control("sfx", "Sound effects volume (%)", 80), _POWER),
    "banks": _preset("Inventory deposits", lambda m, n: {
        **m.deposit(_ITEMS[n]), **m.withdraw(_ITEMS[n])}, _ITEM),
    "barriers": _Rule("Energy barriers", lambda m, p: m.blocks(p / 100), (_Control("energy", "Energy (%)", 95, 150),)),
    "battlepass": _Rule("Level reward track", lambda m, n: m.reward(n), (_Control("level", "Level", 10, 100, 1),)),
    "biomes": _preset("Biome hazards", rehearsals.hazards,
        _Control("heat", "Heat protection (1 yes)", 0, 1), _Control("fog", "Fog lantern (1 yes)", 0, 1)),
    "bounties": _Rule("Bounty rewards", lambda m, g: m.post(_FOE, g), (_GOLD,)),
    "buffs": _Rule("Buff stacking", lambda m, n: m.apply(_HERO, n), (_STACKS,)),
    "cameras": _Rule("Follow camera", rehearsals.camera, (_DISTANCE,)),
    "caravans": _Rule("Caravan cargo", lambda m, n: m.depart(_MATERIALS[:n]), (_Control("count", "Goods", 3, 4),)),
    "catalogs": _Rule("Catalog rarity", _browse, (_Control("entry", "Entry", 1, 3, 1),)),
    "checkpoints": _preset("Checkpoint activation", rehearsals.checkpoint, _Control("cleared", "Rooms cleared", 8),
                           _Control("interval", "Rooms between checkpoints", 3, 20, 1)),
    "chests": _Rule("Chest locks", lambda m, k: m.open_chest(bool(k)), (_KEY,)),
    "clips": _Rule("Animation timing", rehearsals.clip, (_Control("speed", "Playback (%)", 100, 300, 10),)),
    "collectibles": _Rule("Pickup scores", lambda m, n: {"total points": n * m.pickup(_HERO)["points"], **m.pickup(_HERO)},
                          (_Control("count", "Pickups", 4),)),
    "companions": _Rule("Companion decisions", lambda m, t, l: {"action": m.decide(t / 100, l / 100)}, (
        _Control("threat", "Threat (%)", 65), _Control("loyalty", "Loyalty (%)", 80))),
    "consumables": _preset("Consumable healing", rehearsals.healing, _Control("missing", "Health missing out of 100", 35),
                           _Control("doses", "Doses", 1, 10, 1)),
    "contracts": _Rule("Contract completion", lambda m, p, t: {
        "earned": m.accept(_HERO)["reward"] if m.complete(p, t)["ok"] else 0, **m.complete(p, t)}, (_PROGRESS, _TARGET)),
    "cooking": _Rule("Cooking requirements", lambda m, n: m.cook(["mint", "carrot", "onion"][:n]),
                     (_Control("count", "Ingredients", 2, 3),)),
    "cosmetics": _preset("Cosmetic equipment", lambda m, n: m.equip(("head", "body", "weapon", "back")[n]),
                         _Control("slot", "Slot (0 head, 1 body, 2 weapon, 3 back)", 0, 3)),
    "cover": _Rule("Cover availability", lambda m, n: m.available(bool(n)), (_Control("occupied", "Occupied (1 yes)", 0, 1),)),
    "crafting": _Rule("Crafting recipes", lambda m, n: {
        **m.craft(m.inputs()[:n]), "materials": m.inputs()}, (_Control("have", "Materials present", 2, 2),)),
    "credits": _preset("Credit sequence", rehearsals.credits,
        _Control("seconds", "Seconds per credit", 3, 30, 1)),
    "cutscenes": _preset("Cutscene timing", rehearsals.cutscene,
        _RATE, _Control("fps", "Frames per second", 60, 240, 1)),
    "cycles": _Rule("Day and night", lambda m, h: {"phase": m.phase(h)}, (_CLOCK,)),
    "debuffs": _Rule("Debuff stacking", lambda m, n: m.apply(_FOE, n), (_STACKS,)),
    "decals": _preset("Decal placement", lambda m, n: m.place(_SURFACES[n]), _SURFACE),
    "destructibles": _Rule("Breakable objects", lambda m, h, a: m.hit(h, a), (_HP, _ATTACK)),
    "dialogue": _Rule("Dialogue tone", lambda m, n: {**m.line(_FOE, _MOODS[n]), "choices": m.choices()}, (_MOOD,)),
    "dialogue_trees": _Rule("Dialogue branching", lambda m, n: {
        **m.choose(m.nodes()[0], n), "nodes": m.nodes()}, (_Control("option", "Branch", 0, 1),)),
    "difficulty": _Rule("Difficulty scaling", lambda m, h, a: {
        "scaled health": m.scale_hp(h), "scaled damage": m.scale_damage(a)}, (_HP, _ATTACK)),
    "diplomacy": _preset("Treaty outcomes", lambda m, n: m.sign("Tide guild", ("Dune", "Pine", "Ash")[n] + " guild"),
                         _Control("guild", "Partner (0 Dune, 1 Pine, 2 Ash)", 0, 2)),
    "doors": _Rule("Door locks", lambda m, k: m.open_door(bool(k)), (_KEY,)),
    "dungeons": _Rule("Dungeon floors", lambda m, n: m.enter(_PARTY[:n]), (_Control("size", "Party size", 2, 4, 1),)),
    "economy": _Rule("Shop prices", lambda m, b, p: {"price": m.price(b, p / 100), **m.stock("lantern")},
                     (_Control("base", "Base price", 25, 1000, 1), _POWER)),
    "effects": _Rule("Status effects", lambda m, n, t: {**m.apply(_FOE, n), **m.tick(t)},
                     (_STACKS, _Control("remaining", "Seconds before tick", 4, 30))),
    "elevators": _Rule("Elevator travel", lambda m, n: m.go_to(n), (_Control("floor", "Floor", 2, 50),)),
    "embeddings": _preset("Item tag similarity sample", lambda m, n: {
        "sample score": m.similarity("lantern", ("torch", "rope", "lantern")[n]), "dimensions": len(m.vector("lantern"))},
        _Control("tag", "Compare lantern to (0 torch, 1 rope, 2 lantern)", 0, 2)),
    "emotes": _preset("Emote timing", lambda m, n, count: rehearsals.emote(m, _PARTY[n], count),
        _PLAYER, _Control("repeats", "Number of plays", 1, 10, 1)),
    "enchanting": _Rule("Enchantment bonuses", lambda m, p: m.apply("sword", p / 100), (_POWER,)),
    "encounters": _Rule("Encounter pressure", lambda m, p: {
        "difficulty": m.difficulty(p / 100), "composition": m.composition()}, (_POWER,)),
    "endings": _Rule("Ending sequences", lambda m, p: {"beats": m.sequence(p / 100)}, (_POWER,)),
    "enemies": _Rule("Enemy detection", rehearsals.detection, (_DISTANCE,)),
    "eras": _preset("Era palettes", rehearsals.era, _Control("scale", "Display scale (%)", 100, 400, 25)),
    "espionage": _Rule("Infiltration thresholds", lambda m, s: m.infiltrate("ruin", s / 100), (_SKILL,)),
    "events": _Rule("Event windows", lambda m, h: {**m.active(h, 6, 12), "hours": "06–12"}, (_CLOCK,)),
    "explosions": _Rule("Blast damage", lambda m, r: m.detonate(r), (_Control("radius", "Blast radius", 4, 50, 1),)),
    "factions": _preset("Faction relations", rehearsals.standing, _CHANGE),
    "farming": _preset("Farm harvests", rehearsals.farming, _Control("days", "Days elapsed", 7, 365),
                       _Control("plots", "Farm plots", 3, 100, 1)),
    "fishing": _Rule("Fishing success", lambda m, s: m.cast(s / 100), (_SKILL,)),
    "footsteps": _preset("Footstep cues", lambda m, n, v: rehearsals.footsteps(m, _SURFACES[n], v),
        _SURFACE, _Control("volume", "Sound effects volume (%)", 80)),
    "fortresses": _Rule("Fortress defense", lambda m, a: m.hold(a), (_ATTACK,)),
    "gardens": _preset("Garden planting", lambda m, n: m.plant(("poppy", "iris", "rose", "mint")[n]),
                       _Control("seed", "Seed (0 poppy, 1 iris, 2 rose, 3 mint)", 0, 3)),
    "guilds": _preset("Guild recruitment", lambda m, n: m.join(_PARTY[n]), _PLAYER),
    "hazards": _Rule("Hazard contact", lambda m, c: m.damage(bool(c)), (_CONTACT,)),
    "housing": _preset("Furnishings", lambda m, n: m.furnish(("lantern", "bed", "desk", "hearth")[n]),
                       _Control("item", "Furnishing (0 lantern, 1 bed, 2 desk, 3 hearth)", 0, 3)),
    "hud": _Rule("HUD meter", lambda m, p: m.render(p / 100), (_Control("fill", "Fill (%)", 75),)),
    "i18n": _Rule("Menu text keys", rehearsals.menu,
                  (_Control("entry", "Menu entry", 2, 4, 1),)),
    "inputs": _preset("Input bindings", rehearsals.keybinds,
                      _Control("jump", "Jump key (0 W, 1 Space, 2 J, 3 E)", 0, 3)),
    "interactables": _preset("Prop interaction", rehearsals.cache, _Control("attempts", "Open attempts", 2, 20, 1)),
    "items": _preset("Item values", rehearsals.backpack, _QUANTITY, _Control("slots", "Free backpack slots", 5, 40)),
    "jewels": _preset("Gem cutting", lambda m, raw, cost, price: {
        **m.cut("quartz"), "cut gems": raw // cost, "quartz left": raw % cost, "sale value": raw // cost * price},
        _Control("raw", "Raw quartz", 12, 999), _Control("cost", "Quartz per gem", 3, 20, 1),
        _Control("price", "Price per gem", 20, 1000)),
    "keys": _preset("Key destinations", rehearsals.lock,
        _Control("target", "Target number", 0, 39), _Control("chest", "Lock (0 door, 1 chest)", 0, 1)),
    "ladders": _Rule("Ladder direction", lambda m, u: m.climb(1 if u else -1), (_Control("up", "Climb up (1 yes)", 1, 1),)),
    "leaderboards": _Rule("Score entry sample", lambda m, s: m.submit(_HERO, s), (_Control("score", "Score", 1200, 10000),)),
    "levels": _Rule("Room progression", _route, (_POWER,)),
    "lights": _Rule("Light colors", lambda m, p: {"intensity": m.intensity(p / 100), "color": m.color()}, (_POWER,)),
    "logistics": _Rule("Supply delivery", lambda m, g, d: m.deliver(g, d), (_Control("goods", "Goods", 4), _DISTANCE)),
    "loot": _Rule("Loot rarity", rehearsals.drops, (_POWER,)),
    "mail": _preset("Message template", lambda m, n, topic: m.send(
        _PARTY[n], ("The lantern awaits", "Your harvest is ready", "Meet at the gate")[topic]),
        _PLAYER, _Control("topic", "Message (0 lantern, 1 harvest, 2 meeting)", 0, 2)),
    "maps": _Rule("Map reveal", lambda m, n: {"fog fraction": m.fog(12, m.reveal(n, [0, 1])),
                                             "known rooms": m.reveal(n, [0, 1])}, (_Control("room", "Reveal room", 3, 11),)),
    "microservices": _preset("Local message shape", lambda m, n: m.handle({
        "op": "preview", "payload": ({"room": 2}, {"actor": _HERO, "hp": 100}, {"quest": 3, "stage": 1})[n]}),
        _Control("sample", "Payload (0 room, 1 actor, 2 quest)", 0, 2)),
    "minigames": _Rule("Minigame accuracy", lambda m, h, f: m.score(h, f),
                      (_Control("hits", "Hits", 10), _Control("misses", "Misses", 3))),
    "mining": _preset("Ore yields", rehearsals.mining,
        _Control("strikes", "Pickaxe strikes", 5, 100, 1)),
    "morale": _Rule("Party morale", lambda m, p, d: {"state": m.state(m.adjust(p, d)), "morale": m.adjust(p, d)},
                    (_Control("morale", "Current morale", 65), _CHANGE)),
    "mounts": _preset("Mount speed", rehearsals.travel, _ROUTE_LENGTH),
    "multiplayer": _Rule("Co-op update sample", rehearsals.multiplayer, (_Control("peers", "Other players", 2, 3, 1),)),
    "music": _Rule("Music tempo", lambda m, n: m.play(_MOODS[n]), (_MOOD,)),
    "navmesh": _Rule("Navigation mesh size", lambda m, n: m.bake(n), (_ROOM_COUNT,)),
    "npcs": _preset("NPC greetings", rehearsals.trader, _Control("salvage", "Salvage", 20, 1000),
                    _Control("upgrade", "Upgrade (0 speed, 1 armor)", 0, 1)),
    "objectives": _Rule("Objective progress", lambda m, n, t: m.progress(n, t), (_PROGRESS, _TARGET)),
    "particles": _Rule("Particle bursts", lambda m, n: m.burst(n), (_Control("count", "Particles", 12, 100, 1),)),
    "pathfinding": _Rule("Path traversal", lambda m, s, e: {"route": m.path(s, e), "adjacent": m.neighbors(s, 16)},
                         (_Control("start", "Start", 0, 15), _Control("end", "End", 5, 15))),
    "pets": _preset("Pet loyalty", lambda m, n, threshold: rehearsals.pet(m, _PARTY[n], threshold),
        _PLAYER, _THRESHOLD),
    "photomode": _Rule("Photo mode", lambda m, v: m.capture(v), (_Control("fov", "Field of view (°)", 60, 120, 30),)),
    "platforms": _Rule("Moving platforms", lambda m, d: m.move(d / 10), (_Control("delta", "Movement (tenths)", 10, 100, -100),)),
    "projectiles": _Rule("Projectile damage", rehearsals.projectile, (_Control("speed", "Speed", 12, 100, 1),)),
    "puzzles": _Rule("Puzzle keys", lambda m, k: {"hint": m.hint(), **m.check(f"key_{k}")}, (_Control("key", "Key number", 1, 79),)),
    "quest_rewards": _Rule("Quest payouts", lambda m, n: m.payout(("common", "rare", "epic")[n]),
                           (_Control("tier", "Tier (0 common, 1 rare, 2 epic)", 1, 2),)),
    "quests": _preset("Quest paths", rehearsals.quest, _Control("completed", "Paths completed", 0, 3)),
    "raids": _Rule("Raid party", lambda m, n: m.start(_PARTY[:n]), (_Control("size", "Party size", 4, 8, 1),)),
    "ranks": _Rule("Rank promotion", lambda m, n: m.promote(n), (_Control("rep", "Reputation", 100, 1000),)),
    "reputation": _Rule("Reputation tiers", lambda m, r, d: {"tier": m.tier(m.adjust(r, d)), "reputation": m.adjust(r, d)},
                        (_Control("rep", "Current reputation", 20, 100, -100), _CHANGE)),
    "research": _Rule("Research progress", lambda m, p, c: m.progress(p, c),
                      (_Control("points", "Points", 80, 1000), _Control("cost", "Cost", 100, 1000, 1))),
    "respawn": _preset("Respawn binding", lambda m, n, delay, deaths: {
        **m.bind(_PARTY[n]), "total seconds waiting": delay * deaths},
        _PLAYER, _Control("delay", "Seconds to respawn", 5, 60), _Control("deaths", "Deaths", 2, 100)),
    "rewards": _preset("Reward drops", rehearsals.rewards,
        _Control("claims", "Completed runs", 3, 100, 1)),
    "rooms": _preset("Room layout", rehearsals.room_waves, _Control("waves", "Waves in combat rooms", 3, 20, 1),
                     _Control("cleared", "Waves completed", 1, 20)),
    "runtime": _Rule("Frame timing sample", lambda m, fps: {"frame time (ms)": 1000 * m.tick({"hp": 100}, 1 / fps)["dt"]},
                     (_Control("fps", "Frames per second", 60, 240, 1),)),
    "saves": _preset("Save data shape", lambda m, lantern, quest: m.write_slot({
        "hp": 100, **({"lantern": True} if lantern else {}), **({"quest": "ruin"} if quest else {})}),
        _Control("lantern", "Include lantern (1 yes)", 1, 1), _Control("quest", "Include quest (1 yes)", 0, 1)),
    "scale": _Rule("Level planning overview", _scale, (_ERA, _POWER)),
    "seasons": _Rule("Season tiers", lambda m, p: m.track(p), (_PROGRESS,)),
    "seeds": _preset("Region features", rehearsals.region,
        _Control("heat", "Minimum crop temperature (%)", 50), _Control("water", "Minimum crop moisture (%)", 50)),
    "shaders": _Rule("Shader uniforms", lambda m, n: m.compile(_ERAS[n]), (_ERA,)),
    "sieges": _Rule("Siege strength", lambda m, a: m.assault(a), (_ATTACK,)),
    "skills": _Rule("Skill tree access", lambda m, r: {
        "branch available": m.can_unlock("branch_a", ["root"] if r else []), "nodes": m.nodes()},
        (_Control("root", "Root skill owned (1 yes)", 1, 1),)),
    "smithing": _preset("Weapon forging", lambda m, n: m.craft(("copper", "iron", "silver")[n]),
                        _Control("bar", "Bar (0 copper, 1 iron, 2 silver)", 0, 2)),
    "spawners": _Rule("Spawn waves", lambda m, n: m.emit(n), (_Control("count", "Enemies", 3, 8, 1),)),
    "stables": _preset("Mount boarding", lambda m, n, days, rate: {
        **m.board(("pony", "horse", "mule")[n]), "boarding fee": days * rate},
        _Control("mount", "Mount (0 pony, 1 horse, 2 mule)", 0, 2),
        _Control("days", "Days boarded", 3, 365, 1), _Control("price", "Cost per day", 5, 1000)),
    "stealth": _Rule("Noise detection", lambda m, n: m.detect(n / 100), (_Control("noise", "Noise (%)", 60),)),
    "subtitles": _preset("Subtitle sample", rehearsals.caption, _Control("rate", "Characters per second", 15, 60, 1),
                         _Control("seconds", "Seconds on screen", 2, 30, 1)),
    "switches": _Rule("Switch states", lambda m, n: m.toggle(bool(n)), (_Control("on", "Starts on (1 yes)", 0, 1),)),
    "tailoring": _preset("Cloth armor", lambda m, n: m.stitch(("linen", "wool", "silk")[n]),
                         _Control("cloth", "Cloth (0 linen, 1 wool, 2 silk)", 0, 2)),
    "teleporters": _Rule("Warp destination", lambda m, n: m.warp(f"room_{n}"), (_Control("room", "Room number", 4, 99),)),
    "titles": _preset("Player titles", lambda m, n: m.grant(_PARTY[n]), _PLAYER),
    "tokenizers": _Rule("Token budget sample", lambda m, n: {"tokens": m.tokenize(_BRIEF, n)},
                        (_Control("limit", "Token limit", 8, 24, 1),)),
    "trade": _Rule("Trade margin", lambda m, b, s: m.profit(b, s),
                   (_Control("buy", "Buy price", 10, 1000), _Control("sell", "Sell price", 15, 1000))),
    "traps": _preset("Trap damage", rehearsals.traps, _HP, _Control("count", "Trap contacts", 3, 50, 1),
                     _Control("shield", "Starting shield", 0, 250)),
    "triggers": _preset("Trigger events", rehearsals.triggers, _Control("interval", "Seconds between passes", 1, 30, 1),
                        _Control("cooldown", "Cooldown in seconds", 3, 60)),
    "tutorials": _Rule("Tutorial progression", lambda m, n: {
        "instruction": m.prompt(), **m.complete(bool(n))}, (_Control("done", "Completed (1 yes)", 1, 1),)),
    "validators": _Rule("Sample thresholds", lambda m, n: m.check(n / 100), (_Control("value", "Test value (%)", 90),)),
    "vehicles": _preset("Vehicle stats", rehearsals.convoy, _PARTY_SIZE, _ROUTE_LENGTH),
    "vendors": _Rule("Vendor affordability", _vendor, (_GOLD, _Control("entry", "Stock entry", 2, 4, 1))),
    "vfx": _Rule("Visual effect timing", lambda m, p: {"lifetime": m.lifetime(), **m.spawn("lantern", p / 100)}, (_POWER,)),
    "voice": _preset("Voice line timing", lambda m, n, speed: rehearsals.voice(m, _PARTY[n], speed), _PLAYER, _RATE),
    "weapons": _Rule("Weapon damage", lambda m, hp: {"hits to defeat": math.ceil(hp / m.damage()), **m.swing(_FOE)}, (_HP,)),
    "weather": _Rule("Weather effects", lambda m, p: {"intensity": m.intensity(p / 100), **m.modifiers()}, (_POWER,)),
    "world_bosses": _preset("World boss timer", rehearsals.world_boss, _PARTY_SIZE,
                            _Control("damage", "Damage per player per second", 50, 1000),
                            _Control("delay", "Seconds before attacking", 0, 30)),
    "worlds": _preset("World encounters", rehearsals.world,
        _Control("seconds", "Seconds per room", 60, 3600, 1), _Control("cleared", "Rooms cleared", 0, 10)),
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
    "biomes": "unprotected hazards", "checkpoints": "resume after room", "credits": "total duration in seconds",
    "cutscenes": "frames at speed", "emotes": "total seconds", "eras": "adjusted scale", "factions": "new tier",
    "farming": "mint harvested with immediate replanting", "inputs": "key", "interactables": "blocked repeat attempts",
    "jewels": "sale value", "keys": "fits target", "mail": "subject", "microservices": "payload_keys",
    "mining": "total ore", "npcs": "purchase possible", "pets": "meets loyalty requirement",
    "respawn": "total seconds waiting", "rooms": "remaining enemies", "saves": "keys", "seeds": "can plant crop",
    "stables": "boarding fee", "subtitles": "fits allotted time", "triggers": "ten passes triggered at seconds",
    "vehicles": "vehicles required", "world_bosses": "defeated in time", "worlds": "estimated seconds left",
    "a11y": "enabled", "arenas": "within matchmaking range", "leaderboards": "score", "endings": "beats",
    "agents": "method", "audio": "mixed SFX level", "buffs": "bonus", "debuffs": "penalty",
    "consumables": "health after use", "destructibles": "broken", "dialogue": "text", "dialogue_trees": "next",
    "dungeons": "floors", "effects": "remaining", "enchanting": "bonus", "explosions": "damage",
    "footsteps": "mixed volume", "items": "items packed", "logistics": "eta", "minigames": "accuracy",
    "mounts": "travel seconds", "multiplayer": "priority", "music": "bpm", "objectives": "done",
    "projectiles": "damage", "quests": "current stage", "raids": "bosses", "rewards": "total XP",
    "seasons": "tier", "sieges": "breach", "traps": "health left", "voice": "seconds at speed",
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
    if type(controls) is dict and not controls and rule.accepts_empty_preset:
        controls = {item.key: item.initial for item in rule.controls}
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
