"""Trace declared application inputs in pinned Git blobs without loading those modules.

An edge records syntax or a registry declaration. It never asserts that the
target executed, the registry mounted, or a user could perform the operation.
"""
from __future__ import annotations

import ast
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
import json
from pathlib import PurePosixPath
import re
import warnings

try:
    import tomllib
except ImportError:
    import tomli as tomllib

from .builder import _internal_target, _kind


ROOT_CONTRACTS = (
    "machine/architecture.json", "machine/manifest.json", "machine/ai_file_tree.json",
    "skeleton/app/manifest.json", "frontend/tsconfig.json",
)
_ROUTE_REGISTRY = "backend/core/routes_registry.py"
_SURFACES = "frontend/src/product/surfaceAtlas.ts"
_WEB_EXTENSIONS = (".ts", ".tsx", ".js", ".jsx")
_SOURCE = (".py", *_WEB_EXTENSIONS)
_BATCH_BYTES = 16 * 1024 * 1024
_BATCH_FILES = 1024
_MAX_LAYERS = 512
_WINDOWS_BUILD = "scripts/windows/build_installer.ps1"
_INSTALL_ENTRY = re.compile(
    r'^\$(?:Console)?EntryPoint\s*=\s*Join-Path\s+\$PayloadDir\s+"(packaging\\windows\\\w+\.py)"\s*$',
    re.MULTILINE,
)
_MODULE = re.compile(r"[a-zA-Z_]\w*(?:\.[a-zA-Z_]\w*)*")
# Skip comments and literals before matching the next import or export.
# Only string-literal module specifiers can form edges. This is a lexical
# approximation, not a bundler or a substitute for TypeScript validation.
_WEB_IMPORT = re.compile(
    r"""//[^\n]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`"""
    r"""|\b(?:(?:import|require)\s*\(\s*|import\s*|(?:import|export)\s+(?!type\b)[\w$*,\s{}]+?\bfrom\s*)"""
    r"""['"](?P<dependency>[^'"\s]+)['"]"""
)
_HREF = re.compile(r"""^\s*href:\s*['"](/[^'"\s]*)['"]""", re.MULTILINE)


def _python_imports(path: str, content: bytes) -> Iterator[tuple[str, str]]:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        module = ast.parse(content.decode("utf-8-sig"))
    for node in ast.walk(module):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name, "python-import"
        elif isinstance(node, ast.ImportFrom):
            base = "." * node.level + (node.module or "")
            yield base, "python-from"
            for alias in node.names:
                if alias.name != "*":
                    yield base + ("." if node.module else "") + alias.name, "python-from-member"
        elif isinstance(node, ast.Call) and node.args:
            func = node.func
            if (isinstance(func, ast.Name) and func.id in ("__import__", "import_module")) or (
                isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name)
                and func.value.id == "importlib" and func.attr == "import_module"
            ):
                arg = node.args[0]
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and _MODULE.fullmatch(arg.value):
                    yield arg.value, "literal-loader"
    if path == _ROUTE_REGISTRY:
        names = set()
        for node in module.body:
            if isinstance(node, ast.AnnAssign):
                target = node.target
            elif isinstance(node, ast.Assign) and len(node.targets) == 1:
                target = node.targets[0]
            else:
                continue
            if isinstance(target, ast.Name) and target.id in {"KNOWN_ROUTES", "KNOWN_ROUTES_WITH_PREFIX"}:
                if target.id in names:
                    raise ValueError("redefined route registry")
                names.add(target.id)
                if not isinstance(node.value, (ast.Tuple, ast.List)):
                    raise ValueError("unsupported registry")
                for row in node.value.elts:
                    if not isinstance(row, (ast.Tuple, ast.List)) or len(row.elts) not in (2, 3):
                        raise ValueError("unsupported route entry")
                    key = row.elts[0]
                    if not isinstance(key, ast.Constant) or not isinstance(key.value, str) or not _MODULE.fullmatch(key.value):
                        raise ValueError("expected a literal module path")
                    yield key.value, "backend-registry"
        if not names:
            raise ValueError("missing route declarations")


def _python_target(name: str, source: str, paths: set[str]) -> str | None:
    # Uvicorn starts the application API with backend/ on its module path.
    if source.startswith("backend/") and not name.startswith("."):
        local = _internal_target("backend." + name, source, paths)
        if local:
            return local
    return _internal_target(name, source, paths)


def _operator_entries(
    manifest: dict, app: dict, paths: set[str], contracts: dict[str, bytes]
) -> Iterator[tuple[str, str]]:
    """Recognise installed CLI and local entrypoints declared by the application."""
    def require_module(name: str) -> str:
        if not _MODULE.fullmatch(name):
            raise ValueError("invalid entrypoint module")
        path = _internal_target(name, "__main__.py", paths)
        if not path:
            raise ValueError(f"missing declared application module {name}")
        return path

    if "offline_application" in manifest:
        offline = manifest["offline_application"]
        launch = offline["entrypoint"]
        if not launch.startswith("python -m "):
            raise ValueError("unsupported offline entrypoint")
        path = require_module(launch.removeprefix("python -m "))
        if path != offline["http_owner"]:
            raise ValueError("offline application entrypoint disagrees with its owner")
        yield path, "offline-http"
    for key, profile in app.items():
        if key.startswith("guarded_local_stack_"):
            yield require_module(profile["trusted_entrypoint"]), "guarded-stack"
    if "pyproject.toml" in contracts:
        project = tomllib.loads(contracts["pyproject.toml"].decode("utf-8"))["project"]
        for command, spec in sorted(project["scripts"].items()):
            module, colon, entry = spec.partition(":")
            if not colon or not _MODULE.fullmatch(entry):
                raise ValueError("unsupported project script")
            yield require_module(module), "project-script:" + command
    if _WINDOWS_BUILD in contracts:
        script = contracts[_WINDOWS_BUILD].decode("utf-8-sig")
        launchers = set(_INSTALL_ENTRY.findall(script))
        if len(launchers) != 2:
            raise ValueError("unrecognised Windows installer entrypoints")
        for name in sorted(launchers):
            yield name.replace("\\", "/"), "windows-installer"


def _href(path: str) -> str:
    parts = [p for p in PurePosixPath(path).with_suffix("").parts[2:] if not p.startswith("(")]
    if parts and parts[-1] == "index":
        parts.pop()
    return "/" + "/".join(parts)


def _roles(path: str, mode: str) -> str:
    if mode in {"160000", "120000"}:
        return {"160000": "gitlink", "120000": "symlink"}[mode]
    if path.startswith("satellites/branch-snapshots/"):
        return "branch-snapshot"
    if path.startswith(("artifacts/", "reports/")):
        return "historical-evidence"
    kind = _kind(path)
    if kind == "test" or set(path.split("/")) & {"tests", "testing", "__tests__", "e2e"}:
        return "test"
    if path.startswith((".github/", ".machine/", "machine/")):
        return "control"
    if path.startswith(("scripts/", "backend/scripts/", "frontend/scripts/", "volume_forge/")):
        return "tooling"
    if path.startswith("frontend/") and path.endswith((".config.js", ".config.ts")):
        return "config"
    if path.endswith(".d.ts"):
        return "type-declaration"
    if kind == "source" or path.endswith((".gd", ".cjs", ".mjs")):
        return "source"
    return kind


@dataclass
class RuntimeTrace:
    """Retain one deterministic shortest path from an entry point to each file."""

    parents: dict[str, tuple[str, str]] = field(default_factory=dict)
    issues: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    mirrors: dict[str, str] = field(default_factory=dict)
    roles: Counter[str] = field(default_factory=Counter)
    states: Counter[str] = field(default_factory=Counter)
    gaps: Counter[str] = field(default_factory=Counter)
    edge_counts: Counter[str] = field(default_factory=Counter)
    source_examples: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))
    entries: dict[str, str] = field(default_factory=dict)
    parsed: int = 0

    def describe(self, path: str, mode: str, zone: str) -> dict[str, str]:
        role = _roles(path, mode)
        self.roles[role] += 1
        detail = {"role": role}
        if path in self.mirrors:
            detail["mapped_source"] = self.mirrors[path]
        if path in self.parents:
            parent, edge = self.parents[path]
            state = "linked" if parent else "entry"
            detail["edge"] = edge
            self.edge_counts[edge] += 1
            if parent:
                detail["from"] = parent
        elif role != "source":
            state = "outside-source-trace"
        elif path in self.mirrors:
            state = "untraced-mirror"
        else:
            state = "untraced-source"
            self.gaps[zone] += 1
            if len(self.source_examples[zone]) < 3:
                self.source_examples[zone].append(path)
        self.states[state] += 1
        detail["state"] = state
        return detail

    def report(self) -> dict[str, object]:
        return {
            "scope": "Static paths from the declared app shell, Expo pages, CLIs, local installer and service entrypoints.",
            "limits": [
                "Imports include conditional and function-local statements, and may include type references.",
                "Web imports use literal lexical matching. Computed targets and external packages are unresolved.",
                "A trace does not prove execution or admission. Absence of a trace does not prove dead code.",
                "Mapped source means an existing declared counterpart. It grants no parity or cutover approval.",
                "Python and JavaScript/TypeScript sources are traversed. Other languages, seed data and assets need separate verification.",
            ],
            "entries": self.entries,
            "parsed_sources": self.parsed,
            "roles": dict(self.roles),
            "states": dict(self.states),
            "first_edge_counts": dict(self.edge_counts),
            "untraced_source_by_zone": dict(self.gaps),
            "untraced_source_examples": dict(self.source_examples),
            "issues": {key: sorted(paths) for key, paths in self.issues.items()},
        }


def trace_runtime(
    records: list[dict[str, object]],
    read: Callable[[Iterable[str]], dict[str, bytes]],
    max_bytes: int,
) -> RuntimeTrace:
    """Traverse only reachable source blobs. No tracked file is opened by path."""
    trace = RuntimeTrace()
    sizes = {str(r["path"]): int(r["size"]) for r in records if r["mode"] in ("100644", "100755")}
    paths = set(sizes)
    if not set(ROOT_CONTRACTS) <= paths or any(sizes[p] > max_bytes for p in ROOT_CONTRACTS):
        raise ValueError("runtime trace requires bounded regular application contracts")
    contracts = read(ROOT_CONTRACTS)
    architecture, manifest, migration, app, ts = (json.loads(contracts[p]) for p in ROOT_CONTRACTS)
    owners = {r["path"] for r in architecture["canonical_roots"] if r["class"] == "runtime"}
    services = {s["path"]: s for s in app["services"] if s["canonical"] and s["kind"] != "database"}
    if not owners or owners != set(services) or owners != {"frontend", "backend", "skeleton"}:
        raise ValueError("runtime roots disagree with the application service manifest")
    if manifest["application_assembly"]["contract"] != "skeleton/app/manifest.json":
        raise ValueError("unexpected assembly contract")
    mappings = {m["destination"]: m for m in migration["mappings"]}
    if len(mappings) != len(migration["mappings"]):
        raise ValueError("duplicate migration destinations")
    for path in paths:
        if not path.startswith("skeleton/ai/"):
            continue
        for prefix in (path, *(str(p) for p in PurePosixPath(path).parents)):
            if prefix in mappings:
                entry = mappings[prefix]
                suffix = path[len(prefix):]
                original = entry["source"] + suffix
                if original in paths and not any(
                    suffix == "/" + part or suffix.startswith("/" + part + "/")
                    for part in entry.get("source_exclusions", ())
                ):
                    trace.mirrors[path] = original
                break

    routes: dict[str, str] = {}
    for path in sorted(paths):
        if path.startswith("frontend/app/") and path.endswith(_WEB_EXTENSIONS):
            if path.endswith(("/_layout.tsx", "/+html.tsx")):
                trace.entries[path] = "expo-layout"
            elif "[" in path:
                trace.entries[path] = "expo-parameterised"
            else:
                url = _href(path)
                if url in routes:
                    raise ValueError("ambiguous Expo route")
                routes[url] = path
    trace.entries[routes["/"]] = "expo-index"
    trace.entries[routes[manifest["application_assembly"]["canonical_shell"]]] = "product-shell"
    if "python -m skeleton app status" != manifest["entrypoints"]["app_status"]:
        raise ValueError("unexpected application CLI entrypoint")
    trace.entries["skeleton/__main__.py"] = "application-cli"
    additional = [p for p in ("pyproject.toml", _WINDOWS_BUILD) if p in sizes]
    if any(sizes[p] > max_bytes for p in additional):
        raise ValueError("oversized installer contract")
    for owner, label in _operator_entries(manifest, app, paths, read(additional)):
        trace.entries.setdefault(owner, label)
    if any(services[root]["kind"] != "fastapi" for root in ("skeleton", "backend")) or services["frontend"]["kind"] != "expo":
        raise ValueError("unexpected application service type")
    for service in services.values():
        if service["kind"] == "fastapi":
            module = service["entrypoint"].split(":")[0]
            target = _python_target(module, service["path"] + "/__main__.py", paths)
            if not target:
                raise ValueError("missing FastAPI entrypoint")
            trace.entries[target] = service["role"]
    if not trace.entries.keys() <= paths:
        raise ValueError("missing application entrypoint")
    trace.parents = {path: ("", role) for path, role in trace.entries.items()}
    aliases = ts["compilerOptions"]["paths"]

    def edges(path: str, data: bytes) -> Iterator[tuple[str, str]]:
        if path.endswith(".py"):
            for name, kind in _python_imports(path, data):
                target = _python_target(name, path, paths)
                if target:
                    yield target, kind
                elif kind == "backend-registry":
                    trace.issues["missing-router"].add("backend/" + name.replace(".", "/") + ".py")
            for parent in PurePosixPath(path).parents:
                init = str(parent / "__init__.py")
                if init in paths and init != path:
                    yield init, "python-package"
            return
        text = data.decode("utf-8")
        if path == _SURFACES:
            hrefs = _HREF.findall(text)
            declared = set(hrefs)
            if not declared or len(hrefs) != len(declared):
                trace.issues["invalid-atlas"].add(path)
            for href in declared:
                if href in routes:
                    yield routes[href], "surface-atlas"
                else:
                    trace.issues["unknown-surface"].add(path)
            for url in routes.keys() - declared:
                trace.issues["unlisted-page"].add(routes[url])
        for match in _WEB_IMPORT.finditer(text):
            name = match["dependency"]
            if not name:
                continue
            source = path
            for prefix, values in aliases.items():
                if prefix.endswith("/*") and name.startswith(prefix[:-1]) and len(values) == 1:
                    source = "frontend/tsconfig.ts"
                    name = values[0].replace("*", name[len(prefix)-1:])
                    break
            target = _internal_target(name, source, paths)
            if target:
                yield target, "web-import"

    def batches(frontier: list[str]) -> Iterator[list[str]]:
        batch: list[str] = []
        size = 0
        for path in frontier:
            if not path.endswith(_SOURCE):
                continue
            if sizes[path] > max_bytes:
                trace.issues["oversized-input"].add(path)
            else:
                if batch and (len(batch) >= _BATCH_FILES or size + sizes[path] > _BATCH_BYTES):
                    yield batch
                    batch = []
                    size = 0
                batch.append(path)
                size += sizes[path]
        if batch:
            yield batch

    frontier = sorted(trace.entries)
    depth = 0
    while frontier:
        depth += 1
        if depth > _MAX_LAYERS:
            raise ValueError("static trace exceeds the dependency depth budget")
        current, frontier = frontier, []
        for path, blob in (item for batch in batches(current) for item in read(batch).items()):
            try:
                deps = sorted(set(edges(path, blob)))
            except (SyntaxError, UnicodeError, ValueError, RecursionError):
                trace.issues["unparsed-input"].add(path)
                continue
            trace.parsed += 1
            for target, kind in deps:
                if target in trace.parents:
                    continue
                trace.parents[target] = (path, kind)
                if _roles(target, "100644") == "test":
                    trace.issues["production-to-test"].add(target)
                else:
                    frontier.append(target)
    for marker in (_SURFACES, _ROUTE_REGISTRY):
        if marker not in trace.parents:
            trace.issues["disconnected-registry"].add(marker)
    return trace
