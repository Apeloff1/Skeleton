"""Regression for canonical quality/automation CI dependency floors."""
from __future__ import annotations

import re
import unittest

from scripts.check_ci_runtime_dependency_parity import CHECKS, ROOT, validate, validate_source


class CiRuntimeDependencyFloorContract(unittest.TestCase):
    def test_exact_mongo_and_zstandard_ci_pins_match_the_backend(self) -> None:
        pin = re.compile(r"\b(?:motor|pymongo|zstandard)==[\w.+-]+", re.IGNORECASE)
        requirements = (ROOT / "backend/requirements.txt").read_text(encoding="utf-8")
        supported = {line.strip().lower() for line in requirements.splitlines() if pin.fullmatch(line.strip())}
        observed = set()
        for workflow in (ROOT / ".github/workflows").glob("*.y*ml"):
            for spec in pin.findall(workflow.read_text(encoding="utf-8")):
                self.assertIn(spec.lower(), supported, f"Stale dependency in {workflow.name}: {spec}")
                observed.add(spec.lower())
        self.assertEqual(observed, supported)

    def test_current_workflow_versions_match_supported_floors(self) -> None:
        self.assertEqual(validate(), [])

    def test_missing_install_step_fails_closed(self) -> None:
        self.assertTrue(validate_source("merge-readiness.yml", "name: Merge Readiness\n"))

    def test_old_unit_dependencies_are_rejected(self) -> None:
        name = "merge-readiness.yml"
        path = ROOT / ".github" / "workflows" / name
        content = path.read_text(encoding="utf-8")
        old = content.replace('"httpx>=0.28.1,<1"', '"httpx>=0.27,<1"')
        self.assertNotEqual(old, content)
        issues = validate_source(name, old)
        self.assertTrue(any("httpx>=0.28.1,<1" in issue for issue in issues))

    def test_old_backend_quality_floor_is_rejected(self) -> None:
        name = "backend-quality.yml"
        content = (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
        old = content.replace('"pydantic-settings>=2.15.0,<3"',
                              '"pydantic-settings>=2.1,<3"', 1)
        self.assertNotEqual(old, content)
        self.assertTrue(any("pydantic-settings>=2.15.0" in issue
                            for issue in validate_source(name, old)))

    def test_integration_smoke_httpx_matches_backend_minimum(self) -> None:
        marker = ("merge-readiness.yml", "Install backend and integration runtime")
        self.assertIn("httpx>=0.28.1,<1", CHECKS[marker])
        self.assertEqual(validate(), [])

    def test_integration_smoke_old_httpx_floor_is_rejected(self) -> None:
        name = "merge-readiness.yml"
        source = (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
        old = source.replace(
            '"pytest>=8,<9" "httpx>=0.28.1,<1"',
            '"pytest>=8,<9" "httpx>=0.27,<1"',
        )
        self.assertNotEqual(old, source)
        errors = validate_source(name, old)
        self.assertTrue(any("Install backend and integration runtime" in issue
                            and "httpx>=0.28.1,<1" in issue for issue in errors))

    def test_ruff_patch_floor_is_covered_by_security_gate(self) -> None:
        marker = ("merge-readiness.yml", "Install focused quality dependencies")
        self.assertIn("ruff==0.17.2", CHECKS[marker])


if __name__ == "__main__":
    unittest.main()
