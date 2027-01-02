"""Pinned-commit, exhaustive tracked-file inventory for the canonical repo machine.

This is a derived, read-only projection. It does not replace the repository
model, read arbitrary working-tree content, or authorize file moves/deletions.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from collections.abc import Iterable
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import subprocess
import sys
import tempfile

from skeleton.repo_intelligence.git_index import GitIndex, GitIndexError
from .atlas import placement_for_path
from .config import MAX_CONFIG_BYTES, MachineConfig, parse_machine_config
from .runtime_trace import RuntimeTrace, trace_runtime


SCHEMA = "skeleton.repo-machine.tracked-atlas.v1"
MODES = {"100644", "100755", "120000", "160000"}
MAX_TREE_BYTES = 64 * 1024 * 1024


class TrackedAtlasError(RuntimeError):
    """An incomplete or ambiguous inventory must fail rather than truncate."""


class _PinnedIndex(GitIndex):
    @staticmethod
    def _safe_git_environment() -> dict[str, str]:
        return {
            **GitIndex._safe_git_environment(), "GIT_NO_REPLACE_OBJECTS": "1",
            "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": "",
        }

    def tree_objects(self, commit: str) -> dict[str, str]:
        """Resolve directory pins from this commit, including excluded children."""
        raw = self._git(("ls-tree", "-r", "-d", "-z", "--full-tree", commit))
        if len(raw) > MAX_TREE_BYTES or (raw and not raw.endswith(b"\0")):
            raise TrackedAtlasError("incomplete or oversized directory listing")
        trees = {}
        for record in raw.split(b"\0")[:-1]:
            meta, _, name = record.partition(b"\t")
            path = self._canonical_path(name)
            oid = meta.removeprefix(b"040000 tree ")
            if (path in trees or len(oid) != len(commit) or
                    any(c not in b"0123456789abcdef" for c in oid)):
                raise TrackedAtlasError("ambiguous or invalid directory object")
            trees[path] = oid.decode("ascii")
        return trees

    def read_blobs(self, records: dict[str, dict[str, object]], paths: Iterable[str]) -> dict[str, bytes]:
        """Read bounded, preselected Git blobs without filters, checkout or network."""
        names = list(paths)
        if not names:
            return {}
        request = b"".join(str(records[p]["oid"]).encode("ascii") + b"\n" for p in names)
        try:
            batch = subprocess.run(
                ["git", "-c", "core.fsmonitor=false", "cat-file", "--batch"],
                cwd=self.root, env=self._safe_git_environment(), input=request,
                capture_output=True, timeout=self.timeout_seconds, check=True,
            ).stdout
        except (subprocess.SubprocessError, OSError) as exc:
            raise TrackedAtlasError("failed to read pinned Git blobs") from exc
        offset = 0
        result = {}
        for path in names:
            row = records[path]
            header = f"{row['oid']} blob {row['size']}\n".encode("ascii")
            if not batch.startswith(header, offset):
                raise TrackedAtlasError("missing or mismatched Git blob")
            start = offset + len(header)
            end = start + int(row["size"])
            if batch[end:end + 1] != b"\n":
                raise TrackedAtlasError("truncated Git blob response")
            result[path] = batch[start:end]
            offset = end + 1
        if offset != len(batch):
            raise TrackedAtlasError("unexpected trailing Git blob response")
        return result


def _json_bytes(value: object) -> bytes:
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n").encode("utf-8")


def parse_tree(raw: bytes, *, max_files: int = 250_000) -> list[dict[str, object]]:
    """Parse all NUL-separated Git ls-tree entries, including gitlinks/symlinks."""
    if not isinstance(raw, bytes) or len(raw) > MAX_TREE_BYTES:
        raise TrackedAtlasError("Git tree response exceeds configured byte limit")
    if raw and not raw.endswith(b"\0"):
        raise TrackedAtlasError("incomplete Git tree output")
    files: list[dict[str, object]] = []
    seen: set[str] = set()
    for record in raw.split(b"\0"):
        if not record:
            continue
        try:
            metadata, encoded_path = record.split(b"\t", 1)
            mode_b, kind_b, blob_b, size_b = metadata.split()
            mode, kind, object_id = mode_b.decode("ascii"), kind_b.decode("ascii"), blob_b.decode("ascii")
            path = os.fsdecode(encoded_path)
        except (ValueError, UnicodeDecodeError) as exc:
            raise TrackedAtlasError("malformed Git tree record") from exc
        pure = PurePosixPath(path)
        if (
            not path or "\x00" in path or "\\" in path or
            pure.is_absolute() or pure.as_posix() != path or
            any(part in {"", ".", ".."} for part in path.split("/"))
        ):
            raise TrackedAtlasError("unsafe or noncanonical Git path")
        if mode not in MODES or kind != ("commit" if mode == "160000" else "blob"):
            raise TrackedAtlasError("unexpected Git object kind or mode")
        if len(object_id) not in (40, 64) or any(c not in "0123456789abcdef" for c in object_id):
            raise TrackedAtlasError("invalid Git object identity")
        if mode == "160000":
            if size_b != b"-":
                raise TrackedAtlasError("gitlink must not expose a blob size")
            size = None
        else:
            if not size_b.isdigit():
                raise TrackedAtlasError("missing blob size")
            size = int(size_b)
        if path in seen:
            raise TrackedAtlasError("duplicate tracked path")
        seen.add(path)
        files.append({"path": path, "mode": mode, "type": kind, "oid": object_id, "size": size})
        if len(files) > max_files:
            raise TrackedAtlasError("tracked file count exceeds configured limit")
    return sorted(files, key=lambda record: os.fsencode(str(record["path"])))


def _feature_family(path: str) -> str:
    """Structural directory family, not a claim of semantic/runtime ownership."""
    parts = PurePosixPath(path).parts
    if len(parts) == 1:
        return "<root>"
    if parts[0] == "satellites" and len(parts) >= 3 and parts[1] == "branch-snapshots":
        return "satellites/branch-snapshots"
    if parts[0] == "skeleton" and len(parts) >= 4 and parts[1] == "ai":
        return "/".join(parts[:4])
    return "/".join(parts[: min(len(parts) - 1, 3)])


def build_artifacts(
    files: list[dict[str, object]],
    config: MachineConfig,
    *,
    commit: str,
    tree: str,
    object_format: str,
    trace: RuntimeTrace | None = None,
) -> dict[str, bytes]:
    if object_format not in {"sha1", "sha256"}:
        raise TrackedAtlasError("unsupported Git object format")
    expected_length = 40 if object_format == "sha1" else 64
    if any(len(str(row["oid"])) != expected_length for row in files):
        raise TrackedAtlasError("mixed or inconsistent Git object formats")
    groups: dict[str, dict[str, object]] = {}
    families: Counter[str] = Counter()
    duplicates: dict[str, list[tuple[str, str]]] = defaultdict(list)
    inventory: list[bytes] = []
    total_bytes = 0
    for source in files:
        path = str(source["path"])
        placement = placement_for_path(config, path)
        family = _feature_family(path)
        item = {
            **source,
            "zone": placement.zone,
            "owner": placement.owner,
            "lifecycle": placement.lifecycle,
            "feature_family": family,
        }
        if trace is not None:
            item["runtime"] = trace.describe(path, str(source["mode"]), placement.zone)
        inventory.append(_json_bytes(item))
        zone = groups.setdefault(placement.zone, {
            "owner": placement.owner, "lifecycle": placement.lifecycle,
            "files": 0, "bytes": 0, "families": {},
        })
        zone["files"] += 1
        if source["size"] is not None:
            total_bytes += int(source["size"])
            zone["bytes"] += int(source["size"])
        families[family] += 1
        zone_families = zone["families"]
        zone_families[family] = zone_families.get(family, 0) + 1
        if source["type"] == "blob":
            duplicates[str(source["oid"])].append((path, str(source["mode"])))
    for zone in groups.values():
        zone["families"] = dict(sorted(zone["families"].items()))
    repeated = []
    classifications: Counter[str] = Counter()
    for oid, members in duplicates.items():
        if len(members) < 2:
            continue
        modes = sorted({mode for _, mode in members})
        paths = sorted(path for path, _ in members)
        repeated.append({
            "oid": oid,
            "mode": modes[0] if len(modes) == 1 else "mixed",
            "modes": modes,
            "paths": paths,
            "count": len(members),
            "review_required": True,
        })
        if trace is not None:
            evidence = trace.duplicate_evidence(paths, modes)
            repeated[-1]["mirror"] = evidence
            classifications[evidence["classification"]] += 1
    repeated.sort(key=lambda row: (-row["count"], row["oid"]))
    manifest = {
        "schema": SCHEMA,
        "source_commit": commit,
        "source_tree": tree,
        "object_format": object_format,
        "tracked_entries": len(files),
        "tracked_blob_bytes": total_bytes,
        "tracked_gitlinks": sum(row["type"] == "commit" for row in files),
        "exact_duplicate_groups": len(repeated),
        "exact_duplicate_paths": sum(row["count"] for row in repeated),
        "groups": len(groups),
        "feature_families": len(families),
        "coverage": "complete",
        "classification": "structural-path-derived",
        "mutation_authority": "none",
    }
    outputs = {
        "files.jsonl": b"".join(inventory),
        "groups.json": _json_bytes({
            "schema": SCHEMA, "groups": dict(sorted(groups.items())),
            "feature_families": dict(sorted(families.items())),
        }),
        "exact-duplicates.json": _json_bytes({"schema": SCHEMA, "groups": repeated}),
    }
    if trace is not None:
        manifest["runtime_trace"] = trace.report()
        manifest["duplicate_group_classifications"] = dict(classifications)
        if trace.review is not None:
            manifest["review"] = {
                "scope": "Static review only. Components connect unresolved originals via explicit references. "
                         "A root has no caller in this graph. A main candidate is not a registered command.",
                "paths": len(trace.review),
                "kinds": dict(Counter(row["kind"] for row in trace.review.values())),
                "components": len({r["component"] for r in trace.review.values() if "component" in r}),
                "main_candidates": sum(bool(row.get("main_candidate")) for row in trace.review.values()),
            }
            outputs["review.jsonl"] = b"".join(
                _json_bytes({"path": path, **row})
                for path, row in trace.review.items()
            )
    manifest["artifacts"] = {
        name: {"sha256": sha256(content).hexdigest(), "size": len(content)}
        for name, content in sorted(outputs.items())
    }
    outputs["manifest.json"] = _json_bytes(manifest)
    return outputs


def build_from_git(
    root: str | Path, *, max_files: int = 250_000, trace: bool = False,
    require_trace: tuple[str, ...] = (),
    require_implementation: tuple[str, ...] = (),
    require_mirror: tuple[str, ...] = (),
    require_facade: tuple[str, ...] = (),
    review_gaps: bool = False,
    review_against: str | Path | None = None,
    explain: tuple[str, ...] = (),
    require_package_data: tuple[str, ...] = (),
) -> dict[str, bytes]:
    """Pin HEAD before scanning and fail if it changes before publication."""
    if review_against is not None:
        from .launch_review import baseline, reconcile, supporting_imports
        previous_commit, previous = baseline(review_against, SCHEMA)
        review_gaps = True
    git = _PinnedIndex(root, max_files=max_files, timeout_seconds=90)
    commit = git._git(("rev-parse", "--verify", "HEAD")).decode("ascii").strip()
    tree = git._git(("rev-parse", "--verify", commit + "^{tree}")).decode("ascii").strip()
    fmt = git._git(("rev-parse", "--show-object-format")).decode("ascii").strip()
    raw = git._git(("ls-tree", "-r", "-z", "--long", "--full-tree", commit))
    records = parse_tree(raw, max_files=max_files)
    by_path = {str(row["path"]): row for row in records}

    def read(paths: Iterable[str]) -> dict[str, bytes]:
        return git.read_blobs(by_path, paths)

    policy = ".machine/repository.toml"
    rule = by_path.get(policy)
    if not rule or rule["mode"] not in ("100644", "100755") or int(rule["size"]) > MAX_CONFIG_BYTES:
        raise TrackedAtlasError("expected a bounded, regular machine config at HEAD")
    config = parse_machine_config(read([policy])[policy])
    runtime = None
    if any((trace, require_trace, require_implementation, require_package_data,
            require_mirror, require_facade, explain, review_gaps)):
        runtime = trace_runtime(records, read, min(config.max_file_bytes, 2_000_000),
                                trees=git.tree_objects(commit), review_gaps=review_gaps)
        for path in require_facade:
            reason = runtime.facades.get(path, {}).get("status", "outside facade mappings")
            if reason != "owner-linked":
                raise TrackedAtlasError(f"unverified facade for {path!r} ({reason})")
        for path in require_mirror:
            reason = runtime.mirror_status.get(path, "outside mirror mappings")
            if reason != "pinned-source-linked":
                raise TrackedAtlasError(f"unverified mirror for {path!r} ({reason})")
        for path in require_package_data:
            if path not in runtime.package_data:
                raise TrackedAtlasError(f"no explicit package-data match for {path!r}")
        for path in require_trace:
            if path not in runtime.parents:
                raise TrackedAtlasError(f"no static application path to {path!r}")
            if not runtime.complete_path(path):
                raise TrackedAtlasError(f"incomplete static path for {path!r}")
        for path in require_implementation:
            if runtime.implementation(path) is None:
                reason = runtime.mirror_status.get(path, "no complete application path")
                raise TrackedAtlasError(f"unresolved implementation for {path!r} ({reason})")
    result = build_artifacts(records, config, commit=commit, tree=tree, object_format=fmt, trace=runtime)
    if review_against is not None and runtime is not None:
        refs, skipped = supporting_imports(
            by_path, read, previous.keys() | runtime.review.keys(), min(config.max_file_bytes, 2_000_000)
        )
        rows = []
        actions = Counter()
        blocked = 0
        for entry in reconcile(runtime, previous, refs):
            path = entry["path"]
            record = by_path.get(path)
            entry["oid"] = record["oid"] if record else None
            if record:
                entry["owner"] = placement_for_path(config, path).owner
            blocked += int(entry["blocked"])
            actions[entry["action"]] += 1
            rows.append(_json_bytes(entry))
        manifest = json.loads(result["manifest.json"])
        manifest["launch_review"] = {
            "baseline": previous_commit, "baseline_paths": len(previous), "total": len(rows),
            "added": len(runtime.review.keys() - previous.keys()), "blocked": blocked,
            "actions": dict(actions), "skipped_support_files": skipped,
            "scope": "Static review only. Supporting Python imports, owner assignment and routing "
                     "provide no evidence of test results, execution, approval or release readiness.",
        }
        data = b"".join(rows)
        result["launch-review.jsonl"] = data
        manifest["artifacts"]["launch-review.jsonl"] = {"size": len(data), "sha256": sha256(data).hexdigest()}
        result["manifest.json"] = _json_bytes(manifest)
    if explain and runtime is not None:
        paths = {row["path"] for row in records}
        if any(name not in paths for name in explain):
            raise TrackedAtlasError("expected tracked repository-relative paths for --explain")
        result["routes.json"] = _json_bytes({
            "commit": commit, "paths": [runtime.explain(name) for name in dict.fromkeys(explain)],
        })
    if git._git(("rev-parse", "--verify", "HEAD")).decode("ascii").strip() != commit:
        raise TrackedAtlasError("HEAD changed during inventory")
    return result


def publish(artifacts: dict[str, bytes], output_dir: str | Path, *, check: bool = False) -> None:
    destination = Path(output_dir)
    if check:
        for name, content in artifacts.items():
            path = destination / name
            if not path.is_file() or path.read_bytes() != content:
                raise TrackedAtlasError(f"missing or stale tracked atlas artifact: {name}")
        return
    destination.mkdir(parents=True, exist_ok=True)
    for name, content in artifacts.items():
        with tempfile.NamedTemporaryFile(dir=destination, prefix=".atlas-", delete=False) as tmp:
            try:
                tmp.write(content)
                temp_path = Path(tmp.name)
            except BaseException:
                Path(tmp.name).unlink(missing_ok=True)
                raise
        os.replace(temp_path, destination / name)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Rebuild/check the exact Git-tree repository atlas")
    parser.add_argument("--root", default=".")
    parser.add_argument("--output", default=".machine/tracked-inventory")
    parser.add_argument("--max-files", type=int, default=250_000)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--trace-runtime", action="store_true", help="trace app declarations and imports at HEAD")
    parser.add_argument("--require-trace", action="append", default=[], metavar="PATH",
                        help="require static evidence for this tracked path (repeatable, implies --trace-runtime)")
    parser.add_argument("--require-implementation", action="append", default=[], metavar="PATH",
                        help="require a clean direct route or a byte- and mode-identical pinned copy of "
                             "a traced canonical source. Use --require-trace to require the direct route.")
    parser.add_argument("--review-gaps", action="store_true",
                        help="map unresolved sources, references and declared copies to review.jsonl without granting coverage")
    parser.add_argument("--review-against", metavar="PRIOR_INVENTORY",
                        help="reconcile every prior gap plus new gaps, including cycles and test/tool references")
    parser.add_argument("--require-integrated", action="store_true",
                        help="exit nonzero after reporting if unresolved paths or trace issues remain")
    parser.add_argument("--require-facade", action="append", default=[], metavar="PATH",
                        help="check a declared wrapper for a top-level import of its pinned, linked source. "
                             "Does not prove byte equality or a direct route to the wrapper.")
    parser.add_argument("--require-mirror", action="append", default=[], metavar="PATH",
                        help="require a pinned, matching copy with a clean route to the original, "
                             "even when the copy has its own caller")
    parser.add_argument("--explain", action="append", default=[], metavar="PATH",
                        help="include direct and source import chains for a tracked path (repeatable, routes.json)")
    parser.add_argument("--require-package-data", action="append", default=[], metavar="PATH",
                        help="require a tracked regular file matching an explicit setuptools package-data "
                             "pattern (repeatable, implies --trace-runtime). Does not check wheel contents.")
    args = parser.parse_args(argv)
    try:
        if args.review_against and Path(args.output).resolve() == Path(args.review_against).resolve():
            raise TrackedAtlasError("choose an output separate from the review baseline")
        artifacts = build_from_git(args.root, max_files=args.max_files, trace=args.trace_runtime,
                                   require_trace=tuple(args.require_trace),
                                   require_implementation=tuple(args.require_implementation),
                                   require_facade=tuple(args.require_facade), review_gaps=args.review_gaps or args.require_integrated,
                                   review_against=args.review_against,
                                   require_mirror=tuple(args.require_mirror), explain=tuple(args.explain),
                                   require_package_data=tuple(args.require_package_data))
        publish(artifacts, args.output, check=args.check)
        summary = json.loads(artifacts["manifest.json"])
        print(json.dumps({
            "commit": summary["source_commit"],
            "files": summary["tracked_entries"],
            "exact_duplicate_groups": summary["exact_duplicate_groups"],
            "groups": summary["groups"],
            "checked": args.check,
            **({"launch_review": summary["launch_review"]} if "launch_review" in summary else {}),
            **({"routes": json.loads(artifacts["routes.json"])["paths"]} if args.explain else {}),
            **({
                "trace": summary["runtime_trace"]["states"],
                "facade_imports": summary["runtime_trace"]["facade_imports"],
                **({"review": summary["review"]} if "review" in summary else {}),
                "untraced_mirror_resolution": summary["runtime_trace"]["untraced_mirror_resolution"],
                "duplicate_groups": summary["duplicate_group_classifications"],
                "package_data_files": summary["runtime_trace"]["package_data"]["files"],
                "unmatched_package_data": summary["runtime_trace"]["package_data"]["unmatched"],
            } if "runtime_trace" in summary else {}),
        }, sort_keys=True))
        if args.require_integrated and (
            summary["review"]["paths"] or any(summary["runtime_trace"]["issues"].values())
            or summary.get("launch_review", {}).get("blocked")
        ):
            print("tracked atlas: unresolved integration evidence", file=sys.stderr)
            return 2
    except (TrackedAtlasError, GitIndexError, OSError, ValueError, KeyError, TypeError) as exc:
        print(f"tracked atlas: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
