"""Protect the order and public API of the generated Rosetta curriculum."""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys

import pytest

# Ordered JSON digests of the original four generated tables before partitioning.
_TABLES = {
    "ROSETTA_TRACKS": (102, "e1fe68b3a4d008e6113f90166e8cfe1088c547f9fad43253b13792ac647804ce"),
    "ROSETTA_SUBJECTS": (1517, "fa8e73862eac453ebb37e36603eb3ce7a91df50d8b77ec147154d7ad2cc81dc6"),
    "ROSETTA_QUIZZES": (1517, "e9ba2c51af5a2d88bf6d78eaa64b2484a00ae2ebb4c30cbed86b10def0cb2419"),
    "ROSETTA_KNOWLEDGE": (1517, "32158f25d24b8ea6563d29d85abdeaf9a39426a730662f4a52f75ed198902f84"),
}
_BACKEND = Path(__file__).resolve().parents[1] / "backend"


def test_original_curriculum_and_reexported_object_identity():
    from backend.seeds import rosetta_curriculum as curriculum
    from backend.seeds import rosetta_knowledge, rosetta_subjects

    assert curriculum.ROSETTA_SUBJECTS is rosetta_subjects.ROSETTA_SUBJECTS
    assert curriculum.ROSETTA_KNOWLEDGE is rosetta_knowledge.ROSETTA_KNOWLEDGE
    assert set(curriculum.__all__) == set(_TABLES)
    for name, (length, digest) in _TABLES.items():
        table = getattr(curriculum, name)
        assert len(table) == length
        raw = json.dumps(table, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        assert sha256(raw.encode()).hexdigest() == digest


@pytest.mark.parametrize("path,check", [
    (_BACKEND, """
from core import lazy_registry
tables = lazy_registry.seed("rosetta_curriculum")
subjects = lazy_registry.seed("rosetta_subjects")
knowledge = lazy_registry.seed("rosetta_knowledge")
assert not any(name.startswith("seeds.rosetta_") for name in sys.modules)
assert tables.ROSETTA_SUBJECTS is subjects.ROSETTA_SUBJECTS
assert tables.ROSETTA_KNOWLEDGE is knowledge.ROSETTA_KNOWLEDGE
from seeds.rosetta_curriculum import ROSETTA_TRACKS, ROSETTA_QUIZZES
assert tables.ROSETTA_TRACKS is ROSETTA_TRACKS and tables.ROSETTA_QUIZZES is ROSETTA_QUIZZES
"""),
    (_BACKEND / "seeds", """
import rosetta_curriculum as tables
assert len(tables.ROSETTA_SUBJECTS) == len(tables.ROSETTA_KNOWLEDGE) == 1517
"""),
])
def test_deferred_and_standalone_imports(path, check, tmp_path):
    probe = "import sys\nsys.path.insert(0, sys.argv[1])\n" + check
    subprocess.run([sys.executable, "-I", "-B", "-c", probe, str(path)],
                   check=True, cwd=tmp_path, timeout=60)
