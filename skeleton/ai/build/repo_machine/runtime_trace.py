"""Trace declared application inputs in pinned Git blobs without loading those modules.

An edge records syntax or a registry declaration. It never asserts that the
target executed, the registry mounted, or a user could perform the operation.
"""
from __future__ import annotations

import ast
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
import json
from pathlib import PurePosixPath
import posixpath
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
_STUDIO_ROUTER = "backend/routes/gameforge_studio.py"
_ROUTE_REGISTRY = "backend/core/routes_registry.py"
_SURFACES = "frontend/src/product/surfaceAtlas.ts"
_WEB_EXTENSIONS = (".ts", ".tsx", ".js", ".jsx")
# Expo 55 getBareExtensions, followed by the CJS and CSS defaults.
_METRO_EXTENSIONS = (".ts", ".tsx", ".mjs", ".js", ".jsx", ".json", ".cjs", ".scss", ".sass", ".css")
_METRO_PLATFORMS = frozenset(("android", "ios", "web"))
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


def _literal(node: ast.AST | None) -> str:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else ""


def _loader_names(module: ast.Module) -> dict[str, str]:
    """Only accept unambiguous bindings to the standard import machinery."""
    names = {"__import__": "builtins.__import__"}
    blocked: set[str] = set()
    for node in ast.walk(module):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                key = alias.asname or alias.name.split(".")[0]
                if isinstance(node, ast.Import):
                    value = alias.name if alias.asname else key
                else:
                    value = "." * node.level + (node.module or "") + "." + alias.name
                if key in names and names[key] != value:
                    blocked.add(key)
                elif value in {
                    "builtins.__import__", "importlib", "importlib.import_module",
                    "importlib.resources", "importlib.resources.files",
                    "sys", "sys.executable", "subprocess", "subprocess.Popen", "subprocess.run",
                }:
                    names[key] = value
                else:
                    blocked.add(key)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            blocked.add(node.name)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            blocked.add(node.id)
        elif isinstance(node, ast.arg):
            blocked.add(node.arg)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            blocked.add(node.name)
    return {key: value for key, value in names.items() if key not in blocked}


def _qualified_name(node: ast.AST, bindings: dict[str, str]) -> str:
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name) or node.id not in bindings:
        return ""
    return ".".join((bindings[node.id], *reversed(parts)))


def _import_call(node: ast.Call, loader: str) -> str | None:
    named = {arg.arg: arg.value for arg in node.keywords}
    if None in named:
        return None
    value = _literal(node.args[0] if node.args else named.get("name"))
    if loader == "builtins.__import__":
        # __import__ has a separate level parameter, not dotted relative syntax.
        if "level" in named or len(node.args) > 4:
            return None
    elif loader == "importlib.import_module":
        if value.startswith("."):
            tail = value.lstrip(".")
            if tail and not _MODULE.fullmatch(tail):
                return None
            package = node.args[1] if len(node.args) > 1 else named.get("package")
            if isinstance(package, ast.Name) and package.id == "__package__":
                return value
            prefix = _literal(package)
            levels = len(value) - len(tail)
            if _MODULE.fullmatch(prefix) and levels <= prefix.count(".") + 1:
                base = prefix.rsplit(".", levels - 1)[0]
                return base + "." + tail if tail else base
            return None
    else:
        return None
    return value if _MODULE.fullmatch(value) else None


def _resource_read(node: ast.Call, bindings: dict[str, str]) -> str | None:
    """Recognize literal, package-relative reads. Never follow file or directory links."""
    if not isinstance(node.func, ast.Attribute) or node.func.attr not in {"read_text", "read_bytes"}:
        return None
    join = node.func.value
    if not isinstance(join, ast.Call) or not isinstance(join.func, ast.Attribute) or join.func.attr != "joinpath":
        return None
    files = join.func.value
    if not isinstance(files, ast.Call) or _qualified_name(files.func, bindings) != "importlib.resources.files":
        return None
    if len(files.args) != 1 or files.keywords or not join.args or join.keywords:
        return None
    package = _literal(files.args[0])
    parts = [_literal(arg) for arg in join.args]
    if not _MODULE.fullmatch(package) or not all(re.fullmatch(r"[A-Za-z0-9_-][\w.-]*", part) for part in parts):
        return None
    return "/".join([package.replace(".", "/"), *parts])


def _python_launches(module: ast.Module, bindings: dict[str, str]) -> Iterator[str]:
    """Recognise literal interpreter argv, including the isolation worker's guarded launch.

    Only consume a local command assignment at the next statement (possibly
    the first statement of a try block). Never infer a command from metadata.
    """
    # A local import in an unrelated function cannot supply either binding.
    imports = {alias.asname or alias.name.split(".")[0] for node in module.body
               if isinstance(node, (ast.Import, ast.ImportFrom)) for alias in node.names}
    bindings = {name: value for name, value in bindings.items() if name in imports}
    for node in ast.walk(module):
        if (isinstance(node, ast.Attribute) and isinstance(node.ctx, (ast.Store, ast.Del))
                and _qualified_name(node, bindings) in {"sys.executable", "subprocess.run", "subprocess.Popen"}):
            return
    for scope in ast.walk(module):
        if not isinstance(scope, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for index, statement in enumerate(scope.body):
            first = statement.body[0] if isinstance(statement, ast.Try) else statement
            if not isinstance(first, (ast.Assign, ast.AnnAssign, ast.Expr, ast.Return)):
                continue
            call = first.value
            if not isinstance(call, ast.Call) or len(call.args) != 1:
                continue
            if _qualified_name(call.func, bindings) not in {"subprocess.Popen", "subprocess.run"}:
                continue
            if any(k.arg in {None, "args", "shell", "executable"} for k in call.keywords):
                continue
            argv = call.args[0]
            if isinstance(argv, ast.Name) and index:
                previous = scope.body[index - 1]
                if (not isinstance(previous, ast.Assign) or len(previous.targets) != 1
                        or not isinstance(previous.targets[0], ast.Name) or previous.targets[0].id != argv.id):
                    continue
                if any(isinstance(n, ast.Name) and n.id == argv.id for k in call.keywords for n in ast.walk(k)):
                    continue
                argv = previous.value
            if not isinstance(argv, (ast.Tuple, ast.List)) or len(argv.elts) < 3:
                continue
            if _qualified_name(argv.elts[0], bindings) != "sys.executable":
                continue
            args = [_literal(n) for n in argv.elts[1:]]
            if args[0] == "-u":
                args = args[1:]
            if len(args) >= 2 and args[0] == "-m" and _MODULE.fullmatch(args[1]) and all(args):
                yield args[1]


def _has_studio_loader(module: ast.Module) -> bool:
    """Verify the Gameforge router's specific optional loader still imports its argument."""
    definitions = [node for node in module.body if isinstance(node, ast.FunctionDef) and node.name == "_try"]
    if len(definitions) != 1:
        return False
    definition = definitions[0]
    if definition.decorator_list or not definition.args.args:
        return False
    argument = definition.args.args[0].arg
    for scope, name in ((module, "_try"), (definition, argument)):
        if any(isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store) and n.id == name for n in ast.walk(scope)):
            return False
    return any(
        isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "__import__"
        and len(n.args) == 1 and isinstance(n.args[0], ast.Name) and n.args[0].id == argument
        for n in ast.walk(definition)
    )


def _python_imports(path: str, content: bytes) -> Iterator[tuple[str, str]]:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        module = ast.parse(content.decode("utf-8-sig"))
    launches = b"subprocess" in content and b"executable" in content and b"-m" in content
    bindings = _loader_names(module) if launches or b"importlib" in content or b"__import__" in content else {}
    if launches:
        for name in _python_launches(module, bindings):
            yield name, "python-module-launch"
    studio = path == _STUDIO_ROUTER and "__import__" in bindings and _has_studio_loader(module)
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
        elif isinstance(node, ast.Call):
            loader = _qualified_name(node.func, bindings)
            if loader and (name := _import_call(node, loader)):
                yield name, "literal-loader"
            elif studio and isinstance(node.func, ast.Name) and node.func.id == "_try" and len(node.args) == 2:
                name = _literal(node.args[0])
                if _MODULE.fullmatch(name) and _literal(node.args[1]).isidentifier():
                    yield name, "studio-optional-loader"
            elif resource := _resource_read(node, bindings):
                yield resource, "package-resource"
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
    """Prefer a package over its same-named module, as Python's FileFinder does."""
    def resolve(module: str) -> str | None:
        target = _internal_target(module, source, paths)
        if target and not target.endswith("/__init__.py"):
            package = target.removesuffix(".py") + "/__init__.py"
            if package in paths:
                return package
        return target

    # Uvicorn starts the application API with backend/ on its module path.
    if source.startswith("backend/") and not name.startswith("."):
        local = resolve("backend." + name)
        if local:
            return local
    return resolve(name)


def _operator_entries(
    manifest: dict, app: dict, paths: set[str], contracts: dict[str, bytes], project_config: dict | None,
) -> Iterator[tuple[str, str]]:
    """Recognise installed CLI and local entrypoints declared by the application."""
    def require_module(name: str) -> str:
        if not _MODULE.fullmatch(name):
            raise ValueError("invalid entrypoint module")
        path = _python_target(name, "__main__.py", paths)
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
    if project_config is not None:
        project = project_config["project"]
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


def _declared_data(config: dict, paths: set[str]) -> tuple[dict[str, list[str]], Counter[str]]:
    """Match the project's explicit setuptools package-data subset against pinned regular blobs.

    This records distribution intent independently of source reachability. Never
    rely on the working tree, follow symlinks or expand a shell expression.
    """
    data = config.get("tool", {}).get("setuptools", {}).get("package-data", {})
    if not isinstance(data, dict):
        raise ValueError("invalid setuptools package-data declarations")
    patterns: dict[str, list[tuple[str, list[str]]]] = defaultdict(list)
    counts: Counter[str] = Counter()
    for package, globs in data.items():
        if not _MODULE.fullmatch(package) or not isinstance(globs, list):
            raise ValueError("unsupported package-data owner")
        directory = package.replace(".", "/")
        for pattern in globs:
            if not isinstance(pattern, str) or len(pattern) > 512 or "**" in pattern:
                raise ValueError("unsupported package-data pattern")
            parts = pattern.split("/")
            if any(part in (".", "..") or not re.fullmatch(r"[\w.*?-]+", part) for part in parts):
                raise ValueError("unsafe or unsupported package-data path")
            spec = directory + "/" + pattern
            if spec not in counts:
                counts[spec] = 0
                patterns[directory].append((spec, parts))
            if len(counts) > 256:
                raise ValueError("package-data pattern budget exceeded")
    matches: dict[str, list[str]] = {}
    if patterns:
        depths = sorted({name.count("/") + 1 for name in patterns})
        prefixes = tuple(directory + "/" for directory in patterns)
        for path in paths:
            if not path.startswith(prefixes):
                continue
            components = path.split("/")
            for i in depths:
                if i >= len(components):
                    break
                directory = "/".join(components[:i])
                for spec, globs in patterns.get(directory, ()):
                    if len(globs) == len(components) - i and all(
                        (not name.startswith(".") or glob.startswith(".")) and fnmatchcase(name, glob)
                        for name, glob in zip(components[i:], globs)
                    ):
                        counts[spec] += 1
                        matches.setdefault(path, []).append(spec)
    return matches, counts


def _metro_target(name: str, source: str, paths: set[str], platform: str) -> str | None:
    """Resolve one local Expo import. Metro tries suffixes inside each extension."""
    if not name.startswith(("./", "../")):
        return None
    base = posixpath.normpath(posixpath.join(posixpath.dirname(source), name))
    if base in {".", ".."} or base.startswith("../"):
        return None
    if base in paths:
        return base
    if base.endswith(_METRO_EXTENSIONS):
        return None
    suffixes = (".web", "") if platform == "web" else ("." + platform, ".native", "")
    for prefix in (base, base + "/index"):
        if prefix != base and base + "/package.json" in paths:
            return None  # Package entrypoints need their own manifest resolution.
        for extension in _METRO_EXTENSIONS:
            for suffix in suffixes:
                candidate = prefix + suffix + extension
                if candidate in paths:
                    return candidate
    return None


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


def _imports_owner(data: bytes, required: str, owner: str, path: str, paths: set[str]) -> bool:
    """Match a declared absolute import in a module body, never text in a comment or branch."""
    if not required or not owner.endswith(".py") or not path.endswith(".py"):
        return False
    try:
        text = data.decode("utf-8-sig")
        tree = ast.parse(text)
    except (SyntaxError, UnicodeError, ValueError, RecursionError):
        return False
    for node in tree.body:
        if not isinstance(node, ast.ImportFrom) or node.level or not node.module:
            continue
        prefix = f"from {node.module} import"
        if required == prefix or required == prefix + " (":
            if _python_target(node.module, path, paths) != owner:
                continue
            if required == prefix or (ast.get_source_segment(text, node) or "").startswith(required):
                return True
        elif required == ast.unparse(node) and len(node.names) == 1:
            member = node.names[0].name
            if _python_target(node.module, path, paths) == owner:
                return True
            if member != "*" and _python_target(f"{node.module}.{member}", path, paths) == owner:
                return True
    return False


def _main_guard(tree: ast.Module) -> bool:
    for node in tree.body:
        if isinstance(node, ast.If) and isinstance(node.test, ast.Compare):
            test = node.test
            if len(test.ops) == 1 and isinstance(test.ops[0], ast.Eq):
                left, right = test.left, test.comparators[0]
                if isinstance(right, ast.Name):
                    left, right = right, left
                if isinstance(left, ast.Name) and left.id == "__name__" and _literal(right) == "__main__":
                    return True
    return False


@dataclass
class RuntimeTrace:
    """Retain one deterministic shortest path from an entry point to each file."""

    parents: dict[str, tuple[str, str]] = field(default_factory=dict)
    issues: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    mirrors: dict[str, str] = field(default_factory=dict)
    mirror_ids: dict[str, str] = field(default_factory=dict)
    mirror_status: dict[str, str] = field(default_factory=dict)
    facades: dict[str, dict[str, str]] = field(default_factory=dict)
    compatibility_paths: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))
    review: dict[str, dict[str, object]] | None = None
    mirror_counts: Counter[str] = field(default_factory=Counter)
    # Reverse links are derived only from exact, current file or tree pins.
    verified_copies: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))
    source_pins: dict[str, dict[str, str | None]] = field(default_factory=dict)
    roles: Counter[str] = field(default_factory=Counter)
    states: Counter[str] = field(default_factory=Counter)
    gaps: Counter[str] = field(default_factory=Counter)
    edge_counts: Counter[str] = field(default_factory=Counter)
    source_examples: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))
    entries: dict[str, str] = field(default_factory=dict)
    package_data: dict[str, list[str]] = field(default_factory=dict)
    package_patterns: Counter[str] = field(default_factory=Counter)
    parsed: int = 0

    def duplicate_evidence(self, paths: list[str], modes: list[str]) -> dict[str, str]:
        """Only one regular source and its declared peer may form a pinned pair."""
        if len(paths) != 2:
            return {"classification": "multiple-copies"}
        if len(modes) != 1 or modes[0] not in ("100644", "100755"):
            return {"classification": "mode-or-type-mismatch"}
        for destination, source in (paths, reversed(paths)):
            mapping_id = self.mirror_ids.get(destination)
            if mapping_id and self.mirrors[destination] == source:
                pin = self.source_pins[mapping_id]
                kind = ("missing-source-pin" if not pin["declared"] or not pin["observed"]
                        else "stale-source-pin" if pin["declared"] != pin["observed"]
                        else "pinned-mirror-pair")
                return {"classification": kind, "mapping_id": mapping_id, "source": source}
        return {"classification": "outside-byte-mapping"}

    def complete_path(self, path: str) -> bool:
        """A direct application path without broken or test-only ancestors."""
        if not path:
            return False
        invalid = self.issues.values()
        while path:
            if path not in self.parents or any(path in issue for issue in invalid):
                return False
            path = self.parents[path][0]
        return True

    def implementation(self, path: str) -> str | None:
        """Resolve only a direct path or a verified copy of a traced source.

        A reachable copy never gives the original a caller. Reversing this
        direction would hide production imports that bypass the canonical owner.
        """
        if self.complete_path(path):
            return path
        if self.mirror_status.get(path) == "pinned-source-linked":
            return self.mirrors[path]
        return None

    def explain(self, path: str) -> dict[str, object]:
        """Return direct evidence and source evidence separately, including failed edges."""
        def chain(name: str) -> list[dict[str, object]]:
            steps = []
            while name in self.parents:
                parent, edge = self.parents[name]
                steps.append({"path": name, "edge": edge, "issues": sorted(
                    issue for issue, affected in self.issues.items() if name in affected
                )})
                name = parent
            return steps[::-1]

        result = {
            "path": path, "direct_route": chain(path), "implementation": self.implementation(path),
            "pinned_copies": self.verified_copies.get(path, []),
        }
        if self.review and path in self.review:
            result["review"] = self.review[path]
        if path in self.facades:
            result["facade"] = self.facades[path]
        if path in self.compatibility_paths:
            result["compatibility_paths"] = self.compatibility_paths[path]
        if path in self.mirrors:
            key = self.mirror_ids.get(path)
            if path in self.facades:
                key = self.facades[path]["mapping_id"]
            source = self.mirrors[path]
            result["mirror"] = {
                "source": source, "status": self.mirror_status[path], "mapping_id": key,
                "source_pin": self.source_pins.get(key) if key else None, "source_route": chain(source),
            }
        return result

    def bind_mirrors(self, blobs: dict[str, str], modes: dict[str, str]) -> None:
        """Bind each declared copy to its original independently of other duplicates."""
        for path, source in sorted(self.mirrors.items()):
            key = self.mirror_ids.get(path)
            pin = self.source_pins.get(key) if key else None
            if source not in blobs:
                status = "missing-regular-source"
            elif not pin:
                status = "separate-review"
            elif not pin["observed"] or not pin["declared"]:
                status = "missing-source-pin"
            elif pin["declared"] != pin["observed"]:
                status = "stale-source-pin"
            elif modes[path] != modes[source]:
                status = "mode-mismatch"
            elif blobs[path] != blobs[source]:
                status = "content-mismatch"
            else:
                self.verified_copies[source].append(path)
                if source not in self.parents:
                    status = "pinned-source-untraced"
                elif not self.complete_path(source):
                    status = "pinned-source-incomplete"
                else:
                    status = "pinned-source-linked"
            self.mirror_status[path] = status

    def describe(self, path: str, mode: str, zone: str) -> dict[str, object]:
        role = _roles(path, mode)
        self.roles[role] += 1
        detail: dict[str, object] = {"role": role}
        if path in self.package_data:
            detail["package_data"] = self.package_data[path]
        if path in self.mirrors:
            detail["mapped_source"] = self.mirrors[path]
            detail["mirror_status"] = self.mirror_status[path]
            if path in self.mirror_ids:
                detail["mapping_id"] = self.mirror_ids[path]
        if path in self.facades:
            detail["facade"] = self.facades[path]
        if path in self.compatibility_paths:
            detail["compatibility_paths"] = self.compatibility_paths[path]
        if path in self.verified_copies:
            detail["pinned_copies"] = self.verified_copies[path]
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
            self.mirror_counts[self.mirror_status[path]] += 1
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
                "Local Expo imports use web, Android and iOS defaults along the retained shortest route only.",
                "Python module launches require literal sys.executable argv with a recognised subprocess call.",
                "A trace does not prove execution or admission. Absence of a trace does not prove dead code.",
                "Only pinned-source-linked confirms matching Git bytes and mode plus a clean path to the source.",
                "Facade evidence checks a top-level owner import and current pin only. It gives no byte, caller or behavior equivalence.",
                "A pinned copy has no implied execution, independent caller or cutover approval.",
                "Python and JavaScript/TypeScript sources are traversed. Other languages, seed data and assets need separate verification.",
                "Package data declarations describe regular tracked files matching pyproject.toml. They do not prove wheel contents, installation or execution.",
            ],
            "facade_imports": dict(Counter(item["status"] for item in self.facades.values())),
            "mirror_source_pins": self.source_pins,
            "all_mapped_paths": dict(Counter(self.mirror_status.values())),
            "untraced_mirror_resolution": dict(self.mirror_counts),
            "package_data": {
                "files": len(self.package_data),
                "patterns": dict(self.package_patterns),
                "unmatched": sorted(spec for spec, count in self.package_patterns.items() if not count),
            },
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
    *, trees: dict[str, str], review_gaps: bool = False,
) -> RuntimeTrace:
    """Traverse app dependencies, then optionally inspect unresolved sources. No tracked file is opened by path."""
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
    blobs = {str(row["path"]): str(row["oid"]) for row in records if row["path"] in paths}
    for entry in mappings.values():
        mapping_id = entry.get("id")
        if not mapping_id:
            continue  # An older declaration can record a counterpart without proving its pin.
        if mapping_id in trace.source_pins:
            raise ValueError("duplicate migration mapping ID")
        source = entry["source"]
        objects = {"tree": trees, "file": blobs}.get(entry.get("kind"), {})
        trace.source_pins[mapping_id] = {
            "source": source, "declared": entry.get("source_git_object_sha"), "observed": objects.get(source),
        }
    for path in paths:
        if not path.startswith("skeleton/ai/"):
            continue
        for prefix in (path, *(str(p) for p in PurePosixPath(path).parents)):
            if prefix in mappings:
                entry = mappings[prefix]
                suffix = path[len(prefix):]
                original = entry["source"] + suffix
                if not any(
                    suffix == "/" + part or suffix.startswith("/" + part + "/")
                    for part in (*entry.get("source_exclusions", ()), *entry.get("overlay_children", ()))
                ):
                    trace.mirrors[path] = original
                    # Facades and historical overlays are declarations of ownership,
                    # never a requirement to copy a module byte for byte.
                    exceptions = [exc for exc in entry.get("parity_exceptions", ()) if exc["path"] == suffix[1:]]
                    if len(exceptions) > 1:
                        raise ValueError("ambiguous parity exception")
                    declaration = exceptions[0] if exceptions else entry
                    if (entry.get("id") and entry.get("kind") == ("tree" if suffix else "file")
                            and not original.startswith("skeleton/ai/")):
                        if not entry.get("parity_mode") and not exceptions:
                            trace.mirror_ids[path] = entry["id"]
                        elif declaration.get("mode" if exceptions else "parity_mode") == "compatibility_facade":
                            trace.facades[path] = {
                                "mapping_id": entry["id"], "required_import": declaration.get("facade_required_import", ""),
                            }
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
    operator_contracts = read(additional)
    project_config = None
    if "pyproject.toml" in operator_contracts:
        project_config = tomllib.loads(operator_contracts["pyproject.toml"].decode("utf-8"))
        trace.package_data, trace.package_patterns = _declared_data(project_config, paths)
    for owner, label in _operator_entries(manifest, app, paths, operator_contracts, project_config):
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
    # A web-specific import cannot reach a native variant through a shared
    # intermediate. Keep platforms valid for the same shortest path we report.
    route_platforms: dict[str, set[str]] = defaultdict(set)

    def edges(path: str, data: bytes, issues: dict[str, set[str]]) -> Iterator[tuple[str, str]]:
        if path.endswith(".py"):
            for name, kind in _python_imports(path, data):
                if kind == "package-resource":
                    # A literal read of packaged browser code is a resource dependency.
                    # Reading arbitrary source text does not establish an import.
                    bundled_js = name.endswith(".js") and name in trace.package_data
                    if name in paths and (not name.endswith(_SOURCE) or bundled_js):
                        yield name, kind
                    elif name not in paths and name.startswith("skeleton/"):
                        issues["missing-resource"].add(name)
                    continue
                target = _python_target(name, path, paths)
                if kind == "python-module-launch" and target and target.endswith("/__init__.py"):
                    # python -m package executes package.__main__, unlike importing the package.
                    main = target.removesuffix("__init__.py") + "__main__.py"
                    target = main if main in paths else None
                if target:
                    yield target, kind
                elif kind in ("backend-registry", "studio-optional-loader"):
                    problem = "missing-router" if kind == "backend-registry" else "missing-optional-loader"
                    issues[problem].add("backend/" + name.replace(".", "/") + ".py")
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
                issues["invalid-atlas"].add(path)
            for href in declared:
                if href in routes:
                    yield routes[href], "surface-atlas"
                else:
                    issues["unknown-surface"].add(path)
            for url in routes.keys() - declared:
                issues["unlisted-page"].add(routes[url])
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
            if path.startswith("frontend/"):
                for platform in route_platforms.get(path, _METRO_PLATFORMS):
                    target = _metro_target(name, source, paths, platform)
                    if target:
                        if issues is trace.issues and target not in trace.parents:
                            route_platforms[target].add(platform)
                        yield target, "web-import"
            else:
                target = _internal_target(name, source, paths)
                if target:
                    yield target, "web-import"

    def batches(frontier: list[str], issues: dict[str, set[str]]) -> Iterator[list[str]]:
        batch: list[str] = []
        size = 0
        for path in frontier:
            if not path.endswith(_SOURCE):
                continue
            if sizes[path] > max_bytes:
                issues["oversized-input"].add(path)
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
        for path, blob in (item for batch in batches(current, trace.issues) for item in read(batch).items()):
            try:
                deps = sorted(set(edges(path, blob, trace.issues)))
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
    modes = {str(r["path"]): str(r["mode"]) for r in records}
    trace.bind_mirrors(blobs, modes)
    for path in sorted(trace.facades):
        facade = trace.facades[path]
        source = trace.mirrors[path]
        pin = trace.source_pins[facade["mapping_id"]]
        if source not in paths or not pin["observed"] or not pin["declared"]:
            status = "missing-source-or-pin"
        elif pin["declared"] != pin["observed"]:
            status = "stale-source-pin"
        elif modes[path] != modes[source]:
            status = "mode-mismatch"
        elif sizes[path] > max_bytes:
            status = "oversized-input"
        elif not _imports_owner(read([path])[path], facade["required_import"], source, path, paths):
            status = "missing-owner-import"
        else:
            trace.compatibility_paths[source].append(path)
            status = "owner-linked" if trace.complete_path(source) else "owner-unresolved"
        facade["status"] = status
    if review_gaps:
        # The review graph must never add an app edge or change a strict gate.
        separate: dict[str, set[str]] = defaultdict(set)
        unresolved = sorted(path for path in paths if (
            (path in trace.parents and not trace.complete_path(path)) or
            (path not in trace.parents and _roles(path, modes[path]) == "source"
             and trace.implementation(path) is None)
        ))
        review: dict[str, dict[str, object]] = {}
        sources = []
        for path in unresolved:
            row: dict[str, object] = {"oid": blobs[path]}
            review[path] = row
            if path in trace.parents:
                row.update(kind="incomplete", issues=sorted(k for k, v in trace.issues.items() if path in v))
            elif path in trace.mirrors:
                row.update(kind="facade" if path in trace.facades else "mirror",
                           source=trace.mirrors[path], status=trace.mirror_status[path])
                if path in trace.facades:
                    row["facade"] = trace.facades[path]
            elif not path.endswith(_SOURCE):
                row["kind"] = "unsupported-source"
            elif sizes[path] > max_bytes:
                row["kind"] = "oversized-input"
            else:
                sources.append(path)
        graph = {path: set() for path in sources}
        incoming: dict[str, set[str]] = defaultdict(set)
        for batch in batches(sources, separate):
            for path, data in read(batch).items():
                row = review[path]
                try:
                    targets = {p for p, kind in edges(path, data, separate) if p != path and kind != "python-package"}
                    if path.endswith(".py") and (path.endswith("/__main__.py") or
                            (b"__main__" in data and _main_guard(ast.parse(data.decode("utf-8-sig"))))):
                        row["main_candidate"] = True
                except (SyntaxError, UnicodeError, ValueError, RecursionError):
                    row["kind"] = "unparsed-input"
                    continue
                graph[path] = targets.intersection(graph)
                row["linked_dependencies"] = sorted(p for p in targets if trace.complete_path(p))
                row["other_dependencies"] = sorted(targets.difference(graph[path], row["linked_dependencies"]))
                for target in graph[path]:
                    incoming[target].add(path)

        # Weak components are a work queue, not additional entrypoints.
        seen: set[str] = set()
        for root in sources:
            if root in seen:
                continue
            component = set()
            pending = [root]
            while pending:
                node = pending.pop()
                if node in component:
                    continue
                component.add(node)
                pending.extend((graph[node] | incoming[node]) - component)
            seen.update(component)
            for node in component:
                row = review[node]
                row.update(component=root, component_size=len(component), callers=sorted(incoming[node]),
                           dependencies=sorted(graph[node]), pinned_copies=trace.verified_copies.get(node, []))
                row.setdefault("kind", "isolated" if len(component) == 1 else
                               "dependency" if incoming[node] else "root")
        trace.review = review
    return trace
