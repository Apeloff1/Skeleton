"""Static route tests. No target is imported or executed."""
from __future__ import annotations

import json
import shutil
import unittest

from skeleton.repo_machine.runtime_trace import _python_imports
from skeleton.repo_machine.tracked_inventory import build_from_git
from tests import test_tracked_runtime_trace as fixtures


def launches(source):
    return [name for name, kind in _python_imports("skeleton/main.py", source.encode())
            if kind == "python-module-launch"]


class InterpreterLaunchTests(unittest.TestCase):
    def test_direct_alias_and_guarded_isolation_worker(self):
        self.assertEqual(launches(
            "from subprocess import Popen as spawn\n"
            "import sys as interpreter\n"
            "def start(self):\n"
            "    command = [interpreter.executable, '-u', '-m', 'skeleton.worker']\n"
            "    try:\n"
            "        self.process = spawn(command, close_fds=True)\n"
            "    except OSError: raise\n"
            "spawn((interpreter.executable, '-m', 'skeleton.other', '--stdio'))\n"
        ), ["skeleton.other", "skeleton.worker"])

    def test_no_guessing_from_metadata_mutation_shadowing_or_shell(self):
        command = "[sys.executable, '-m', 'skeleton.worker']"
        self.assertEqual(launches(f"def other(): import sys, subprocess\nsubprocess.run({command})"), [])
        for source in (
            f"metadata = {command}",
            f"runtime.run({command})",
            f"subprocess.run({command}, shell=True)",
            f"subprocess.run({command}, executable=custom)",
            f"subprocess.run({command}, **options)",
            f"cmd = {command}\ncmd.clear()\nsubprocess.Popen(cmd)",
            f"cmd = {command}\nsubprocess.Popen(cmd, env=prepare(cmd))",
            f"sys = fake\nsubprocess.run({command})",
            f"sys.executable = fake\nsubprocess.run({command})",
            f"subprocess.run = fake\nsubprocess.run({command})",
            f"def start(subprocess):\n    subprocess.run({command})",
            "subprocess.run(['python', '-m', 'skeleton.worker'])",
            "subprocess.run([sys.executable, '-m', selected])",
            "subprocess.run([sys.executable, '-m', '../worker'])",
            "subprocess.run([sys.executable, '-c', '-m', 'skeleton.worker'])",
        ):
            with self.subTest(source=source):
                self.assertEqual(launches("import sys, subprocess\n" + source), [])


@unittest.skipUnless(shutil.which("git"), "Git is required")
class PinnedRouteTests(unittest.TestCase):
    def setUp(self):
        # Reuse the temporary assembly, services and Expo atlas contracts.
        self.repo = fixtures.TrackedRuntimeTests()
        self.addCleanup(self.repo.doCleanups)
        self.repo.setUp()

    def trace(self, files):
        for path, source in files.items():
            self.repo.write(path, source)
        self.repo.commit()
        bundle = build_from_git(self.repo.root, trace=True)
        return {r["path"]: r["runtime"] for r in map(json.loads, bundle["files.jsonl"].splitlines())}

    def test_package_launch_resolves_main_and_traverses_its_imports(self):
        rows = self.trace({
            "skeleton/main.py": (
                "import sys, subprocess\n"
                "subprocess.run([sys.executable, '-m', 'skeleton.job'])\n"
                "subprocess.run([sys.executable, '-m', 'skeleton.empty'])\n"
            ),
            "skeleton/job.py": "",
            "skeleton/job/__init__.py": "",
            "skeleton/job/__main__.py": "raise RuntimeError('do not execute')\nfrom . import child",
            "skeleton/job/child.py": "",
            "skeleton/empty/__init__.py": "",
        })
        self.assertEqual(rows["skeleton/job/__main__.py"]["edge"], "python-module-launch")
        self.assertEqual(rows["skeleton/job/child.py"]["from"], "skeleton/job/__main__.py")
        for path in ("skeleton/job.py", "skeleton/empty/__init__.py"):
            self.assertEqual(rows[path]["state"], "untraced-source")

    def test_metro_platform_order_and_transitive_route_constraints(self):
        files = {
            "frontend/app/index.tsx": (
                "import '@/Player'; import '@/dock'; import '@/First'; "
                "import '@/Explicit.tsx'; import 'External';"
            ),
            "frontend/src/Player.web.tsx": "import './Shared';",
            "frontend/src/Shared.ts": "import './Child';",
            "frontend/src/Player.tsx": "import './Mobile';",
        }
        linked = ("Player.web.tsx", "Player.tsx", "Shared.ts", "Child.web.ts", "Mobile.native.ts",
                  "dock/index.ios.tsx", "dock/index.native.tsx", "dock/index.web.tsx", "First.ts", "Explicit.tsx")
        unlinked = ("Child.native.ts", "Child.ts", "Mobile.web.ts", "dock/index.tsx", "First.web.tsx",
                    "Explicit.web.tsx", "External.web.ts")
        for name in (*linked, *unlinked):
            files.setdefault("frontend/src/" + name, "")
        rows = self.trace(files)
        for name in linked:
            self.assertEqual(rows["frontend/src/" + name]["state"], "linked", name)
        for name in unlinked:
            self.assertEqual(rows["frontend/src/" + name]["state"], "untraced-source", name)
