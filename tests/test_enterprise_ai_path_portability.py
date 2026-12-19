"""Exercise Windows contract path spelling against the real repository data."""
from __future__ import annotations

import importlib.util
from pathlib import Path, PureWindowsPath

import pytest


ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("name", [
    "check_enterprise_ai_superiority",
    "check_enterprise_ai_implementation_notes",
])
def test_windows_paths_preserve_canonical_machine_authorities(monkeypatch, name):
    specification = importlib.util.spec_from_file_location(name, ROOT / "scripts" / (name + ".py"))
    module = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(module)

    class Repository:
        """Bridge Windows relative paths to this test host's actual files."""
        def resolve(self):
            return self

        def __truediv__(self, relative):
            return ROOT / relative.as_posix()

    repository = Repository()

    def windows_path(value):
        return repository if value is repository else PureWindowsPath(value)

    for field in ("POLICY", "MASTER_PLAN", "COMPETITIVE_LADDER", "COMPETITIVE_BENCHMARK",
                  "INDEX", "MASTER", "SUPERIORITY"):
        if hasattr(module, field):
            monkeypatch.setattr(module, field, PureWindowsPath(getattr(module, field)))
    monkeypatch.setattr(module, "Path", windows_path)

    assert str(PureWindowsPath("machine/authority.json")) == "machine\\authority.json"
    result = module.validate(repository)
    assert result["status"] == "valid"
    assert result.get("superior_profiles", 0) == 0
