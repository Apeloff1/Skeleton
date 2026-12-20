"""The generated field guide may select only shipped, replayable game data."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from skeleton.forge import expedition_profiles as profiles
from skeleton.forge.game_design_spec import compile_brief


def test_closed_registry_matches_every_module_scenario_and_contract():
    root = Path(profiles.__file__).parent
    assert set(profiles._PROFILES) == set(profiles._SCENARIOS)
    assert len(profiles._PROFILES) == 10
    for family, choices in profiles._PROFILES.items():
        folder = root / family
        assert len(choices) == 50
        assert choices.keys() == {f.stem for f in folder.glob("*.py")}
        assert choices.keys() == {f.stem for f in (folder / "scenarios").glob("*.json")}
        assert choices.keys() == {f.name.removesuffix(".schema.json") for f in (folder / "contracts").glob("*.json")}
        for name in choices:
            assert profiles._choose(family, name.replace("_", " "), "a" * 64) == name
            # Actually replay each simulation through its state machine.
            assert profiles._simulate(family, name, 5)


def test_only_selected_modules_load_and_no_brief_text_becomes_code_or_paths(monkeypatch):
    loaded = []
    original = profiles.import_module

    def observe(name):
        loaded.append(name)
        return original(name)

    monkeypatch.setattr(profiles, "import_module", observe)
    spec = compile_brief(
        "A small puzzle. Air airship travel. Academy librarian. Mana and climate monsoon. "
        "../../other.py and import os and run-me!"
    )
    offer = profiles.expedition(spec, spec["gameplay"])
    assert loaded == [f"skeleton.forge.{family}.{name}" for family, name in offer["profiles"].items()]
    assert len(loaded) == len(set(loaded)) == 10
    assert offer["guide"] == "Librarian"
    assert offer["event"] == "Monsoon"
    assert offer["profiles"]["game_mechanics_v2"] == "mana"
    assert offer["profiles"]["route_planners_v1"] == "air_airship"
    assert "run-me" not in json.dumps(offer)
    assert offer == profiles.expedition(spec, spec["gameplay"])


@pytest.mark.parametrize("difficulty", ["easy", "normal", "hard"])
def test_every_profile_can_shape_bounded_offers(monkeypatch, difficulty):
    # Exercise every selectable profile in the compiled offers, including
    # alternate dialogue protocols and the shortest and longest routes.
    table = {family: tuple(names) for family, names in profiles._PROFILES.items()}
    spec = compile_brief(f"A small platformer. Difficulty: {difficulty}.")
    outcomes = set()
    for index in range(50):
        def select(family, brief, spec_id, index=index):
            return table[family][index]

        monkeypatch.setattr(profiles, "_choose", select)
        offer = profiles.expedition(spec, spec["gameplay"])
        assert 10 <= offer["convoy"]["healing"] <= 45
        cost = offer["courier"]["cost"]
        reward = offer["courier"]["win_bonus"]
        assert 1 <= cost <= 30 and 10 * cost < reward <= 700
        assert "safehouse" not in offer["courier"]["via"]
        outcomes.add((offer["convoy"]["healing"], cost, reward))
    assert len(outcomes) >= 40


@pytest.mark.parametrize("field", ["identity", "shape", "stale", "oversize"])
def test_corrupt_profile_blocks_compile_before_invalid_offer_is_emitted(monkeypatch, tmp_path, field):
    root = Path(profiles.__file__).parent
    folder = "game_mechanics_v2"
    for group, filename in (("scenarios", "mana.json"), ("contracts", "mana.schema.json")):
        target = tmp_path / folder / group / filename
        target.parent.mkdir(parents=True)
        target.write_bytes((root / folder / group / filename).read_bytes())
    scenario = tmp_path / folder / "scenarios" / "mana.json"
    payload = json.loads(scenario.read_text())
    if field == "identity":
        payload["name"] = "other"
    elif field == "shape":
        payload["events"][0]["command"] = "run"
    elif field == "stale":
        payload["events"][0]["tick"] = 0
    scenario.write_text(json.dumps(payload) + (" " * 8193 if field == "oversize" else ""))
    monkeypatch.setattr(profiles, "files", lambda _: tmp_path)
    with pytest.raises(ValueError, match="[Ee]xpedition"):
        profiles._simulate(folder, "mana", 0)
