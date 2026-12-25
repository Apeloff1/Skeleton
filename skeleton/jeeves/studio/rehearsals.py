"""Local Studio experiments shared by mechanic previews.

Inputs have already passed the mechanic family's numeric bounds. All mutable
objects live for one call. Each adapter imports only the rules it exercises.
"""
from __future__ import annotations

from math import ceil
from types import ModuleType


def combo(loss: int, defense: int) -> dict:
    """Compare basic damage with a chain hitting a shield of the given strength."""
    from .combo_system import ComboSystem
    from .damage_number import DamageNumber
    from .health_bar import HealthBar
    from .shield import Shield
    from .weapon_system import WeaponSystem

    weapon, shield, chain = WeaponSystem(), Shield(defense), ComboSystem()
    weapon.equip({"damage": loss})
    remaining = 100
    shown = []
    for i in range(3):
        chain.tick(0.5)
        chain.hit()
        after_shield = shield.absorb(int(weapon.damage() * chain.multiplier()))
        impact = min(remaining, after_shield)
        remaining -= impact
        shown.append(DamageNumber().spawn(impact, (i, 0))["value"])
    health = HealthBar().data(remaining, 100)
    return {"shield in combo test": defense, "chained hit damage": shown,
            "health after shielded combo (%)": round(100 * health["percent"]), "shield left": shield.amount}


def boss(module: ModuleType, power: int, damage: int) -> dict:
    from .boss_phase import BossPhase
    from .boss_sequencer import BossSequencer
    from .combat_resolver import CombatResolver
    from .dodge import Dodge
    from .stamina import Stamina

    health = module.hp(power / 100)
    phases = module.phases(power / 100)
    blueprint = BossPhase().sequence(len(phases), power / 100)["phases"]
    sequencer = BossSequencer(len(blueprint))
    sequencer.health = sequencer.max = health
    resolver, stamina = CombatResolver(), Stamina()
    dodge = Dodge().perform((1, 0))
    seen, openings, hits = [], [], 0
    frame = sequencer.tick(0)
    # Every swing removes at least one HP. Never let a broken rule
    # turn a preview request into an unbounded fight.
    while not frame["defeated"] and hits < health:
        if frame["phase"] == len(seen):
            seen.append(frame["pattern"])
            openings.append(frame["weak_point"])
        change = resolver.resolve(damage, frame["health"], frame["weak_point"])
        frame = sequencer.tick(0.5, frame["health"] - change["enemy_health"])
        hits += 1
    if not frame["defeated"]:
        raise RuntimeError("Boss rehearsal failed to converge")
    dodges = sum(stamina.use(dodge["cost"]) for _ in seen)
    return {"hits to defeat": ceil(health / damage), "health": health, "phases": phases,
            "attacks encountered": seen, "aim for": openings, "hits targeting weak points": hits,
            "opening dodges available": dodges, "invulnerable seconds per dodge": dodge["iframes"]}


def detection(module: ModuleType, distance: int) -> dict:
    from .aggro_system import AggroSystem
    from .alert_state import AlertState
    from .line_of_sight import LineOfSight
    from .stealth import Stealth
    from .threat_meter import ThreatMeter

    aggro = module.aggro(distance)
    sight = LineOfSight().clear((0, 0), (distance, 0))
    moving = Stealth().detection_radius(0.9, True)
    still = Stealth().detection_radius(0.9, False)
    detected = aggro and sight and distance < moving
    alert, threat, targets = AlertState(), ThreatMeter(), AggroSystem()
    state = alert.update(detected, False)
    if detected:
        threat.add(100)
        targets.add("Scout", threat.threat)
    threat.decay(3)
    return {"aggro": aggro, **module.combat_stats(), "moving detection radius": moving,
            "stationary detection radius": still, "alert while moving": state,
            "alert after losing sight": alert.update(False, True), "last target": targets.top() or "none",
            "threat after three seconds": threat.threat}


def ammo(module: ModuleType, stock: int, cost: int) -> dict:
    from .ammo_system import AmmoSystem
    from .cooldown_tracker import CooldownTracker

    clip, timer = AmmoSystem(stock), CooldownTracker()
    fired = 0
    for _ in range(10):
        if timer.ready("shot") and clip.fire(cost):
            timer.start("shot", 0.5)
            fired += 1
        timer.tick(0.25)
    return {**module.consume(stock, cost), "shots in 2.5 seconds at 2 per second": fired,
            "stock at end of burst": clip.current}


def layout(rooms: list[dict], power: int) -> dict:
    from .difficulty_scaler import DifficultyScaler
    from .map_reveal import MapReveal
    from .proc_boss_placer import place_boss
    from .proc_loot_placer import place_loot
    from .room_connector import RoomConnector

    strength = power / 100
    count = len(rooms)
    exits = RoomConnector().connect(rooms, strength)["graph"][0]["neighbors"]
    fog = MapReveal()
    fog.explore(0, strength)
    fog.revealed.intersection_update(range(count))
    pressure = DifficultyScaler().scale(strength, count - 1)
    boss_hint = place_boss(count, strength)
    return {"alternate exits from room 1": [n + 1 for n in exits],
            "visible from start (%)": round(100 * fog.fog(count)["percent"]),
            "suggested boss room": boss_hint["room"] + 1 if boss_hint["placed"] else "no suggestion",
            "suggested loot sites": place_loot(count, strength)["placed"],
            "final enemy health multiplier": pressure["enemy_health"]}


def expedition(module: ModuleType, progress: int) -> dict:
    """Estimate milestones in a ten-room run with two packs per cleared room."""
    from .achievement_tracker import AchievementTracker
    from .checkpoint_manager import CheckpointManager
    from .crafting_system import CraftingSystem
    from .currency_converter import CurrencyConverter
    from .narrative_ending_resolver import resolve_ending
    from .progress_aggregator import ProgressAggregator
    from .quest_tracker import QuestTracker
    from .run_summary import RunSummary
    from .shop_inventory import ShopInventory

    rooms = progress // 10
    salvage = rooms * 5
    state = ProgressAggregator()
    state.update(rooms=rooms, packs=rooms * 2, boss_phase=max(0, rooms - 5), defeated=rooms == 10)
    checkpoints = CheckpointManager()
    checkpoints.save("last room", state.status(), salvage, 0.9)
    checkpoint = checkpoints.load("last room")
    run = checkpoint["progress"]
    ending = resolve_ending(checkpoint["optical"], salvage)["ending"] if run["boss_defeated"] else "in progress"
    quests = QuestTracker().update(run["packs"], salvage, run["boss_phase"], checkpoint["optical"])
    earned = AchievementTracker().check(run["packs"], salvage, run["boss_defeated"], checkpoint["optical"], ending, len(quests))
    summary = RunSummary().build(run, salvage, checkpoint["optical"], ending, earned)
    return {**module.unlock(progress / 100), "rooms cleared out of ten": rooms, "packs cleared": run["packs"],
            "salvage at checkpoint": salvage, "completed objectives": quests, "earned milestones": earned,
            "ending": ending, "run grade": summary["grade"], "craftable": CraftingSystem().available({"salvage": salvage}),
            "affordable upgrades": [row["id"] for row in ShopInventory().list() if row["cost"] <= salvage],
            "or reputation from converting all salvage": CurrencyConverter().convert(salvage)}


def hazard(module: ModuleType, enabled: int) -> dict:
    from .accessibility_options import AccessibilityOptions
    from .environmental_hazard import EnvironmentalHazard
    from .status_immunity import StatusImmunity
    from .weather_modifier import WeatherModifier

    setting = module.apply(bool(enabled))
    options = AccessibilityOptions()
    options.set("reduced_hazard", setting["enabled"])
    options.set("higher_optical_ease", setting["enabled"])
    weather = WeatherModifier().current(0.9, "ember_hall")
    hit = EnvironmentalHazard().apply("ember_hall", weather["hazard_mult"])
    immunity = StatusImmunity()
    if setting["enabled"]:
        immunity.grant("burn")
    return {**setting, "ember hall damage": options.adjust_hazard(hit["damage"]),
            "burn protection": immunity.blocks(hit["effect"]), "adjusted visibility target": options.adjust_optical_target(0.9)}


def camera(module: ModuleType, distance: int) -> dict:
    from .advanced_culling_selector import select_cull
    from .advanced_graphics_lod_blender import blend_lod
    from .advanced_lighting_blender import blend_light
    from .advanced_lod_selector import select_lod
    from .camera_rig import CameraRig
    from .lighting import Lighting
    from .lighting_system import LightingSystem
    from .mesh_simplifier import MeshSimplifier

    follow = module.follow("Scout", distance)
    d = follow["distance"]
    camera_state = CameraRig().follow((d, 0))
    scene = LightingSystem().light(0.9, "ash")
    light = blend_light(scene["intensity"], 0.9)["final"]
    intensity = Lighting().point(camera_state["target"], (0, 0), light, 0.9)
    hidden = select_cull(d, 0.9)["cull"]
    lod = select_lod(d, 0.9)["lod"]
    retained = MeshSimplifier().simplify(1000 // (2 ** lod), 0.9)["kept"]
    return {**follow, "culled": hidden, "detail level": lod, "alternate detail level": blend_lod(d, 0.9)["lod"],
            "vertices drawn from 1000": 0 if hidden else retained, "light at camera": intensity, "palette": scene["palette"]}


def drops(module: ModuleType, power: int) -> dict:
    from .loot_filter import LootFilter
    from .loot_value_roller import roll_value
    from .loot_optical_roller import roll_loot

    drop = module.roll(power / 100)
    alternative = roll_loot("boss", power / 100)
    return {**drop, "visible with rare filter": bool(LootFilter().filter([drop], "rare")),
            "boss table rarity": alternative["rarity"] if alternative["ok"] else "no drop",
            "adjusted boss value": roll_value(alternative.get("value", 0), power / 100)["value"]}


def sound(module: ModuleType, sfx: int = 80, power: int = 90) -> dict:
    from .audio_mixer import AudioMixer
    from .consumer_audio import ConsumerAudio

    cue = module.cue("lantern pickup")
    signal = ConsumerAudio().cue(cue["event"], power / 100)["volume"] * cue["gain"]
    mixer = AudioMixer()
    baseline = signal * mixer.status()["sfx"]
    mixer.set("sfx", sfx / 100)
    return {**cue, "default SFX level": baseline, "mixed SFX level": signal * mixer.status()["sfx"]}


def menu(module: ModuleType, entry: int) -> dict:
    from .localization import Localization

    topic = ("intro", "extract", "legend", "grade_s")[entry - 1]
    return {"lookup": module.t(module.keys()[entry - 1]), "keys": module.keys(), "translation example": topic,
            "English": Localization("en").get(topic), "Norwegian": Localization("no").get(topic)}


def projectile(module: ModuleType, speed: int) -> dict:
    """A repeatable one-second side-on shot at 60 Hz, with positive Y down."""
    from .armor_system import ArmorSystem
    from .physics_combat_resolver import resolve_hit
    from .physics_engine import PhysicsEngine
    from .physics_impulse_applicator import apply_impulse
    from .physics_mass_optical import apply_optical_mass

    shot = module.fire("bow", speed)
    flight = PhysicsEngine()
    flight.add("arrow", (0, 0), (shot["speed"], 0), 1, 0.9)
    for _ in range(60):
        flight.step(1 / 60)
    x, y = flight.bodies["arrow"]["pos"]
    armor = ArmorSystem()
    armor.equip("chest", 5)
    hit = resolve_hit(shot["damage"], armor.total(), 0.9)
    mass = apply_optical_mass({"mass": 10}, 0.9)["mass"]
    impulse = apply_impulse(hit["knockback"], 0.9)["applied"]
    return {**shot, "range after one second": x, "vertical drop": y, "target armor": armor.total(),
            "impact after armor": hit["effective"], "target speed change": impulse / mass}


def multiplayer(module: ModuleType, peers: int) -> dict:
    from .delta_compression import DeltaCompression
    from .multiplayer_state_packer import pack_state

    session = module.open_session("Scout")
    initial = {"hp": 100, "room": 2, "lantern": True}
    compressor = DeltaCompression()
    # Each peer needs the complete update. Compress once for one recipient,
    # then account for fan-out when estimating the host's output.
    full = compressor.compress(initial, 0.9)
    changed = compressor.compress({**initial, "hp": 90}, 0.9)
    delta = module.pack_delta(changed["delta"], ["Keeper", "Ranger", "Medic"][:peers])
    packed = pack_state(changed["size"], peers, 0.9)
    return {**session, **delta, "full update units": full["size"], "changed units": changed["size"],
            "estimated packed units per peer": packed["packed"], "estimated units per second": (
                packed["packed"] * peers * session["tick_rate"])}


def keybinds(module: ModuleType, jump: int = 0) -> dict:
    from .hotkey_binder import HotkeyBinder
    from .input_buffer import InputBuffer
    from .input_recorder import InputRecorder

    binding = module.bind("jump", ("w", "space", "j", "e")[jump])
    keys = HotkeyBinder({"jump": binding["key"].upper()})
    conflicts = [action for action, key in keys.all().items() if action != "jump" and key == keys.get("jump")]
    sequence = ["move_right", "jump", "interact"]
    recorder, recent = InputRecorder(), InputBuffer()
    for n, action in enumerate(sequence):
        recorder.record(keys.get(action), n * 0.25)
    for event in recorder.export()["actions"]:
        recent.push(event["action"])
    return {"default jump": module.defaults()["jump"], **binding, "run and jump sequence": recent.buf,
            "jump key conflicts": conflicts,
            "jump then interact recorded": not conflicts and recent.combo([keys.get("jump"), keys.get("interact")])}


def clip(module: ModuleType, speed: int) -> dict:
    from .animation_blender import AnimationBlender
    from .animation_blending import AnimationBlending

    played = module.play(speed / 100)
    seconds = played["duration"] / played["speed"]
    mix = AnimationBlender().blend("idle", "jump", min(0.25 / seconds, 1))
    pose = AnimationBlending().blend({"angle": 0}, {"angle": 90}, mix["t"], 1)
    return {"seconds at speed": seconds, **played, "frames at 60 FPS": ceil(seconds * 60),
            "pose angle after 250 ms": pose["angle"]}


def era(module: ModuleType, scale: int = 100) -> dict:
    from .era_engine import EraEngine
    from .era_bound_graphics import EraBoundGraphics
    from .era_scale_adjuster import adjust_scale
    from .visual_era_palette import get_palette

    key = module.ERA.lower()
    engine = EraEngine(key)
    visual = EraBoundGraphics().swap(key)
    base = module.abilities()
    if engine.era != key:
        raise RuntimeError("Unknown studio era")
    result = {"palette": module.palette(), "abilities": base, "scale": module.scale(),
              "additional studio actions": [a for a in engine.abilities if a not in base],
              "projection": visual["mode"], "ambient color": get_palette(key)["palette"],
              "adjusted scale": adjust_scale(module.ERA, module.scale() * scale / 100)["scale"]}
    records = _era_samples(key)
    if records:
        if any(r["era"] != key for r in records):
            raise RuntimeError("Mismatched era simulation")
        # The gaming packs use salted hashes for their optical estimate.
        # Only compare the stable salvaged quantities and revision labels.
        result["studio revisions"] = [r["version"] for r in records]
        result["salvage per revision starting at 20"] = [r["salvage_out"] for r in records]
    return result


def _era_samples(key: str) -> list[dict]:
    """Use each selected era's own Studio revisions. No runtime package scan."""
    if key == "ash":
        from .era_system_000 import EraSystem000
        from .era_system_005 import EraSystem005
        from .era_system_010 import EraSystem010
        from .era_system_015 import EraSystem015
        return [
            EraSystem000().run(salvage=20),
            EraSystem005().run(salvage=20),
            EraSystem010().run(salvage=20),
            EraSystem015().run(salvage=20),
        ]
    if key == "crystal":
        from .era_system_001 import EraSystem001
        from .era_system_006 import EraSystem006
        from .era_system_011 import EraSystem011
        from .era_system_016 import EraSystem016
        return [
            EraSystem001().run(salvage=20),
            EraSystem006().run(salvage=20),
            EraSystem011().run(salvage=20),
            EraSystem016().run(salvage=20),
        ]
    if key == "void":
        from .era_system_002 import EraSystem002
        from .era_system_007 import EraSystem007
        from .era_system_012 import EraSystem012
        from .era_system_017 import EraSystem017
        return [
            EraSystem002().run(salvage=20),
            EraSystem007().run(salvage=20),
            EraSystem012().run(salvage=20),
            EraSystem017().run(salvage=20),
        ]
    if key == "rift":
        from .era_system_003 import EraSystem003
        from .era_system_008 import EraSystem008
        from .era_system_013 import EraSystem013
        from .era_system_018 import EraSystem018
        return [
            EraSystem003().run(salvage=20),
            EraSystem008().run(salvage=20),
            EraSystem013().run(salvage=20),
            EraSystem018().run(salvage=20),
        ]
    if key == "core":
        from .era_system_004 import EraSystem004
        from .era_system_009 import EraSystem009
        from .era_system_014 import EraSystem014
        from .era_system_019 import EraSystem019
        return [
            EraSystem004().run(salvage=20),
            EraSystem009().run(salvage=20),
            EraSystem014().run(salvage=20),
            EraSystem019().run(salvage=20),
        ]
    if key == "nes":
        from .multi_era_0000 import MultiEra0000
        return [
            MultiEra0000().run(salvage=20),
        ]
    if key == "snes":
        from .multi_era_0001 import MultiEra0001
        return [
            MultiEra0001().run(salvage=20),
        ]
    if key == "gb":
        from .multi_era_0002 import MultiEra0002
        return [
            MultiEra0002().run(salvage=20),
        ]
    if key == "gbc":
        from .multi_era_0003 import MultiEra0003
        return [
            MultiEra0003().run(salvage=20),
        ]
    if key == "gba":
        from .multi_era_0004 import MultiEra0004
        return [
            MultiEra0004().run(salvage=20),
        ]
    if key == "n64":
        from .multi_era_0005 import MultiEra0005
        return [
            MultiEra0005().run(salvage=20),
        ]
    if key == "ps1":
        from .multi_era_0006 import MultiEra0006
        return [
            MultiEra0006().run(salvage=20),
        ]
    if key == "ps2":
        from .multi_era_0007 import MultiEra0007
        return [
            MultiEra0007().run(salvage=20),
        ]
    if key == "dreamcast":
        from .multi_era_0008 import MultiEra0008
        return [
            MultiEra0008().run(salvage=20),
        ]
    if key == "arcade":
        from .multi_era_0009 import MultiEra0009
        return [
            MultiEra0009().run(salvage=20),
        ]
    return []


def arena(module: ModuleType, opponent: int, tolerance: int) -> dict:
    entry = module.queue("Scout")
    gap = abs(entry["rating"] - opponent)
    return {**entry, "rating gap": gap, "within matchmaking range": gap <= tolerance,
            "extra tolerance needed": max(0, gap - tolerance)}


def checkpoint(module: ModuleType, cleared: int, interval: int) -> dict:
    from .checkpoint_manager import CheckpointManager

    activation = module.activate("Scout")
    saves = CheckpointManager()
    for room in range(0, cleared + 1, interval):
        saves.save(f"room {room}", {"room": room}, room * 5, 0.9)
    saved = saves.load(saves.latest())
    return {**activation, "resume after room": saved["progress"]["room"],
            "rooms to replay": cleared - saved["progress"]["room"], "salvage restored at five per room": saved["salvage"]}


def healing(module: ModuleType, missing: int, doses: int) -> dict:
    from .health_bar import HealthBar

    item = module.use("Scout")
    total = item["heal"] * doses
    restored = min(missing, total)
    health = HealthBar().data(100 - missing + restored, 100)
    return {**item, "health restored": restored, "wasted healing": total - restored,
            "health after use": health["current"], "doses needed to fill": ceil(missing / item["heal"])}


def standing(module: ModuleType, change: int) -> dict:
    from .faction_system import FactionSystem

    factions = FactionSystem()
    relation = module.relation("Tide guild")
    factions.adjust("ash_keepers", round(relation * 100))
    before = factions.tier("ash_keepers")
    after = factions.adjust("ash_keepers", change)
    return {"relation": relation, "roster": module.roster(), "starting tier": before,
            "adjusted standing": after, "new tier": factions.tier("ash_keepers")}


def farming(module: ModuleType, days: int, plots: int) -> dict:
    crop = {**module.plant("mint"), **module.harvest()}
    cycles, elapsed = divmod(days, crop["days"])
    return {**crop, "completed harvests per plot": cycles, "days until next harvest": crop["days"] - elapsed,
            "mint harvested with immediate replanting": plots * cycles * crop["yield"]}


def cache(module: ModuleType, attempts: int) -> dict:
    from .interactable import Interactable

    prop = Interactable("cache", 1)
    first = module.interact("Scout")
    successful = sum(prop.use()["ok"] for _ in range(attempts))
    return {**first, "successful opens": successful, "blocked repeat attempts": attempts - successful}


def backpack(module: ModuleType, quantity: int, slots: int) -> dict:
    from .inventory import Inventory

    stats = module.stats()
    pack = Inventory(capacity=slots)
    remaining = quantity
    while remaining:
        count = min(remaining, stats["stack"])
        if not pack.add({**stats, "count": count}):
            break
        remaining -= count
    return {**stats, **module.use("Scout"), "stacks packed": pack.status()["count"],
            "items packed": quantity - remaining, "left behind": remaining,
            "packed sale value": (quantity - remaining) * stats["value"]}


def trader(module: ModuleType, salvage: int, choice: int) -> dict:
    from .shop_inventory import ShopInventory
    from .trade_offer import TradeOffer

    upgrade = ShopInventory().list()[choice]
    offer = TradeOffer("salvage", upgrade["id"], upgrade["cost"])
    available = module.can_trade()
    accepted = available and offer.accept(salvage)
    return {"can trade": available, **module.greet("Scout"), "upgrade": offer.receive, "price": offer.cost,
            "purchase possible": accepted, "salvage left": salvage - offer.cost if accepted else salvage}


def quest(module: ModuleType, completed: int) -> dict:
    graph = module.graph()
    current = graph["nodes"][completed]
    next_nodes = [dest for src, dest in graph["edges"] if src == current]
    return {**graph, "current stage": current, "next stages": next_nodes,
            "reward available": current == graph["nodes"][-1]}


def room_waves(module: ModuleType, waves: int, cleared: int) -> dict:
    from .wave_spawner import WaveSpawner

    layout = module.layout()
    count = module.spawn_count()
    # A boss is unique. Shops and rest rooms have no enemies.
    schedule = [count] * (waves if layout["kind"] == "combat" else int(count > 0))
    spawner = WaveSpawner(schedule)
    for _ in range(min(cleared, len(schedule))):
        spawner.next_wave()
    return {"spawns": count, **layout, "waves in room": len(schedule), "total enemies": sum(schedule),
            "remaining enemies": sum(schedule[cleared:]), "next wave size": spawner.next_wave()}


def caption(module: ModuleType, rate: int, duration: int) -> dict:
    sample = module.show("The signal lantern is fading.")
    chars = len(sample["text"])
    return {**sample, "seconds needed to read": chars / rate, "fits allotted time": chars <= duration * rate,
            "characters beyond budget": max(0, chars - duration * rate)}


def traps(module: ModuleType, hp: int, count: int, shield: int) -> dict:
    from .shield import Shield

    trap = module.trigger("Scout")
    guard = Shield(shield)
    remaining = hp
    hits = 0
    while hits < count and remaining > 0:
        remaining = max(0, remaining - guard.absorb(trap["damage"]))
        hits += 1
    return {**trap, "contacts before stopping": hits, "health left": remaining,
            "shield left": guard.amount, "survived": remaining > 0}


def triggers(module: ModuleType, interval: int, cooldown: int) -> dict:
    from .cooldown_tracker import CooldownTracker

    timer = CooldownTracker()
    activations = []
    for n in range(10):
        if timer.ready("plate"):
            activations.append(n * interval)
            timer.start("plate", cooldown)
        timer.tick(interval)
    return {**module.fire("Scout"), "ten passes triggered at seconds": activations,
            "ignored during cooldown": 10 - len(activations)}


def convoy(module: ModuleType, riders: int, distance: int) -> dict:
    stats = module.stats()
    vehicles = ceil(riders / stats["seats"])
    return {"can mount": module.can_mount("Scout"), **stats, "vehicles required": vehicles,
            "unused seats": vehicles * stats["seats"] - riders, "travel seconds": distance / stats["speed"]}


def world_boss(module: ModuleType, size: int, damage: int, delay: int) -> dict:
    boss = module.spawn()
    hp, window = boss["hp"], boss["window"]
    seconds = max(0, window - delay)
    party_damage = size * damage
    return {"damage per second needed": ceil(hp / window), **boss, "attack seconds left": seconds,
            "required DPS per player": ceil(hp / (size * seconds)) if seconds else "no time left",
            "party seconds to defeat": ceil(hp / party_damage) if party_damage else "no damage",
            "health at timeout": max(0, hp - party_damage * seconds),
            "defeated in time": party_damage * seconds >= hp}


def hazards(module: ModuleType, heat: int, fog: int) -> dict:
    risks = module.hazards()
    protection = {"heat": heat, "fog": fog}
    return {"hazards": risks, **module.climate(),
            "unprotected hazards": [risk for risk in risks if risk != "none" and not protection.get(risk)]}


def credits(module: ModuleType, seconds: int) -> dict:
    order = module.entries()
    return {"order": order, "total duration in seconds": seconds * len(order)}


def cutscene(module: ModuleType, speed: int, fps: int) -> dict:
    seconds = module.duration()
    return {"seconds": seconds, "beats": module.sequence(), "seconds at speed": seconds * 100 / speed,
            "frames at speed": ceil(seconds * 100 * fps / speed)}


def emote(module: ModuleType, player: str, count: int) -> dict:
    played = module.play(player)
    return {**played, "total seconds": played["duration"] * count}


def footsteps(module: ModuleType, surface: str, volume: int) -> dict:
    from .audio_mixer import AudioMixer

    cue = module.cue(surface)
    mixer = AudioMixer()
    mixer.set("sfx", volume / 100)
    return {**cue, "mixed volume": cue["volume"] * mixer.status()["sfx"]}


def lock(module: ModuleType, number: int, chest: int) -> dict:
    targets = module.unlocks()
    target = f"{'chest' if chest else 'door'}_{number}"
    return {"unlocks": targets, "selected lock": target.replace("_", " "), "fits target": target in targets}


def mining(module: ModuleType, strikes: int) -> dict:
    hit = module.strike("pickaxe")
    return {**hit, "total ore": hit["qty"] * strikes}


def travel(module: ModuleType, distance: int) -> dict:
    mount = module.ride("Scout")
    return {**mount, "travel seconds": distance / mount["speed"]}


def pet(module: ModuleType, player: str, threshold: int) -> dict:
    companion = module.follow(player)
    return {**companion, "meets loyalty requirement": companion["loyalty"] * 100 >= threshold}


def rewards(module: ModuleType, claims: int) -> dict:
    drop = module.grant("Scout")
    return {**drop, "total XP": claims * drop["xp"], "total gold": claims * drop["gold"]}


def region(module: ModuleType, temp: int, moisture: int) -> dict:
    climate = module.climate()
    warm = climate["temp"] * 100 >= temp
    moist = climate["moisture"] * 100 >= moisture
    return {"features": module.features(), **climate, "temperature suitable": warm,
            "moisture suitable": moist, "can plant crop": warm and moist}


def voice(module: ModuleType, player: str, speed: int) -> dict:
    played = module.play(player)
    return {**played, "seconds at speed": played["duration"] * 100 / speed}


def world(module: ModuleType, seconds: int, cleared: int) -> dict:
    area = module.describe()
    remaining = max(0, area["rooms"] - cleared)
    return {"spawns": module.spawn_table(), **area, "rooms left": remaining, "estimated seconds left": remaining * seconds}
