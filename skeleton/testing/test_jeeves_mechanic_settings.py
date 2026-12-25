"""Game studio presets, parameter sensitivity and bounded local rehearsals."""
from __future__ import annotations

import pytest

from skeleton.jeeves.ecosystem.mechanics import InvalidMechanic, mechanic_catalog, mechanic_preview


# The original v1 clients send {} for precisely these families, including
# clients with a cached catalog still open during a server upgrade.
LEGACY_PRESETS = frozenset("""
    arenas audio banks biomes checkpoints consumables cosmetics credits cutscenes decals diplomacy embeddings
    emotes eras factions farming footsteps gardens guilds housing inputs interactables items jewels keys mail
    microservices mining mounts npcs pets quests respawn rewards rooms saves seeds smithing stables subtitles
    tailoring titles traps triggers vehicles voice world_bosses worlds
""".split())


def test_all_mechanics_offer_bounded_settings_compatible_with_the_studio_client():
    families = mechanic_catalog()["families"]
    assert len(families) == 144
    assert sum(len(row["controls"]) for row in families) == 198
    assert LEGACY_PRESETS <= {row["key"] for row in families}
    for row in families:
        settings = row["controls"]
        assert 1 <= len(settings) <= 3
        assert len({item["key"] for item in settings}) == len(settings)
        for item in settings:
            assert item["step"] == 1
            assert 0 < len(item["label"]) <= 48
            assert -100 <= item["min"] <= item["initial"] <= item["max"] <= 10000
        if row["key"] not in LEGACY_PRESETS:
            with pytest.raises(InvalidMechanic):
                mechanic_preview(row["key"], 1, {})


@pytest.mark.parametrize("key", sorted(LEGACY_PRESETS))
def test_legacy_presets_use_catalog_defaults_and_every_new_control_affects_the_result(key):
    row = next(row for row in mechanic_catalog()["families"] if row["key"] == key)
    defaults = {item["key"]: item["initial"] for item in row["controls"]}
    baseline = mechanic_preview(key, 1, {})
    assert baseline == mechanic_preview(key, 1, defaults)
    for item in row["controls"]:
        name = item["key"]
        alternatives = [
            mechanic_preview(key, 1, {**defaults, name: item[edge]})["lines"] for edge in ("min", "max")
        ]
        assert any(lines != baseline["lines"] for lines in alternatives), name
        for bad in (True, item["min"] - 1, item["max"] + 1):
            with pytest.raises(InvalidMechanic):
                mechanic_preview(key, 1, {**defaults, name: bad})
        if len(defaults) > 1:
            with pytest.raises(InvalidMechanic):
                mechanic_preview(key, 1, {name: item["initial"]})
    assert mechanic_preview(key, 1, {}) == baseline


def _outcome(family, variant=1, **controls):
    result = mechanic_preview(family, variant, controls)
    assert result["summary"] == result["lines"][0]
    return dict(line.split(" · ", 1) for line in result["lines"])


def test_inventory_vendor_and_checkpoint_conserve_resources():
    full = _outcome("items", quantity=999, slots=0)
    assert full["Items packed"] == "0" and full["Left behind"] == "999"
    epic = _outcome("items", 3, quantity=4, slots=3)
    assert epic["Stack"] == "1" and epic["Packed sale value"] == "36" and epic["Left behind"] == "1"
    assert _outcome("npcs", salvage=25, upgrade=1)["Salvage left"] == "0"
    assert _outcome("npcs", 2, salvage=25, upgrade=1)["Salvage left"] == "25"
    save = _outcome("checkpoints", cleared=19, interval=5)
    assert save["Resume after room"] == "15" and save["Rooms to replay"] == "4"
    assert save["Salvage restored at five per room"] == "75"


def test_shield_health_and_respawn_limits():
    blocked = _outcome("traps", hp=10, count=3, shield=15)
    assert blocked["Health left"] == "10" and blocked["Shield left"] == "0"
    depleted = _outcome("traps", hp=10, count=50, shield=5)
    assert depleted["Contacts before stopping"] == "3" and depleted["Survived"] == "no"
    potion = _outcome("consumables", missing=1, doses=2)
    assert potion["Health after use"] == "100" and potion["Wasted healing"] == "29"
    assert _outcome("respawn", player=3, deaths=4, delay=5)["Total seconds waiting"] == "20"


def test_room_kinds_quest_progress_and_cooldowns():
    assert _outcome("rooms", waves=4, cleared=1)["Remaining enemies"] == "9"
    assert _outcome("rooms", 2, waves=4, cleared=0)["Total enemies"] == "0"
    assert _outcome("rooms", 4, waves=4, cleared=0)["Total enemies"] == "1"
    assert _outcome("triggers", interval=2, cooldown=5)["Ten passes triggered at seconds"] == "0, 6, 12, 18"
    assert _outcome("triggers", interval=2, cooldown=0)["Ignored during cooldown"] == "0"
    assert _outcome("quests", completed=2)["Next stages"] == "end"
    end = _outcome("quests", completed=3)
    assert end["Next stages"] == "none" and end["Reward available"] == "yes"


def test_world_boss_handles_timeout_zero_damage_and_exact_finishes():
    expired = _outcome("world_bosses", size=8, damage=0, delay=30)
    assert expired["Party seconds to defeat"] == "no damage"
    assert expired["Required DPS per player"] == "no time left"
    assert expired["Defeated in time"] == "no" and expired["Health at timeout"] == "5000"
    assert _outcome("world_bosses", size=4, damage=50, delay=5)["Defeated in time"] == "yes"
    assert _outcome("world_bosses", size=4, damage=50, delay=6)["Health at timeout"] == "200"


def test_player_settings_change_live_samples_without_leaking_between_runs():
    assert _outcome("audio", sfx=0, power=90)["Mixed SFX level"] == "0"
    assert _outcome("audio")["Mixed SFX level"] == "0.38"
    assert _outcome("footsteps", surface=3, volume=50)["Mixed volume"] == "0.2"
    assert _outcome("inputs", jump=3)["Jump key conflicts"] == "interact"
    assert _outcome("inputs", jump=3)["Jump then interact recorded"] == "no"
    assert _outcome("inputs", jump=1)["Run and jump sequence"] == "D, SPACE, E"
    assert _outcome("cutscenes", speed=150, fps=25)["Frames at speed"] == "34"
    assert _outcome("subtitles", rate=14, seconds=2)["Characters beyond budget"] == "1"
