"""Deterministic editable Game Room bundles. No archive code is loaded or executed."""
from __future__ import annotations

from hashlib import sha256
from io import BytesIO
import json
from zipfile import BadZipFile, ZIP_STORED, ZipFile, ZipInfo

from skeleton.game.build.content_addressing import ContentAddress
from skeleton.game.build.dependency_graph import BuildNode, DependencyGraph
from skeleton.game.build.memory_budget import MemoryBudget
from skeleton.game.build.package_build import PackageManifest

MAX_PROJECTS = 32
MAX_LIST = 1024 * 1024
MAX_PAGE = 32 * 1024 * 1024
MAX_BUNDLE = 52 * 1024 * 1024
_HEADER_ALLOWANCE = 128 * 1024
_BUDGET = MemoryBudget("game-room", MAX_BUNDLE, _HEADER_ALLOWANCE)
_LIST = "collection.json"
_INDEX = "index.html"
_SCHEMA = "skeleton.creator.bundle.v1"


def _canonical(record):
    return json.dumps(record, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _names(count):
    for i in range(1, count + 1):
        yield f"inputs/{i:02}.json", f"projects/{i:02}.zip"


def _manifest(entries, count):
    nodes = []
    records = []
    inputs, archives = zip(*_names(count))
    for path, data in entries.items():
        digest = sha256(data).hexdigest()
        if path == _LIST:
            deps = inputs
        elif path == _INDEX:
            deps = (_LIST, *archives)
        elif path in archives:
            deps = (inputs[archives.index(path)],)
        else:
            deps = ()
        nodes.append(BuildNode(path, digest, deps))
        records.append(dict(path=path, bytes=len(data), sha256=digest))
    graph = DependencyGraph(nodes)
    package = PackageManifest("game-room", "1", tuple(sha256(_canonical(r)).hexdigest() for r in records),
                              graph.digest, None)
    return _canonical(dict(schema=_SCHEMA, unsigned=True, projects=count, files=records,
                           build_graph_sha256=graph.digest,
                           address=ContentAddress("game-room", "sha256", package.digest).uri))


def build(page, project_list, sources):
    """Keep numbered files independent of user titles, including on Windows."""
    if not (1 <= len(sources) <= MAX_PROJECTS and 0 < len(page) <= MAX_PAGE
            and 0 < len(project_list) <= MAX_LIST):
        raise ValueError("invalid collection size")
    entries = {_INDEX: page, _LIST: project_list}
    for (settings, archive), (doc, project) in zip(_names(len(sources)), sources):
        entries[settings] = doc
        entries[archive] = project
    if sum(map(len, entries.values())) > _BUDGET.available(0):
        raise ValueError("bundle too large")
    entries["manifest.json"] = _manifest(entries, len(sources))
    output = BytesIO()
    with ZipFile(output, "w", allowZip64=False) as dest:
        for name, data in entries.items():
            info = ZipInfo(name)
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            dest.writestr(info, data)
    if output.tell() > MAX_BUNDLE:
        raise ValueError("bundle too large")
    return output.getvalue()


def read_list(raw: bytes):
    """Check a bundle before returning only its inert list. Never extract members.

    This checks integrity, not publisher identity. Every imported setting is
    independently validated and the desktop always rebuilds every game.
    """
    if not 0 < len(raw) <= MAX_BUNDLE:
        raise ValueError("invalid bundle size")
    # Only the exact fixed-size end record emitted above is supported. Bound
    # the directory *before* ZipFile builds a Python object for each entry.
    from struct import unpack

    if len(raw) < 22:
        raise ValueError("incomplete bundle")
    magic, disk, start, local, total, size, offset, comment = unpack("<4s4H2IH", raw[-22:])
    count, odd = divmod(total - 3, 2)
    if (magic != b"PK\x05\x06" or disk or start or local != total or comment or odd
            or not 1 <= count <= MAX_PROJECTS or size > _HEADER_ALLOWANCE
            or offset + size != len(raw) - 22 or raw[-42:-38] == b"PK\x06\x07"):
        raise ValueError("invalid bundle directory")
    from skeleton.app.creator_desktop import MAX_ZIP
    from skeleton.app.creator_design import LIMIT

    wanted = {_INDEX: MAX_PAGE, _LIST: MAX_LIST}
    for doc, project in _names(count):
        wanted[doc] = LIMIT
        wanted[project] = MAX_ZIP
    wanted["manifest.json"] = _HEADER_ALLOWANCE
    try:
        with ZipFile(BytesIO(raw)) as src:
            if src.namelist() != list(wanted):
                raise ValueError("unexpected bundle layout")
            entries = {}
            used = 0
            for item in src.infolist():
                if (item.orig_filename != item.filename or item.compress_type != ZIP_STORED or item.flag_bits
                        or item.external_attr != 0o100644 << 16 or item.compress_size != item.file_size
                        or not 0 < item.file_size <= wanted[item.filename]):
                    raise ValueError("invalid bundle member")
                if item.filename != "manifest.json" and item.file_size > _BUDGET.available(used):
                    raise ValueError("bundle too large")
                entries[item.filename] = src.read(item)
                used += item.file_size
    except (BadZipFile, RuntimeError, OverflowError, EOFError) as exc:
        raise ValueError("invalid game bundle") from exc
    if entries.pop("manifest.json") != _manifest(entries, count):
        raise ValueError("bundle integrity check failed")
    return entries[_LIST], [entries[doc] for doc, _ in _names(count)]
