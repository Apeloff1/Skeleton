"""Temporary repositories pin the complete app trace without loading inspected code."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from skeleton.repo_machine.atlas import placement_for_path
from skeleton.repo_machine.config import load_machine_config
from skeleton.repo_machine.tracked_inventory import TrackedAtlasError, build_from_git, main


@unittest.skipUnless(shutil.which("git"), "Git is required")
class TrackedRuntimeTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.git("init", "-q")
        self.files = {
            ".machine/repository.toml": (
                '[repository]\nname="fixture"\n[policy]\n[[zone]]\n'
                'name="app"\nprefixes=["backend/","frontend/","skeleton/"]\nowner="app-team"\n'
            ),
            "machine/architecture.json": json.dumps({
                "canonical_roots": [{"path": name, "class": "runtime"} for name in ("frontend", "backend", "skeleton")],
            }),
            "machine/manifest.json": json.dumps({
                "application_assembly": {"contract": "skeleton/app/manifest.json", "canonical_shell": "/product"},
                "entrypoints": {"app_status": "python -m skeleton app status"},
            }),
            "machine/ai_file_tree.json": json.dumps({"mappings": [{
                "source": "skeleton/lib", "destination": "skeleton/ai/lib", "source_exclusions": ["exclude"],
            }]}),
            "skeleton/app/manifest.json": json.dumps({"services": [
                {"path": "frontend", "canonical": True, "kind": "expo"},
                {"path": "skeleton", "canonical": True, "kind": "fastapi", "role": "engine-api",
                 "entrypoint": "skeleton.main:create_app"},
                {"path": "backend", "canonical": True, "kind": "fastapi", "role": "application-api",
                 "entrypoint": "server:app"},
            ]}),
            "skeleton/__main__.py": "import skeleton.tools\n",
            "skeleton/tools.py": "raise RuntimeError('never execute inspected sources')\n",
            "skeleton/main.py": "from .lib import x\nimport importlib\nimportlib.import_module('skeleton.lazy')\n",
            "skeleton/lazy.py": "",
            "skeleton/lib/__init__.py": "",
            "skeleton/lib/x.py": "from . import y\n",
            "skeleton/lib/y.py": "from . import x\n",
            "skeleton/lib/exclude/q.py": "",
            "skeleton/ai/lib/x.py": "",
            "skeleton/ai/lib/exclude/q.py": "",
            "backend/server.py": "from core import routes_registry\n",
            "backend/core/routes_registry.py": (
                'KNOWN_ROUTES: list = [("routes.forge","router")]\n'
                'KNOWN_ROUTES_WITH_PREFIX = [("routes.other", "router", "/api")]\n'
            ),
            "backend/routes/forge.py": "import core.owner\n",
            "backend/routes/other.py": "",
            "backend/core/owner.py": "",
            "core/owner.py": "",
            "frontend/tsconfig.json": '{"compilerOptions":{"paths":{"@/*":["./src/*"]}}}',
            "frontend/app/index.tsx": "",
            "frontend/app/_layout.tsx": "",
            "frontend/app/product.tsx": "import { INSTALLED_SURFACES } from '@/product/surfaceAtlas';",
            "frontend/src/product/surfaceAtlas.ts": "export const INSTALLED_SURFACES = [{\n  href: '/',\n}, {\n  href: '/product',\n}, {\n  href: '/forge',\n}];",
            "frontend/app/(account)/forge/index.tsx": (
                'import { Panel } from "@/panel";\n'
                '/* require("@/dead") */\n'
                '// import "@/dead"\n'
                'import type { Gone } from "@/dead";\n'
                'const noise = "import(\'@/dead\')";\n'
            ),
            "frontend/src/panel/index.ts": "export { Panel } from '../Panel';",
            "frontend/src/Panel.tsx": "const extra = import('./Extra');",
            "frontend/src/Extra.ts": "require('./icon.png')",
            "frontend/src/icon.png": "binary",
            "frontend/src/dead.ts": "export type Gone = string;",
            "tests/test_unused.py": "import core.owner\n",
            "satellites/branch-snapshots/x.py": "import core.owner\n",
        }
        for path, text in self.files.items():
            self.write(path, text)
        self.commit()

    def write(self, name, text):
        destination = self.root / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(text, encoding="utf-8")

    def git(self, *args):
        return subprocess.run(
            ["git", *args], cwd=self.root, check=True, capture_output=True, text=True
        ).stdout.strip()

    def commit(self):
        self.git("add", ".")
        self.git("-c", "user.name=Atlas", "-c", "user.email=atlas@example.invalid", "commit", "-qm", "fixture")

    def test_canonical_entrypoints_registry_package_and_expo_edges(self):
        bundle = build_from_git(self.root, trace=True)
        rows = {r["path"]: r["runtime"] for r in map(json.loads, bundle["files.jsonl"].splitlines())}
        meta = json.loads(bundle["manifest.json"])["runtime_trace"]
        self.assertEqual(set(self.files), rows.keys())
        self.assertEqual(sum(meta["states"].values()), len(self.files))
        self.assertEqual(sum(meta["roles"].values()), len(self.files))
        self.assertEqual(sum(meta["first_edge_counts"].values()), meta["states"]["entry"] + meta["states"]["linked"])
        self.assertEqual(sum(meta["untraced_source_by_zone"].values()), meta["states"]["untraced-source"])
        self.assertEqual(meta["issues"], {})
        self.assertEqual(rows["backend/core/owner.py"]["from"], "backend/routes/forge.py")
        self.assertEqual(rows["backend/routes/other.py"]["edge"], "backend-registry")
        self.assertEqual(rows["core/owner.py"]["state"], "untraced-source")
        self.assertEqual(rows["tests/test_unused.py"]["role"], "test")
        self.assertEqual(rows["satellites/branch-snapshots/x.py"]["role"], "branch-snapshot")
        self.assertEqual(rows["skeleton/tools.py"]["from"], "skeleton/__main__.py")
        self.assertEqual(rows["skeleton/lazy.py"]["edge"], "literal-loader")
        self.assertEqual(rows["skeleton/lib/y.py"]["from"], "skeleton/lib/x.py")
        self.assertEqual(rows["skeleton/ai/lib/x.py"]["mapped_source"], "skeleton/lib/x.py")
        self.assertEqual(rows["skeleton/ai/lib/x.py"]["state"], "untraced-mirror")
        self.assertEqual(rows["skeleton/ai/lib/exclude/q.py"]["state"], "untraced-source")
        self.assertEqual(rows["frontend/src/dead.ts"]["state"], "untraced-source")
        path, chain = "frontend/src/icon.png", []
        while path:
            chain.append(path)
            path = rows[path].get("from")
        self.assertEqual(chain, [
            "frontend/src/icon.png", "frontend/src/Extra.ts", "frontend/src/Panel.tsx", "frontend/src/panel/index.ts",
            "frontend/app/(account)/forge/index.tsx", "frontend/src/product/surfaceAtlas.ts", "frontend/app/product.tsx",
        ])

    def test_facade_is_a_pinned_import_relationship_never_a_byte_copy(self):
        dest = "skeleton/ai/lib/x.py"
        source = "skeleton/lib/x.py"
        self.write(dest, "from skeleton.lib import x as _canonical\n")
        self.write("machine/ai_file_tree.json", json.dumps({"mappings": [{
            "id": "owner", "source": "skeleton/lib", "destination": "skeleton/ai/lib", "kind": "tree",
            "source_git_object_sha": self.git("rev-parse", "HEAD:skeleton/lib"),
            "parity_exceptions": [{"path": "x.py", "mode": "compatibility_facade",
                                   "facade_required_import": "from skeleton.lib import x as _canonical"}],
        }]}))
        self.commit()
        self.write(dest, "# Local edits cannot substitute for HEAD\n")
        result = build_from_git(self.root, require_facade=(dest,), explain=(source, dest))
        original, wrapper = json.loads(result["routes.json"])["paths"]
        self.assertEqual(original["compatibility_paths"], [dest])
        self.assertEqual(wrapper["facade"]["status"], "owner-linked")
        self.assertEqual(wrapper["mirror"]["status"], "separate-review")
        self.assertEqual(wrapper["direct_route"], [])
        self.assertIsNone(wrapper["implementation"])
        self.assertTrue(wrapper["mirror"]["source_route"])
        for option in ("require_implementation", "require_trace", "require_mirror"):
            with self.assertRaises(TrackedAtlasError):
                build_from_git(self.root, **{option: (dest,)})
        self.write(source, "# Source pin no longer matches\n")
        self.commit()
        with self.assertRaisesRegex(TrackedAtlasError, "stale-source-pin"):
            build_from_git(self.root, require_facade=(dest,))

    def test_facade_rejects_nested_text_and_incorrect_imports(self):
        dest = "skeleton/ai/compat.py"
        req = "from skeleton.tools import"
        self.write("machine/ai_file_tree.json", json.dumps({"mappings": [{
            "id": "compat", "source": "skeleton/tools.py", "destination": dest, "kind": "file",
            "source_git_object_sha": self.git("rev-parse", "HEAD:skeleton/tools.py"),
            "parity_mode": "compatibility_facade", "facade_required_import": req,
        }]}))
        for body in (f"# {req} x", f'"""{req} x"""', f"if False:\n    {req} x",
                     f"from skeleton.tools_shadow import x  # {req} x", "from .tools import x", "a = "):
            with self.subTest(body=body):
                self.write(dest, body)
                self.commit()
                with self.assertRaisesRegex(TrackedAtlasError, "missing-owner-import"):
                    build_from_git(self.root, require_facade=(dest,))
        self.write(dest, req + " (\n    x,\n)\n")
        self.commit()
        self.assertTrue(build_from_git(self.root, require_facade=(dest,)))
        self.write("skeleton/__main__.py", "")
        self.commit()
        with self.assertRaisesRegex(TrackedAtlasError, "owner-unresolved"):
            build_from_git(self.root, require_facade=(dest,))

    def test_launch_cohort_accounts_for_changes_cycles_and_new_sources(self):
        from skeleton.repo_machine.tracked_inventory import publish
        self.write("skeleton/alpha.py", "from . import beta\n")
        self.write("skeleton/beta.py", "from . import alpha\n")
        self.write("skeleton/start.py", "pass\n")
        self.commit()
        with tempfile.TemporaryDirectory() as temp:
            previous = Path(temp) / "old"
            output = Path(temp) / "new"
            publish(build_from_git(self.root, review_gaps=True), previous)
            self.write("skeleton/tools.py", "import skeleton.start\n")
            self.write("skeleton/added.py", "pass\n")
            self.write("scripts/ref.py", "import skeleton.alpha\n")
            (self.root / "frontend/src/dead.ts").unlink()
            self.commit()
            args = ["--root", str(self.root), "--output", str(output),
                    "--review-against", str(previous), "--require-integrated"]
            self.assertEqual(main(args), 2)
            report = json.loads((output / "manifest.json").read_bytes())["launch_review"]
            rows = {r["path"]: r for r in map(json.loads, (output / "launch-review.jsonl").read_bytes().splitlines())}
            self.assertEqual(report["total"], len(rows))
            self.assertEqual(report["blocked"], len(rows) - 1)
            self.assertEqual(report["added"], 1)
            self.assertIsNone(rows["skeleton/added.py"]["baseline_oid"])
            self.assertEqual(rows["skeleton/start.py"]["route"][-2]["path"], "skeleton/tools.py")
            self.assertFalse(rows["skeleton/start.py"]["blocked"])
            self.assertTrue(rows["frontend/src/dead.ts"]["blocked"])
            self.assertIsNone(rows["frontend/src/dead.ts"]["oid"])
            self.assertEqual(rows["skeleton/beta.py"]["group"], "skeleton/alpha.py")
            self.assertEqual(rows["skeleton/alpha.py"]["group_paths"], 2)
            self.assertEqual(rows["skeleton/alpha.py"]["references"], {"tooling": ["scripts/ref.py"]})
            self.assertEqual(rows["core/owner.py"]["references"], {"test": ["tests/test_unused.py"]})
            self.assertTrue(rows["core/owner.py"]["blocked"])
            self.assertEqual(main([*args, "--check"]), 2)
            with (previous / "review.jsonl").open("ab") as f:
                f.write(b"\n")
            self.assertEqual(main(args), 1)

    def test_review_components_are_separate_from_production_routes(self):
        first, second, third = ("skeleton/" + key + ".py" for key in ("first", "second", "third"))
        self.write(first, 'import skeleton.second\nif __name__ == "__main__":\n    raise SystemExit(1)\n')
        self.write(second, "import skeleton.third\nimport skeleton.tools\n")
        self.write(third, 'import skeleton.second\n# if __name__ == "__main__":\n')
        self.write("skeleton/broken.py", "if !!!")
        self.write("skeleton/tools.py", "import tests.test_unused")
        self.commit()
        base = build_from_git(self.root, trace=True)
        result = build_from_git(self.root, review_gaps=True, explain=(first,))
        for key in ("files.jsonl", "groups.json", "exact-duplicates.json"):
            self.assertEqual(base[key], result[key])
        self.assertNotIn("review.jsonl", base)
        review = {r["path"]: r for r in map(json.loads, result["review.jsonl"].splitlines())}
        meta = json.loads(result["manifest.json"])
        self.assertEqual(meta["runtime_trace"], json.loads(base["manifest.json"])["runtime_trace"])
        self.assertEqual(meta["review"]["paths"], len(review))
        self.assertEqual(meta["review"]["main_candidates"], 1)
        self.assertEqual(review[first]["component_size"], 3)
        self.assertEqual(review[first]["kind"], "root")
        self.assertEqual(review[third]["component"], first)
        self.assertTrue(review[first]["main_candidate"])
        self.assertNotIn("main_candidate", review[third])
        self.assertEqual(review[second]["callers"], [first, third])
        self.assertEqual(review[second]["linked_dependencies"], ["skeleton/tools.py"])
        self.assertEqual(review["skeleton/broken.py"]["kind"], "unparsed-input")
        self.assertEqual(review["tests/test_unused.py"]["kind"], "incomplete")
        self.assertEqual(review["skeleton/ai/lib/x.py"]["source"], "skeleton/lib/x.py")
        self.assertEqual(review["frontend/src/dead.ts"]["kind"], "isolated")
        self.assertNotIn("skeleton/tools.py", review)
        self.assertEqual(json.loads(result["routes.json"])["paths"][0]["review"]["kind"], "root")
        with self.assertRaisesRegex(TrackedAtlasError, "no static application path"):
            build_from_git(self.root, review_gaps=True, require_trace=(first,))

    def test_mirror_evidence_binds_each_exact_pair_to_the_source_tree_at_head(self):
        self.write("skeleton/ai/lib/x.py", self.files["skeleton/lib/x.py"])
        self.write("skeleton/ai/lib/y.py", self.files["skeleton/lib/y.py"])
        self.write("skeleton/ai/tools.py", self.files["skeleton/tools.py"])
        tree_pin = self.git("rev-parse", "HEAD:skeleton/lib")
        tool_pin = self.git("rev-parse", "HEAD:skeleton/tools.py")
        mappings = [
            {"id": "lib", "kind": "tree", "source": "skeleton/lib", "destination": "skeleton/ai/lib",
             "source_git_object_sha": tree_pin, "source_exclusions": ["exclude"]},
            {"id": "tools", "kind": "file", "source": "skeleton/tools.py", "destination": "skeleton/ai/tools.py",
             "source_git_object_sha": tool_pin},
        ]
        self.write("machine/ai_file_tree.json", json.dumps({"mappings": mappings}))
        self.commit()

        def evidence():
            bundle = build_from_git(self.root, trace=True)
            groups = json.loads(bundle["exact-duplicates.json"])["groups"]
            meta = json.loads(bundle["manifest.json"])
            self.assertEqual(sum(meta["duplicate_group_classifications"].values()), len(groups))
            self.assertTrue(all(g["review_required"] for g in groups))
            return {p: g["mirror"] for g in groups for p in g["paths"]}

        self.write("skeleton/lib/exclude/q.py", "non_mirrored = 1")
        before = evidence()
        self.assertEqual(before["skeleton/lib/x.py"], {
            "classification": "pinned-mirror-pair", "source": "skeleton/lib/x.py", "mapping_id": "lib",
        })
        self.assertEqual(before["skeleton/tools.py"]["classification"], "pinned-mirror-pair")
        self.commit()
        self.assertEqual(evidence()["skeleton/lib/x.py"]["classification"], "stale-source-pin")
        mappings[0].pop("source_git_object_sha")
        self.write("machine/ai_file_tree.json", json.dumps({"mappings": mappings}))
        self.write("backend/other.py", self.files["skeleton/tools.py"])
        self.commit()
        after = evidence()
        self.assertEqual(after["skeleton/lib/x.py"]["classification"], "missing-source-pin")
        self.assertEqual(after["skeleton/tools.py"]["classification"], "multiple-copies")

    def test_implementation_keeps_direct_and_mirror_paths_separate(self):
        src, dst = "skeleton/lib/x.py", "skeleton/ai/lib/x.py"
        self.write(dst, self.files[src])
        self.write("backend/third.py", self.files[src])
        self.write("skeleton/lib/unused.py", "unused = True")
        self.write("skeleton/ai/lib/unused.py", "unused = True")
        self.commit()
        pin = self.git("rev-parse", "HEAD:skeleton/lib")
        self.write("machine/ai_file_tree.json", json.dumps({"mappings": [{
            "id": "lib", "kind": "tree", "source": "skeleton/lib", "destination": "skeleton/ai/lib",
            "source_git_object_sha": pin, "source_exclusions": ["exclude"],
        }]}))
        self.commit()
        result = build_from_git(self.root, require_implementation=(src, dst))
        rows = {r["path"]: r["runtime"] for r in map(json.loads, result["files.jsonl"].splitlines())}
        self.assertEqual(rows[src]["pinned_copies"], [dst])
        self.assertEqual(rows[dst]["state"], "untraced-mirror")
        self.assertEqual(rows[dst]["mapping_id"], "lib")
        self.assertEqual(rows[dst]["mirror_status"], "pinned-source-linked")
        self.assertEqual(json.loads(result["manifest.json"])["runtime_trace"]["untraced_mirror_resolution"],
                         {"pinned-source-linked": 1, "pinned-source-untraced": 1})
        with self.assertRaisesRegex(TrackedAtlasError, "no static application path"):
            build_from_git(self.root, require_trace=(dst,))
        for path in ("backend/third.py", "skeleton/ai/lib/unused.py", "skeleton/lib/unused.py", ""):
            with self.assertRaisesRegex(TrackedAtlasError, "unresolved implementation"):
                build_from_git(self.root, require_implementation=(path,))
        self.write(dst, "modified = True")
        self.commit()
        with self.assertRaisesRegex(TrackedAtlasError, "content-mismatch"):
            build_from_git(self.root, require_implementation=(dst,))
        self.write(dst, self.files[src])
        self.write("skeleton/lib/elsewhere.py", "new = True")
        self.commit()
        with self.assertRaisesRegex(TrackedAtlasError, "stale-source-pin"):
            build_from_git(self.root, require_implementation=(dst,))

    def test_explain_reports_two_routes_and_strict_mirror_checks_an_imported_copy(self):
        src, dst = "skeleton/lib/x.py", "skeleton/ai/lib/x.py"
        self.write("skeleton/__main__.py", "import skeleton.ai.lib.x")
        self.write(dst, self.files[src])
        self.commit()
        self.write("machine/ai_file_tree.json", json.dumps({"mappings": [{
            "id": "x", "kind": "file", "source": src, "destination": dst,
            "source_git_object_sha": self.git("rev-parse", "HEAD:" + src),
        }]}))
        self.commit()
        result = build_from_git(self.root, require_mirror=(dst,), explain=(src, dst, dst))
        plans = json.loads(result["routes.json"])
        self.assertEqual(plans["commit"], self.git("rev-parse", "HEAD"))
        source, copy = plans["paths"]
        self.assertEqual(source["pinned_copies"], [dst])
        self.assertEqual(copy["mirror"]["source_route"], source["direct_route"])
        self.assertEqual(copy["direct_route"][0]["path"], "skeleton/__main__.py")
        self.assertEqual(copy["direct_route"][-1]["path"], dst)
        self.assertEqual(copy["implementation"], dst)
        with self.assertRaisesRegex(TrackedAtlasError, "tracked repository-relative"):
            build_from_git(self.root, explain=("../elsewhere",))
        self.write(dst, "other = True")
        self.commit()
        build_from_git(self.root, require_trace=(dst,))
        with self.assertRaisesRegex(TrackedAtlasError, "content-mismatch"):
            build_from_git(self.root, require_mirror=(dst,))
        (self.root / src).unlink()
        self.commit()
        with self.assertRaisesRegex(TrackedAtlasError, "missing-regular-source"):
            build_from_git(self.root, require_mirror=(dst,))

    def test_mirror_does_not_mask_a_broken_source_path(self):
        source, target = "skeleton/tools.py", "skeleton/ai/tools.py"
        self.write(source, "bad syntax!")
        self.write(target, "bad syntax!")
        self.commit()
        self.write("machine/ai_file_tree.json", json.dumps({"mappings": [{
            "id": "tools", "kind": "file", "source": source, "destination": target,
            "source_git_object_sha": self.git("rev-parse", "HEAD:" + source),
        }]}))
        self.commit()
        with self.assertRaisesRegex(TrackedAtlasError, "pinned-source-incomplete"):
            build_from_git(self.root, require_implementation=(target,))

    def test_no_mirror_credit_for_facades_exclusions_overlays_or_different_modes(self):
        files = ["exclude/q.py", "child/overlay.py", "facade.py", "mode.py"]
        for name in files:
            for directory in ("skeleton/lib", "skeleton/ai/lib"):
                self.write(f"{directory}/{name}", f"# unique {name}")
        self.commit()
        self.write("machine/ai_file_tree.json", json.dumps({"mappings": [{
            "id": "lib", "kind": "tree", "source": "skeleton/lib", "destination": "skeleton/ai/lib",
            "source_git_object_sha": self.git("rev-parse", "HEAD:skeleton/lib"),
            "source_exclusions": ["exclude"], "overlay_children": ["child"],
            "parity_exceptions": [{"path": "facade.py", "mode": "compatibility_facade"}],
        }]}))
        self.git("add", ".")
        self.git("update-index", "--chmod=+x", "skeleton/ai/lib/mode.py")
        self.git("-c", "user.name=Atlas", "-c", "user.email=atlas@example.invalid", "commit", "-qm", "modes")
        bundle = build_from_git(self.root, trace=True)
        groups = json.loads(bundle["exact-duplicates.json"])["groups"]
        kinds = {p: g["mirror"]["classification"] for g in groups for p in g["paths"]}
        self.assertEqual(kinds["skeleton/lib/mode.py"], "mode-or-type-mismatch")
        for name in files[:-1]:
            self.assertEqual(kinds[f"skeleton/lib/{name}"], "outside-byte-mapping")

    def test_operator_and_installer_contracts_are_traced_without_loading_entrypoints(self):
        for name in ("offline", "guarded", "operator", "windows", "console"):
            self.write("skeleton/" + name + ".py", "raise RuntimeError('must not execute')\n")
        self.write("packaging/windows/launcher_entry.py", "import skeleton.windows\n")
        self.write("packaging/windows/console_entry.py", "import skeleton.console\n")
        self.write("scripts/windows/build_installer.ps1", (
            '$EntryPoint = Join-Path $PayloadDir "packaging\\windows\\launcher_entry.py"\n'
            '$ConsoleEntryPoint = Join-Path $PayloadDir "packaging\\windows\\console_entry.py"\n'
        ))
        self.write("pyproject.toml", '[project.scripts]\nplay = "skeleton.operator:main"\n')
        app = json.loads(self.files["skeleton/app/manifest.json"])
        app["guarded_local_stack_v2"] = {"trusted_entrypoint": "skeleton.guarded"}
        self.write("skeleton/app/manifest.json", json.dumps(app))
        manifest = json.loads(self.files["machine/manifest.json"])
        manifest["offline_application"] = {
            "entrypoint": "python -m skeleton.offline", "http_owner": "skeleton/offline.py",
        }
        self.write("machine/manifest.json", json.dumps(manifest))
        self.commit()
        result = build_from_git(self.root, require_trace=("skeleton/windows.py", "skeleton/console.py"))
        entries = json.loads(result["manifest.json"])["runtime_trace"]["entries"]
        self.assertEqual(entries["skeleton/offline.py"], "offline-http")
        self.assertEqual(entries["skeleton/guarded.py"], "guarded-stack")
        self.assertEqual(entries["skeleton/operator.py"], "project-script:play")
        self.assertEqual(entries["packaging/windows/launcher_entry.py"], "windows-installer")
        self.write("pyproject.toml", '[project.scripts]\nplay = "skeleton.missing:main"\n')
        self.commit()
        with self.assertRaisesRegex(ValueError, "missing declared application module"):
            build_from_git(self.root, trace=True)

    def test_literal_loader_aliases_relative_paths_shadowing_and_package_priority(self):
        self.write("skeleton/main.py", (
            "from importlib import import_module as load\n"
            "import importlib as library\n"
            "load('.relative', package=__package__)\n"
            "library.import_module(name='..project', package='skeleton.nested')\n"
            "load('..outside', package=__package__)\n"
            "load('.unbound')\n"
            "load(target)\n"
            "def import_module(name): return name\n"
            "import_module('skeleton.unbound')\n"
            "import skeleton.both\n"
        ))
        for path in ("relative", "project", "unbound", "both", "both/__init__"):
            self.write(f"skeleton/{path}.py", "raise RuntimeError('never execute')\n")
        self.write("outside.py", "")
        self.commit()
        result = build_from_git(self.root, require_trace=(
            "skeleton/relative.py", "skeleton/project.py", "skeleton/both/__init__.py",
        ))
        rows = {r["path"]: r["runtime"] for r in map(json.loads, result["files.jsonl"].splitlines())}
        for name in ("skeleton/relative.py", "skeleton/project.py"):
            self.assertEqual(rows[name]["edge"], "literal-loader")
        for name in ("skeleton/unbound.py", "outside.py", "skeleton/both.py"):
            self.assertEqual(rows[name]["state"], "untraced-source")

    def test_gameforge_optional_loader_requires_a_literal_and_forwarded_module(self):
        router = "backend/routes/gameforge_studio.py"
        self.write("backend/server.py", self.files["backend/server.py"] + "from routes import gameforge_studio\n")
        self.write("backend/gameforge/real.py", "raise RuntimeError('never execute')\n")
        self.write("backend/gameforge/dynamic.py", "")
        source = (
            "def _try(path, attr):\n"
            "    try:\n"
            "        mod = __import__(path, fromlist=[attr])\n"
            "        return getattr(mod, attr)\n"
            "    except Exception: return None\n"
            "optional = _try('gameforge.real', 'run') or _try('gameforge.absent', 'run')\n"
            "dynamic = 'gameforge.dynamic'\n"
            "_try(dynamic, 'run')\n"
        )
        self.write(router, source)
        self.commit()
        result = build_from_git(self.root, require_trace=("backend/gameforge/real.py",))
        rows = {r["path"]: r["runtime"] for r in map(json.loads, result["files.jsonl"].splitlines())}
        self.assertEqual(rows["backend/gameforge/real.py"]["edge"], "studio-optional-loader")
        self.assertEqual(rows["backend/gameforge/dynamic.py"]["state"], "untraced-source")
        issues = json.loads(result["manifest.json"])["runtime_trace"]["issues"]
        self.assertEqual(issues["missing-optional-loader"], ["backend/gameforge/absent.py"])
        self.write(router, source.replace("__import__(path", "__import__(other"))
        self.commit()
        with self.assertRaisesRegex(TrackedAtlasError, "no static application path"):
            build_from_git(self.root, require_trace=("backend/gameforge/real.py",))

    def test_explicit_package_data_matches_are_independent_of_resource_reads(self):
        self.write("pyproject.toml", (
            '[project.scripts]\napp = "skeleton.main:run"\n[tool.setuptools.package-data]\n'
            '"skeleton.lib" = ["*.json", "cases/*/*.json", "cases/a/*.json", "absent/*.json"]\n'
        ))
        self.write("skeleton/main.py", (
            "from importlib import resources\n"
            "from importlib.resources import files as data\n"
            "resources.files('skeleton.lib').joinpath('catalog.json').read_text()\n"
            "data('skeleton.lib').joinpath('cases', 'a', '1.json').read_bytes()\n"
            "data('skeleton.lib').joinpath('missing.json').read_bytes()\n"
            "data('skeleton.lib').joinpath('escape.py').read_text()\n"
            "data('skeleton.lib').joinpath('..', 'outside.json').read_text()\n"
        ))
        catalog = "skeleton/lib/catalog.json"
        case = "skeleton/lib/cases/a/1.json"
        unused = "skeleton/lib/cases/b/2.json"
        excluded = ("skeleton/lib/.dot.json", "skeleton/lib/cases/3.json", "skeleton/lib/cases/a/b/4.json")
        for name in (catalog, case, unused, *excluded, "skeleton/outside.json", "skeleton/lib/escape.py"):
            self.write(name, "{}")
        self.commit()
        self.write(unused, "must ignore uncommitted changes")
        (self.root / catalog).unlink()
        result = build_from_git(self.root, require_trace=(catalog, case), require_package_data=(catalog, case, unused))
        rows = {r["path"]: r["runtime"] for r in map(json.loads, result["files.jsonl"].splitlines())}
        self.assertEqual(rows[case]["package_data"], ["skeleton/lib/cases/*/*.json", "skeleton/lib/cases/a/*.json"])
        self.assertEqual(rows[catalog]["edge"], "package-resource")
        self.assertEqual(rows[unused]["state"], "outside-source-trace")
        self.assertEqual(rows["skeleton/lib/escape.py"]["state"], "untraced-source")
        self.assertEqual(rows["skeleton/outside.json"]["state"], "outside-source-trace")
        for name in excluded:
            self.assertNotIn("package_data", rows[name])
        meta = json.loads(result["manifest.json"])["runtime_trace"]
        self.assertEqual(meta["package_data"]["files"], 3)
        self.assertEqual(meta["package_data"]["unmatched"], ["skeleton/lib/absent/*.json"])
        self.assertEqual(meta["issues"]["missing-resource"], ["skeleton/lib/missing.json"])
        with self.assertRaisesRegex(TrackedAtlasError, "no static application path"):
            build_from_git(self.root, require_trace=(unused,))
        with self.assertRaisesRegex(TrackedAtlasError, "no explicit package-data match"):
            build_from_git(self.root, require_package_data=(excluded[0],))

    def test_web_resource_requires_literal_read_and_explicit_package_inclusion(self):
        self.write("pyproject.toml", (
            '[project.scripts]\napp = "skeleton.main:run"\n[tool.setuptools.package-data]\n'
            '"skeleton.app" = ["assets/*"]\n'
        ))
        self.write("skeleton/main.py", (
            "from importlib.resources import files\n"
            "files('skeleton.app').joinpath('assets', 'player.js').read_text(encoding='utf-8')\n"
            "files('skeleton.app').joinpath('unpackaged.js').read_text()\n"
            "files('skeleton.app').joinpath('assets', 'source.py').read_text()\n"
            "files('skeleton.app').joinpath('assets', variable).read_text()\n"
        ))
        source = "skeleton/app/assets/player.js"
        missing = ("skeleton/app/assets/unused.js", "skeleton/app/unpackaged.js", "skeleton/app/assets/source.py")
        for path in (source, *missing):
            self.write(path, "")
        self.commit()
        result = build_from_git(self.root, require_trace=(source,), require_package_data=(source,))
        rows = {r["path"]: r["runtime"] for r in map(json.loads, result["files.jsonl"].splitlines())}
        self.assertEqual(rows[source]["edge"], "package-resource")
        for path in missing:
            self.assertEqual(rows[path]["state"], "untraced-source")

    def test_package_data_refuses_unsafe_globs_and_symlinks(self):
        project = '[project.scripts]\napp = "skeleton.main:run"\n[tool.setuptools.package-data]\n'
        self.write("pyproject.toml", project + '"skeleton.lib" = ["../secret.*"]\n')
        self.commit()
        with self.assertRaisesRegex(ValueError, "package-data"):
            build_from_git(self.root, trace=True)
        self.write("pyproject.toml", project + '"skeleton.lib" = ["*.json"]\n')
        self.commit()
        path = "skeleton/lib/symlink.json"
        self.git("update-index", "--add", "--cacheinfo", "120000", self.git(
            "rev-parse", "HEAD:machine/manifest.json"
        ), path)
        self.git("-c", "user.name=Atlas", "-c", "user.email=atlas@example.invalid", "commit", "-qm", "symlink")
        args = ["--root", str(self.root), "--output", str(self.root / "output"), "--require-package-data", path]
        with patch("sys.stderr"):
            self.assertEqual(main(args), 1)
        self.assertFalse((self.root / "output").exists())

    def test_unlisted_routes_and_duplicate_atlas_entries_are_diagnostics(self):
        self.write("frontend/app/drop.tsx", "")
        path = "frontend/src/product/surfaceAtlas.ts"
        self.write(path, self.files[path] + "\nhref: '/forge',\n")
        self.commit()
        result = build_from_git(self.root, trace=True)
        issues = json.loads(result["manifest.json"])["runtime_trace"]["issues"]
        self.assertEqual(issues["unlisted-page"], ["frontend/app/drop.tsx"])
        self.assertEqual(issues["invalid-atlas"], [path])
        with self.assertRaisesRegex(TrackedAtlasError, "incomplete static path"):
            build_from_git(self.root, require_trace=("frontend/src/Panel.tsx",))

    def test_batching_does_not_change_reachability_or_order(self):
        expected = build_from_git(self.root, trace=True)
        with patch("skeleton.repo_machine.runtime_trace._BATCH_FILES", 1):
            self.assertEqual(expected, build_from_git(self.root, trace=True))
        with patch("skeleton.repo_machine.runtime_trace._MAX_LAYERS", 1):
            with self.assertRaisesRegex(ValueError, "depth budget"):
                build_from_git(self.root, trace=True)

    def test_pinned_policy_cannot_be_a_symlink(self):
        self.git("update-index", "--add", "--cacheinfo", "120000", self.git(
            "rev-parse", "HEAD:.machine/repository.toml"
        ), ".machine/repository.toml")
        self.git("-c", "user.name=Atlas", "-c", "user.email=atlas@example.invalid", "commit", "-qm", "symlink")
        with self.assertRaisesRegex(TrackedAtlasError, "regular machine config"):
            build_from_git(self.root, trace=True)

    def test_ignores_uncommitted_policy_and_missing_sources_even_when_checking_a_trace(self):
        before = build_from_git(self.root, trace=True)
        self.write(".machine/repository.toml", "bad config")
        self.write("backend/server.py", "invalid import!")
        shutil.rmtree(self.root / "frontend")
        self.assertEqual(before, build_from_git(self.root, require_trace=("frontend/src/Panel.tsx",)))
        self.assertEqual(json.loads(before["manifest.json"])["source_tree"], self.git("rev-parse", "HEAD^{tree}"))

    def test_block_missing_unconnected_test_only_and_malformed_inputs(self):
        self.write("skeleton/main.py", "import tests.test_unused\nfrom . import broken\n")
        self.write("skeleton/broken.py", "if\n")
        self.write("backend/core/routes_registry.py", "KNOWN_ROUTES = [('routes.missing','router')]\n")
        self.commit()
        bundle = build_from_git(self.root, trace=True)
        issues = json.loads(bundle["manifest.json"])["runtime_trace"]["issues"]
        self.assertEqual(issues["missing-router"], ["backend/routes/missing.py"])
        self.assertEqual(issues["production-to-test"], ["tests/test_unused.py"])
        self.assertEqual(issues["unparsed-input"], ["skeleton/broken.py"])
        for name in ("frontend/src/dead.ts", "bad-path", "core/owner.py", "tests/test_unused.py", "skeleton/broken.py"):
            with self.subTest(name=name), self.assertRaises(TrackedAtlasError):
                build_from_git(self.root, require_trace=(name,))

    def test_fails_if_canonical_manifest_changes_ownership(self):
        self.write("machine/architecture.json", '{"canonical_roots":[]}')
        self.commit()
        with self.assertRaisesRegex(ValueError, "runtime roots"):
            build_from_git(self.root, trace=True)

    def test_cli_checks_trace_and_cannot_reuse_an_older_bundle(self):
        args = ["--root", str(self.root), "--output", str(self.root / "output"), "--require-trace", "skeleton/main.py"]
        with patch("sys.stdout"), patch("sys.stderr"):
            self.assertEqual(main(args), 0)
            self.assertEqual(main([*args, "--check"]), 0)
            self.assertEqual(main([*args, "--check", "--require-trace", "core/owner.py"]), 1)
            self.write("output/files.jsonl", "")
            self.assertEqual(main([*args, "--check"]), 1)


class TracePlacementTests(unittest.TestCase):
    def test_retained_sources_are_never_treated_as_new_provider_owners(self):
        config = load_machine_config(Path(__file__).resolve().parents[1])
        for path, expected in (
            ("skeleton/provider_environment.py", ("simulation-runtime", "canonical")),
            ("skeleton/provider_model_readiness.py", ("integration-runtime", "canonical")),
            ("game-builder/full_game_builder.py", ("repository-control-plane", "transitional")),
            ("artifacts/carrol/b040/arena_lib.mjs", ("quality-plane", "historical")),
            ("data/game_building/manifest.json", ("ai-runtime", "transitional")),
        ):
            with self.subTest(path=path):
                rule = placement_for_path(config, path)
                self.assertEqual((rule.owner, rule.lifecycle), expected)


if __name__ == "__main__":
    unittest.main()
