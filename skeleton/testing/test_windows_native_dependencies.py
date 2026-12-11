"""Reject native constraint graphs that cannot satisfy canonical root metadata."""

from pathlib import Path
import tomllib

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version


ROOT = Path(__file__).resolve().parents[2]


def test_native_pins_satisfy_every_root_and_local_inference_requirement():
    metadata = tomllib.loads((ROOT / "pyproject.toml").read_text())
    lines = (ROOT / "packaging/windows/native-constraints.txt").read_text().splitlines()
    pins = {}
    for line in lines:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        requirement = Requirement(line)
        specifiers = list(requirement.specifier)
        assert len(specifiers) == 1 and specifiers[0].operator == "==", line
        assert not requirement.extras and not requirement.marker and not requirement.url, line
        name = canonicalize_name(requirement.name)
        assert name not in pins, line
        pins[name] = Version(specifiers[0].version)
    project = metadata["project"]
    requirements = project["dependencies"] + project["optional-dependencies"]["local-inference"]
    for text in requirements:
        requirement = Requirement(text)
        name = canonicalize_name(requirement.name)
        assert name in pins, f"Unpinned native dependency: {text}"
        assert pins[name] in requirement.specifier, f"Native pin conflicts with {text}: {pins[name]}"
