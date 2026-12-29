"""Installed diagnostics must not import fixture workers, suites, or test packages."""
from __future__ import annotations

from pathlib import Path
import subprocess
import sys

import pytest


def test_standalone_installed_paths_without_case_tree(tmp_path):
    """Catch transitive imports in a fresh interpreter even if pytest imported fixtures."""
    probe = """
import sys
sys.path.insert(0, sys.argv[1])
class NoFixtures:
    def find_spec(self, fullname, path=None, target=None):
        if (fullname == "skeleton.testing" or fullname.startswith("skeleton.testing.")
                or fullname.endswith((".offline_cognition.core.testing", ".learning.test_isolation_score"))):
            raise AssertionError("diagnostics imported " + fullname)
sys.meta_path.insert(0, NoFixtures())

import skeleton
from skeleton.app.runtime import CapabilityLoader
from skeleton.app.ai_diagnostics import _reasoning
from skeleton.ai.runtime.operational_ai.agent_fabric.assurance.measurements import measure

loader = CapabilityLoader()
assert not loader.is_loaded("testing")
runner = loader.resolve("testing")
assert loader.resolve("testing") is runner
assert runner.TestScaffold is skeleton.TestScaffold
assert runner.TestOutcome is skeleton.TestOutcome
assert runner.TestCase is skeleton.TestCase
assert runner.TestScaffold().snapshot() == {"status":"not_booted"}
assert _reasoning() == {"families": 64, "profile_cases": 2560,
                        "pure_checks": 2048, "absent_owner_checks": 256}
measured = measure("learning", "test_isolation_score",
                   {"independent_test_cases": 3, "total_test_cases": 4})
assert measured["value"] == 0.75
assert measured["assessment"] == "observed-only-not-model-or-release-certification"
"""
    result = subprocess.run([sys.executable, "-I", "-B", "-c", probe, str(Path(__file__).resolve().parents[1])],
                            cwd=tmp_path, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr
    assert not list(tmp_path.iterdir())


def test_old_and_new_entry_points_share_owners():
    import skeleton.testing
    from skeleton.testing import scaffold
    from skeleton.app.runtime import load_capability
    from skeleton.ai.runtime.operational_ai.agent_fabric.assurance.measurements.learning import (
        holdout_isolation, test_isolation_score,
    )

    runner = load_capability("testing")
    for name in ("TestCase", "TestOutcome", "TestScaffold", "TestRunner"):
        assert getattr(skeleton.testing, name) is getattr(scaffold, name) is getattr(runner, name)
    assert test_isolation_score.measure is holdout_isolation.measure


@pytest.mark.parametrize("operation", ["native", "memory", "replay", "recover"])
def test_storage_and_worker_exercises_stay_in_the_fixture_harness(operation):
    from skeleton.ai.runtime.operational_ai.offline_cognition.core import diagnostics, testing
    from skeleton.ai.runtime.operational_ai.offline_cognition.core.contracts import CognitionError

    for attack in (False, True):
        with pytest.raises(CognitionError, match="external owner"):
            diagnostics.exercise("tokenizer_bridge", operation, attack=attack)
        assert testing.exercise("tokenizer_bridge", operation, attack=attack)


def test_holdout_count_cannot_exceed_population():
    from skeleton.ai.runtime.operational_ai.agent_fabric.assurance.measurements import measure
    from skeleton.ai.runtime.operational_ai.agent_fabric.core.errors import Invalid

    with pytest.raises(Invalid):
        measure("learning", "test_isolation_score", {"independent_test_cases": 3, "total_test_cases": 2})
