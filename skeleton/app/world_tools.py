"""CLI for source-bound dependency-ordered original-world workflows."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path

from skeleton.app.scene_schedule import _strict
from skeleton.ai.game_builder.studio_ecosystem_quest import StudioQuestError
from skeleton.ai.game_builder.studio_world_dependency_editor import (
    publish_dependency_editor, load_dependency_editor_export,
)
from skeleton.ai.game_builder.studio_world_dependency import (
    compile_dependency_world_batch, execute_dependency_world_batch,
    publish_dependency_execution, restore_dependency_execution,
    render_dependency_world_html,
)


def _example(project: str) -> dict:
    """Derive a typed read-only request from the installed project and catalog."""
    from skeleton.jeeves.studio_walk_tool import faction_reputation_tool_schema
    from skeleton.ai.game_builder.studio_world_dependency import SCHEMA, PROMPT
    from skeleton.ai.game_builder.studio_ecosystem_canon_proof import audit_canon_source
    from skeleton.ai.game_builder.studio_ecosystem_catalog import read_blueprint

    source = audit_canon_source(read_blueprint(project), authorized=True)
    tool = faction_reputation_tool_schema()
    request = {
        "tool": tool["name"],
        "arguments": {
            "schema": tool["parameters"]["properties"]["schema"]["const"],
            "project_id": project, "expected_source_digest": source["source_digest"],
            "decisions": [],
        },
    }
    return {"schema": SCHEMA, "prompt": PROMPT, "steps": [
        {"id": "reputation", "depends_on": [], "request": request},
    ]}


def main(argv: list[str] | None = None, *, require_operator: bool = True) -> int:
    ap = argparse.ArgumentParser(allow_abbrev=False, description="Canonical original world dependency workflow")
    ap.add_argument("--trusted-local-operator", action="store_true", required=require_operator)
    ap.add_argument("--expected-catalog", help="Required for execution, restore or editor import")
    modes = ap.add_mutually_exclusive_group(required=True)
    modes.add_argument("--catalog", action="store_true", help="Show admitted read-only tools and the catalog digest")
    modes.add_argument("--example", metavar="PROJECT_ID", help="Preview a graph pinned to a story project")
    modes.add_argument("--graph", help="Strict bounded typed dependency graph JSON")
    modes.add_argument("--restore", type=Path, help="Existing private execution directory")
    modes.add_argument("--import-graph", type=Path, help="Private exported dependency graph")
    ap.add_argument("--baseline-proof", help="Source-replayed original graph proof JSON")
    ap.add_argument("--publish", type=Path, help="Existing private output directory")
    ap.add_argument("--editor-directory", type=Path, help="Existing private editor directory")
    ap.add_argument("--html-sha256", action="store_true")
    args = ap.parse_args(argv)
    if (args.publish or args.editor_directory or args.restore or args.import_graph) and (
            not hasattr(os, "O_NOFOLLOW") or not hasattr(os, "O_DIRECTORY")):
        ap.error("Private files need POSIX directory support. Use --example or --graph to preview on Windows.")
    if args.catalog or args.example is not None:
        if (args.publish or args.editor_directory or args.html_sha256
                or args.baseline_proof is not None or args.expected_catalog is not None):
            ap.error("catalog and example are read-only previews")
        from skeleton.jeeves.studio_world_tool_router import world_tool_catalog
        from skeleton.ai.game_builder.studio_world_batch import VERIFIED_READ_ONLY_TOOLS
        try:
            catalog = world_tool_catalog()
            report = {"catalog_digest": catalog["catalog_digest"], "file_write_performed": False}
            if args.catalog:
                report["tools"] = [tool for tool in catalog["tools"]
                                   if tool["name"] in VERIFIED_READ_ONLY_TOOLS
                                   and not tool["explicit_authoring_permission_required"]]
            else:
                graph = _example(args.example)
                proof = compile_dependency_world_batch(
                    graph, authorized=True, expected_catalog_digest=catalog["catalog_digest"])
                report.update(graph=graph, proof_digest=proof["proof_digest"])
        except (StudioQuestError, OSError, ValueError, TypeError, KeyError):
            ap.error("cannot verify this project against the installed catalog")
        print(json.dumps(report, sort_keys=True, separators=(",", ":"), allow_nan=False))
        return 0
    if not args.expected_catalog:
        ap.error("supply --expected-catalog from a reviewed catalog or example")
    if args.import_graph and not args.baseline_proof:
        ap.error("dependency graph import requires baseline proof")
    if args.baseline_proof and not args.import_graph:
        ap.error("baseline proof is only valid for graph import")
    if args.restore and (args.publish or args.editor_directory):
        ap.error("restore is read-only; cannot combine with publication")
    try:
        if args.restore:
            execution = restore_dependency_execution(
                args.restore, authorized=True,
                expected_catalog_digest=args.expected_catalog,
            )
            proof = execution["dependency_proof"]
        else:
            if args.import_graph:
                graph = load_dependency_editor_export(
                    args.import_graph, authorized=True,
                    expected_catalog_digest=args.expected_catalog,
                    baseline_proof=_strict(args.baseline_proof, max_bytes=768 * 1024),
                )
            else:
                graph = _strict(args.graph, max_bytes=48 * 1024)
            proof = compile_dependency_world_batch(
                graph, authorized=True,
                expected_catalog_digest=args.expected_catalog,
            )
            execution = execute_dependency_world_batch(proof, authorized=True)
        output: dict[str, object] = {
            "dependency_proof": proof, "execution": execution,
            "file_write_performed": False,
        }
        if args.html_sha256:
            output["html_sha256"] = sha256(render_dependency_world_html(
                proof, authorized=True)).hexdigest()
        if args.editor_directory:
            output["editor"] = publish_dependency_editor(
                proof, args.editor_directory, authorized=True)
            output["file_write_performed"] = True
        if args.publish:
            output["publication"] = publish_dependency_execution(
                execution, args.publish, authorized=True)
            output["file_write_performed"] = True
    except (StudioQuestError, OSError, PermissionError, ValueError,
            TypeError, UnicodeError, RecursionError) as exc:
        ap.error(str(exc))
    print(json.dumps(output, sort_keys=True, separators=(",", ":"),
                     allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
