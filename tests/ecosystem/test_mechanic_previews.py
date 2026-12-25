"""Execute every built-in mechanic variant with bounded, synthetic inputs."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest

from skeleton.jeeves.ecosystem import mechanics as lab


def test_all_variant_files_are_selectable_and_produce_bounded_reports():
    root = Path(lab.__file__).parent
    expected = {
        file.relative_to(root).with_suffix("").as_posix().replace("/", ".")
        for file in root.glob("**/*.py")
        if file.name not in {"__init__.py", "mechanics.py", "variants_a.py", "variants_m.py"}
    }
    catalog = lab.mechanic_catalog()
    assert catalog["schema_version"] == "skeleton.jeeves.mechanics.v1"
    assert len(json.dumps(catalog).encode()) < 65536
    assert len(catalog["families"]) == len({row["title"] for row in catalog["families"]}) == 144
    seen = set()
    for family in catalog["families"]:
        key = family["key"]
        assert 1 <= family["count"] <= 150 and len(family["controls"]) <= 3
        prior = ""
        for n, loader in enumerate(lab._VARIANTS[key], start=1):
            name = loader().__name__.removeprefix("skeleton.jeeves.ecosystem.")
            assert name not in seen and prior < name
            prior = name
            assert name.rpartition(".")[0].replace(".", "_") == key or (name == "scale_conductor" and key == "scale")
            seen.add(name)
            for setting in ("min", "initial", "max") if family["controls"] else ("initial",):
                controls = {c["key"]: c[setting] for c in family["controls"]}
                data = lab.mechanic_preview(key, n, controls)
                assert data["schema_version"] == "skeleton.jeeves.mechanic_preview.v1"
                assert (data["family"], data["variant"]) == (key, n)
                assert data["name"] == name.rsplit(".", 1)[-1].replace("_", " ").title()
                assert 1 <= len(data["lines"]) <= 16 and data["summary"] == data["lines"][0]
                assert len(data["note"]) <= 1500 and len(json.dumps(data, allow_nan=False).encode()) < 8192
                assert data["note"].endswith("\n".join(data["lines"]))
    assert seen == expected
    assert len(seen) == 7248


def test_catalog_is_lazy_and_a_preview_loads_only_its_own_combat_table():
    child = """
import sys
from skeleton.jeeves.ecosystem.mechanics import mechanic_catalog, mechanic_preview
def loaded():
    return [n for n in sys.modules if n.startswith('skeleton.jeeves.ecosystem.combat.')]
mechanic_catalog()
assert not loaded()
mechanic_preview('combat', 20, {'attack':35, 'defense':20, 'power':90})
assert loaded() == ['skeleton.jeeves.ecosystem.combat.table_19']
"""
    subprocess.run([sys.executable, "-B", "-c", child], check=True, timeout=45)


@pytest.mark.parametrize("family,variant,controls", [
    ("os", 1, {}), ("..runtime", 1, {}), ("combat", 1, {}), ("audio", True, {}),
    ("combat", 0, {}), ("audio", 21, {}), ("enemies", 1, {"distance": False}),
    ("enemies", 1, {"distance": 101}), ("enemies", 1, {"distance": -1}),
    ("enemies", 1, {"distance": 0, "script": 1}),
])
def test_non_http_selection_cannot_choose_an_import_or_coerce_controls(family, variant, controls):
    with pytest.raises(lab.InvalidMechanic):
        lab.mechanic_preview(family, variant, controls)


def test_combat_and_procedural_results_follow_the_owners_and_react_to_inputs():
    from skeleton.jeeves.ecosystem.combat import table_19
    controls = dict(attack=35, defense=20, power=90)
    report = lab.mechanic_preview("combat", 20, controls)
    damage = table_19.resolve(35, 20, 0.9)["damage"]
    assert report["summary"] == f"Damage · {damage}"
    assert lab.mechanic_preview("combat", 20, dict(reversed(list(controls.items())))) == report
    assert lab.mechanic_preview("combat", 20, dict(controls, defense=90))["summary"] != report["summary"]
    short = lab.mechanic_preview("procedural", 1, dict(rooms=3, power=50))
    long = lab.mechanic_preview("procedural", 40, dict(rooms=8, power=100))
    assert "Shortcut to boss · no" in short["lines"]
    assert "Shortcut to boss · yes" in long["lines"]
    assert "Loot · epic" in long["lines"]
    assert "Planned assets · project.godot, world.tscn" in lab.mechanic_preview("scale", 1, dict(era=0, power=90))["lines"]


def test_studio_rehearsals_replay_independently_and_expose_outcomes():
    combat = {"attack": 35, "defense": 20, "power": 90}
    shielded = lab.mechanic_preview("combat", 1, combat)
    assert "Chained hit damage · 5, 26, 27" in shielded["lines"]
    assert "Health after shielded combo (%) · 42" in shielded["lines"]
    assert "Shield left · 0" in shielded["lines"]
    assert shielded == lab.mechanic_preview("combat", 1, combat)
    weak = lab.mechanic_preview("bosses", 1, {"damage": 24, "power": 90})
    assert "Hits targeting weak points · 8" in weak["lines"]
    assert "Attacks encountered · dash, spread, denial" in weak["lines"]
    assert "Burn protection · no" in lab.mechanic_preview("a11y", 1, {"enabled": 0})["lines"]
    assert "Burn protection · yes" in lab.mechanic_preview("a11y", 1, {"enabled": 1})["lines"]
    assert "Stock at end of burst · 1" in lab.mechanic_preview("ammo", 1, {"stock": 7, "cost": 3})["lines"]


def test_studio_estimates_respond_to_project_settings():
    def field(family, prefix, **inputs):
        lines = lab.mechanic_preview(family, 1, inputs)["lines"]
        return next(v.split(" · ", 1)[1] for v in lines if v.startswith(prefix + " · "))

    assert field("achievements", "Ending", progress=80) == "in progress"
    assert field("achievements", "Ending", progress=100) != "in progress"
    assert float(field("projectiles", "Range after one second", speed=10)) < float(
        field("projectiles", "Range after one second", speed=20))
    assert 3 * int(field("multiplayer", "Estimated units per second", peers=1)) == int(
        field("multiplayer", "Estimated units per second", peers=3))
    assert field("i18n", "Norwegian", entry=2) == "Du velger å forlate."
