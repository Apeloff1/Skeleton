"""Exercise the maintained field log, its GDScript bindings and real replay."""
from __future__ import annotations

import base64
import io
import json
import os
import zipfile

import pytest

from skeleton.forge.mechanic_challenge import challenge_runtime, challenge_smoke
from skeleton.forge.mechanic_game import CHALLENGE_PATH, build_mechanic_game, field_challenge
from skeleton.forge.playable_runtime import PLAYABLE_GD, SMOKE_GD
from skeleton.forge.quality_gate import interactive_playtest
from skeleton.jeeves.ecosystem.mechanics import mechanic_catalog, mechanic_preview


@pytest.mark.parametrize("extend,script", [(challenge_runtime, PLAYABLE_GD), (challenge_smoke, SMOKE_GD)])
def test_extend_only_the_builtin_template_once(extend, script):
    with pytest.raises(ValueError):
        extend(script + "\n# different source")
    with pytest.raises(ValueError):
        extend(extend(script))


def test_every_family_produces_a_legible_challenge_from_real_settings():
    rows = mechanic_catalog()["families"]
    assert len(rows) == 144
    for row in rows:
        for level in ("min", "initial", "max"):
            settings = {control["key"]: control[level] for control in row["controls"]}
            n = row["count"] if level == "max" else 1
            card = field_challenge(row["key"], n, settings, "platformer")
            assert card["preview"] == mechanic_preview(row["key"], n, settings)
            assert card["input"]["controls"] == settings
            assert len(card["options"]) == len(set(card["options"])) == 3
            assert all(v.strip() == v and v.isprintable() and len(v) <= 100 for v in card["options"])
            assert 0 <= card["correct"] <= 2
            assert card["options"][card["correct"]] in card["explanation"]
            assert len(card["prompt"]) <= 140 and len(card["hint"]) <= 150


@pytest.mark.parametrize("genre,family,controls", [
    ("platformer", "combat", {"attack": 35, "defense": 20, "power": 90}),
    ("puzzle", "tokenizers", {"limit": 24}),
    ("roguelike", "procedural", {"power": 100, "rooms": 12}),
    ("top_down_shooter", "a11y", {"enabled": 1}),
])
def test_real_godot_replay_earns_once_then_restarts_and_handles_a_miss(genre, family, controls):
    game = build_mechanic_game(family, 1, controls, genre)
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(game["archive_base64"]))) as z:
        files = {k: z.read(k).decode() for k in z.namelist()}
    result = interactive_playtest(
        files, json.loads(files["data/design_spec.json"]), json.loads(files["data/content_bundle.json"]),
    )
    if result["status"] == "unavailable" and os.environ.get("SKELETON_GAME_BUILDER_REQUIRE_GODOT") != "1":
        pytest.skip("Live challenge requires an installed Godot 4 engine with isolated user data")
    assert result["passed"], result
    receipt = result["receipt"]
    assert receipt["phase"] == "won" and receipt["challenge_verified"]
    assert receipt["challenge_pointer_verified"]
    assert receipt["challenge_points"] == 250
    assert receipt["challenge_answer"] == json.loads(files[CHALLENGE_PATH])["correct"]
    assert receipt["expedition_verified"] and receipt["sound_controls_verified"]
