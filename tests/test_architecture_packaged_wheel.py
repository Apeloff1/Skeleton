from __future__ import annotations

import configparser
import importlib.util
import tempfile
import tomllib
import unittest
from pathlib import Path
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "check_architecture_packaged_wheel",
    ROOT / "scripts" / "check_architecture_packaged_wheel.py",
)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class PackagedWheelTests(unittest.TestCase):
    def test_setuptools_catalog_rules_match_in_both_package_manifests(self) -> None:
        modern = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        config = configparser.ConfigParser(interpolation=None)
        config.optionxform = str
        config.read(ROOT / "setup.cfg", encoding="utf-8")
        legacy = {
            name: values.split()
            for name, values in config["options.package_data"].items()
        }
        self.assertEqual(modern["tool"]["setuptools"]["package-data"], legacy)

    def test_offline_registry_and_fixture_readers_have_installed_data(self) -> None:
        project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        patterns = project["tool"]["setuptools"]["package-data"]
        for package, expected in {
            "offline_cognition": {"profile.json": 64, "cases": 2560},
            "reliability_fabric": {"schemas": 40, "cases": 880, "guides": 41},
            "trust_gates": {"schemas": 20, "fixtures": 240},
            "laptop_runtime.qualification": {"scenarios": 364},
        }.items():
            owner = f"skeleton.ai.runtime.operational_ai.{package}"
            directory = ROOT.joinpath(*owner.split("."))
            files = {path for pattern in patterns[owner] for path in directory.glob(pattern)}
            for section, count in expected.items():
                with self.subTest(owner=owner, section=section):
                    self.assertEqual(sum(section in path.relative_to(directory).parts for path in files), count)

    def test_installed_catalogs_must_match_their_source_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            wheel = root / "skeleton.whl"
            paths = [
                "skeleton/audio/eras/caps/INDEX.csv",
                "skeleton/forge/questflows_v1/scenarios/example.json",
                "skeleton/forge/questflows_v1/contracts/example.schema.json",
                "skeleton/forge/game_mechanics_v2/scenarios/example.json",
                "skeleton/forge/game_mechanics_v2/contracts/example.schema.json",
                "skeleton/ai/game_builder/catalogs/studio_ecosystem/v1/index.json",
                "skeleton/ai/game_builder/catalogs/studio_ecosystem/v1/example/quest.json",
                "skeleton/ai/game_builder/catalogs/dragon_sources_20261010/manifest.json",
                "skeleton/ai/game_builder/catalogs/dragon_sources_20261010/sources-000.jsonl",
                "skeleton/ai/runtime/operational_ai/offline_cognition/families/recall/profile.json",
                "skeleton/ai/runtime/operational_ai/offline_cognition/families/recall/cases/example.json",
                "skeleton/ai/runtime/operational_ai/reliability_fabric/schemas/example.json",
                "skeleton/ai/runtime/operational_ai/reliability_fabric/guides/example.md",
                "skeleton/ai/runtime/operational_ai/reliability_fabric/cases/example/source.json",
                "skeleton/ai/runtime/operational_ai/trust_gates/schemas/example.json",
                "skeleton/ai/runtime/operational_ai/trust_gates/fixtures/example/source.json",
                "skeleton/ai/runtime/operational_ai/laptop_runtime/qualification/scenarios/token/example.json",
            ]
            with ZipFile(wheel, "w") as archive:
                for name in paths:
                    path = root / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(b"expected")
                    archive.write(path, name)
            self.assertEqual(MODULE._verify_catalog_payload(root, wheel), len(paths))
            (root / paths[-1]).write_bytes(b"modified")
            with self.assertRaisesRegex(MODULE.PackagedWheelError, "content mismatch"):
                MODULE._verify_catalog_payload(root, wheel)
            with ZipFile(wheel, "w") as archive:
                for name in paths[1:]:
                    archive.write(root / name, name)
            with self.assertRaisesRegex(MODULE.PackagedWheelError, "INDEX.csv"):
                MODULE._verify_catalog_payload(root, wheel)

    def test_masterplan_and_probe_contract_is_present(self) -> None:
        # The expensive build/install/import execution runs as a registered architecture
        # validator in CI. This unit test protects the masterplan linkage and probe surface.
        layers = MODULE._load(ROOT, MODULE.LAYERS)
        master = MODULE._load(ROOT, MODULE.MASTER)
        MODULE._verify_masterplan_binding(master, layers)
        volume = next(v for v in master["volumes"] if v["key"] == "VOL-053")
        binding = next(b for b in layers["masterplan_bindings"] if b["volume_ref"] == "VOL-053")
        for changed in (
            {"gaps": ["unresolved"]},
            {"completion_checkbox": False},
            {"completion_checkbox_mark": "[ ]"},
            {"implementation_status": "planned"},
        ):
            with self.subTest(changed=changed), self.assertRaises(MODULE.PackagedWheelError):
                MODULE._verify_masterplan_binding({"volumes": [{**volume, **changed}]}, layers)
        with self.assertRaises(MODULE.PackagedWheelError):
            MODULE._verify_masterplan_binding(master, {
                **layers, "masterplan_bindings": [{**binding, "required_gap_texts": ["stale"]}],
            })


if __name__ == "__main__":
    unittest.main()
