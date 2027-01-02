"""Inspect exported Forge projects as data and exercise installed libraries offline."""
from __future__ import annotations

from hashlib import sha256
import io
import json
from pathlib import Path
import re
import stat
import zipfile
import zlib

from .capability_index import INDEXES, load_capability

_PACKAGES = {name.split(".")[1]: name for name in INDEXES}
_BATCHES = {"audio-assets": 1280, "documents": 640, "video": 320, "supply-chain": 160}
_MAX_FILES = 256
_MAX_BYTES = 8 * 1024 * 1024
_CORE = ("project.godot", "scripts/runtime/playable_game.gd", "data/content_bundle.json")
_DIGEST = re.compile(r"[0-9a-f]{64}")


def _receipt(path: Path, *, contracts: bool = False) -> dict:
    from skeleton.forge.source_manifest import source_manifest
    # Never extract files or let the editor, engine or script loader see this input.
    if not path.is_file():
        raise ValueError("Select a local Forge source ZIP")
    with path.open("rb") as handle:
        raw = handle.read(_MAX_BYTES + 1)
    if len(raw) > _MAX_BYTES:
        raise ValueError("Archive exceeds 8 MiB")
    files = {}
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        members = archive.infolist()
        if not 1 <= len(members) <= _MAX_FILES or sum(x.file_size for x in members) > _MAX_BYTES:
            raise ValueError("Project exceeds the inspection budget")
        for item in members:
            if (item.filename in files or item.orig_filename != item.filename or item.is_dir()
                    or item.flag_bits & 1 or item.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                    or stat.S_IFMT(item.external_attr >> 16) not in (0, stat.S_IFREG)):
                raise ValueError("Unsupported archive member")
            files[item.filename] = archive.read(item).decode("utf-8")
    if not all(files.get(path, "").strip() for path in _CORE):
        raise ValueError("Missing Forge project, game script or content bundle")
    manifest = source_manifest(files)
    content = json.loads(files["data/content_bundle.json"])
    if not isinstance(content, dict) or content.get("schema_version") != "skeleton.game_content_bundle.v1":
        raise ValueError("Unrecognized game content")
    if contracts:
        from skeleton.app.source_contracts import inspect_contracts
        manifest["contracts"] = inspect_contracts(files)
    return manifest


def _exercise(package: str, number: int, digest: str) -> str:
    module = load_capability(package, number)
    organ = module.Organ()
    pointers = (digest,)
    if package == _PACKAGES["audio"]:
        pulse = module.EraPulse(1, 1, 1, 8000, 1, 0.5, pointers=pointers, cool=True)
    elif package == _PACKAGES["cue"]:
        pulse = module.CuePulse(1, 1, house="github", topic="forge", depth="r1", think="proof",
                                obscure="mla", pointers=pointers, cool=True)
    else:
        pulse = module.Pulse(1, 1, getattr(module, "TOKEN", "forge"), pointers=pointers, cool=True)
    card = organ.family_gate(pulse) if package == _PACKAGES["cue"] else organ.admit(pulse)
    undo = organ.reverse()
    if (card.get("hit") != 1 or card.get("id") != module.CAP_ID or card.get("stored_prose") != 0
            or not _DIGEST.fullmatch(card.get("digest", "")) or not undo
            or undo.get("digest") != card["digest"] or organ.reverse() is not None):
        raise ValueError("Capability admission or rollback failed")
    return card["digest"]


def _batch(name: str) -> dict:
    # These older libraries provide their own fixed, whole-volume runner.
    if name == "audio-assets":
        from skeleton.audio.vol156.conductor import Conductor
    elif name == "documents":
        from skeleton.document_vision.vol155.conductor import Conductor
    elif name == "video":
        from skeleton.video.vol158.conductor import Conductor
    elif name == "supply-chain":
        from skeleton.supply_chain.vol178.conductor import Conductor
    else:
        raise ValueError("Unknown volume")
    group = Conductor()
    cards = group.pulse_all(1, 1)
    admitted = sum(c.get("hit") == 1 for c in cards)
    reversed_count = group.reverse_all()
    if len(cards) != _BATCHES[name] or admitted != len(cards) or reversed_count != admitted:
        raise ValueError("Volume response or reversal failed")
    return {"family": name, "checked": len(cards), "admitted": admitted, "reversed": reversed_count}


def inspect_build(path: Path, *, against: Path | None = None, expected: str | None = None,
                  library: str | None = None, contracts: bool = False, layers: bool = False) -> dict:
    """Compare source identity, then run reversible local compatibility checks."""
    current = _receipt(path, contracts=contracts)
    digest = current["sha256"]
    if expected is not None and (not _DIGEST.fullmatch(expected) or expected != digest):
        raise ValueError("Source does not match the expected Forge manifest")
    report = {"schema": "skeleton.forge.build_inspection.v1", "source_sha256": digest,
              "files": current["file_count"], "execution": "source-only", "checks": []}
    if contracts:
        report["contracts"] = current["contracts"]
        if not current["contracts"]["passed"]:
            report["checked"] = 0
            return report
    if layers:
        from .layer_diagnostics import check_layers
        report["layers"] = check_layers(digest, current["file_count"], _MAX_FILES)
        if not report["layers"]["passed"]:
            report["checked"] = 0
            return report
    if against is not None:
        previous = _receipt(against)["files"]
        now = current["files"]
        report["changes"] = {"added": sorted(now.keys() - previous.keys()),
                             "removed": sorted(previous.keys() - now.keys()),
                             "modified": sorted(n for n in previous.keys() & now.keys() if previous[n] != now[n])}
    if library in _BATCHES:
        report["checks"].append(_batch(library))
    else:
        for name in ([library] if library else _PACKAGES):
            if name not in _PACKAGES:
                raise ValueError("Unknown library")
            package = _PACKAGES[name]
            count = INDEXES[package][1]
            slot = int(sha256((name + digest).encode()).hexdigest(), 16) % count + 1
            selected = range(1, count + 1) if library else (slot,)
            receipt = sha256()
            for number in selected:
                receipt.update(bytes.fromhex(_exercise(package, number, digest)))
            report["checks"].append({"family": name, "checked": len(selected), "admitted": len(selected),
                                     "reversed": len(selected), "sha256": receipt.hexdigest(),
                                     "selection": "all" if library else slot})
    report["checked"] = sum(check["checked"] for check in report["checks"])
    return report


def add_inspection_parser(sub) -> None:
    parser = sub.add_parser("inspect-build", help="compare Forge source ZIPs and test installed libraries offline")
    parser.add_argument("archive", type=Path, help="Godot source ZIP exported by Forge")
    parser.add_argument("--against", type=Path, help="earlier export to compare")
    parser.add_argument("--expected", help="require this Forge source manifest SHA-256")
    parser.add_argument("--library", choices=sorted([*_PACKAGES, *_BATCHES]),
                        help="exercise an entire library instead of one selection per indexed family")
    parser.add_argument("--check-layers", action="store_true",
                        help="probe the installed CS-300 validators for refusal and recovery using project size")
    parser.add_argument("--contracts", action="store_true",
                        help="check 44 project requirements plus a field challenge when present")
    parser.add_argument("--json", action="store_true", dest="as_json")


def run_inspection(args) -> int:
    try:
        result = inspect_build(args.archive, against=args.against, expected=args.expected, library=args.library,
                               contracts=args.contracts, layers=args.check_layers)
    except (OSError, LookupError, ImportError, AttributeError, TypeError, RuntimeError, ValueError,
            EOFError, zipfile.BadZipFile, zlib.error) as exc:
        # Archive member names and library details can contain private information.
        reason = ("Source manifest mismatch" if str(exc) == "Source does not match the expected Forge manifest"
                  else "Check the Forge ZIP, size limits and installed libraries")
        print(json.dumps({"error": reason}) if args.as_json else reason)
        return 1
    if args.as_json:
        print(json.dumps(result, sort_keys=True))
    else:
        print(f"{result['files']} source files · {result['source_sha256']}")
        if "contracts" in result:
            failed = result["contracts"]["failed"]
            print(f"{result['contracts']['checked']} source checks, {len(failed)} failed")
            for name in failed:
                print("  " + name)
        if "layers" in result:
            layers = result["layers"]
            print(f"{layers['checked']} local validators, {len(layers['failed'])} failed. No release approval.")
            for name in layers["failed"]:
                print("  " + name)
        for change, paths in result.get("changes", {}).items():
            print(f"{len(paths)} {change}")
            for item in paths:
                print("  " + json.dumps(item))
        print(f"{result['checked']} local capability checks. No project scripts executed.")
    return 0 if all(result.get(key, {}).get("passed", True) for key in ("contracts", "layers")) else 1
