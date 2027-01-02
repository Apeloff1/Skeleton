"""Fail-closed CI tier admission tests for pinned maintenance triggers."""
from pathlib import Path
import unittest

from scripts.check_ci_workflow_tiers import self_only_maintenance_trigger


ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"


class SelfOnlyMaintenanceAdmissionTests(unittest.TestCase):
    def test_only_two_exact_manual_maintenance_triggers_are_admitted(self):
        for name in (
            "expo54-lockfile-repair.yml",
            "historical-zero-job-canary.yml",
        ):
            with self.subTest(name=name):
                source = (WORKFLOWS / name).read_text(encoding="utf-8")
                self.assertTrue(self_only_maintenance_trigger(name, source))
                self.assertFalse(
                    self_only_maintenance_trigger("renamed-" + name, source)
                )
                self.assertFalse(
                    self_only_maintenance_trigger(
                        name, source.replace("on:\n", "on:\n  pull_request:\n", 1)
                    )
                )
                self.assertFalse(
                    self_only_maintenance_trigger(
                        name, source.replace("on:\n", "on:\n  schedule:\n", 1)
                    )
                )
                self.assertFalse(
                    self_only_maintenance_trigger(name, source + "\non:\n  push:\n")
                )

    def test_reintroducing_push_or_dispatch_inputs_loses_admission(self):
        for name in ("expo54-lockfile-repair.yml", "historical-zero-job-canary.yml"):
            source = (WORKFLOWS / name).read_text(encoding="utf-8")
            for change in (
                "  push:\n    branches: [main]\n    paths: ['**']",
                f"  push:\n    branches: [main]\n    paths: ['.github/workflows/{name}']",
                "  workflow_dispatch:\n    inputs:\n      candidate: {type: string}",
                "  workflow_dispatch: {inputs: {candidate: {type: string}}}",
                "  workflow_dispatch:\n  workflow_dispatch:",
            ):
                with self.subTest(name=name, change=change):
                    changed = source.replace("  workflow_dispatch:", change, 1)
                    self.assertNotEqual(source, changed)
                    self.assertFalse(self_only_maintenance_trigger(name, changed))


if __name__ == "__main__":
    unittest.main()
