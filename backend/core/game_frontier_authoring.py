"""Authenticated Forge Studio authoring through canonical game-learning revisions.

This is an application adapter, NOT a second persistence/runtime. Existing
workspace project files and versioned save_editor own the source, while Forge
Studio creates actual map, NPC, event, quest and native game content.
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sqlite3
import threading
from typing import Any, Mapping

from core.game_learning import GameLearningError, _digest, _json, workspace
from skeleton.forge.game_frontier_studio import StudioError, compile_studio_expedition
from skeleton.forge.game_frontier_studio_authoring import (
    AUTHORING_ACTIONS, apply_authoring_batch, authored_summary,
    authored_tile_region, project_digest,
)
from skeleton.forge.game_frontier_studio_document import (
    authored_document, create_authoring_project, load_authored_document,
)
from skeleton.jeeves.game_frontier_expedition_generation import ArchipelagoProfile

from skeleton.kernel.game_save_plane import ChunkReceiptStore, GameSavePlane, SavePlaneError
from skeleton.persistence.game_save_sqlite import (
    SqliteCheckpointStore, SqliteReplayJournal, check_replay_capacity,
    game_save_transaction, open_game_save_db,
)

SOURCE_PATH = "game/editor/frontier_studio.json"


async def _source(scope: Mapping[str, str], project_id: str):
    scope = workspace._scope(scope["tenant_id"], scope["owner_id"])
    owner = await workspace.get_project(scope, project_id)
    bound = await workspace._project(project_id, scope, owner["version"])
    binding = await workspace._input(scope, bound, require_execution=False)
    await workspace._authority(scope, binding)
    record = next((item for item in owner["files"]
                   if item["path"] == SOURCE_PATH), None)
    authored = (
        create_authoring_project(project_id)
        if record is None else
        load_authored_document(record["content"], project_id=project_id)
    )
    return owner, authored


async def document(scope: Mapping[str, str], project_id: str) -> dict:
    owner, authored = await _source(scope, project_id)
    return {**authored_summary(authored),
            "schema": "skeleton.game.frontier_studio_document.v1",
            "project_id": project_id, "expected_version": owner["version"],
            "studio_file": SOURCE_PATH,
            "already_saved": any(f["path"] == SOURCE_PATH for f in owner["files"])}


async def copy_tiles(scope: Mapping[str, str], project_id: str,
                     *, layer: str, x: int, y: int,
                     width: int, height: int) -> dict:
    _, authored = await _source(scope, project_id)
    return authored_tile_region(authored, layer, x=x, y=y,
                                width=width, height=height)


async def edit(scope: Mapping[str, str], project_id: str,
               body: Mapping[str, Any], *, preview: bool) -> dict:
    if (set(body) != {"expected_version", "expected_sha256", "idempotency_key", "steps"}
            or type(body.get("expected_version")) is not int or body["expected_version"] < 1
            or type(body.get("expected_sha256")) is not str
            or len(body["expected_sha256"]) != 64
            or any(char not in "0123456789abcdef" for char in body["expected_sha256"])
            or type(body.get("idempotency_key")) is not str
            or not body.get("idempotency_key")):
        raise GameLearningError("frontier_pre_dispatch", "Exact version, source digest and operation key are required.")
    request_digest = _digest({"schema": "skeleton.forge.authoring-edit-request.v1", "project_id": project_id,
                              "request": dict(body)})
    if not preview:
        original = await workspace.editor_origin_receipt(scope, project_id, body["idempotency_key"], request_digest)
        if original is not None:
            if not original["committed"]:
                original = await workspace.resume_editor_origin(scope, project_id, body["idempotency_key"], request_digest)
                return _committed_authoring_result(project_id, original, replayed=True)
            # Recovery does not execute old inputs; retain the existing current
            # source authority check before exposing its private saved summary.
            await _source(scope, project_id)
            return _committed_authoring_result(project_id, original, replayed=True)
    owner, authored = await _source(scope, project_id)
    before = project_digest(authored)
    if owner["version"] != body["expected_version"] or before != body["expected_sha256"]:
        raise GameLearningError("frontier_pre_dispatch",
                                "Studio source version or digest has changed.", 409)
    try:
        result = apply_authoring_batch(authored, body["steps"])
    except StudioError as error:
        raise GameLearningError("frontier_pre_dispatch", "The queued authoring parameters were rejected before any source write. Review the tool values and saved source.") from error
    candidate = result["project"]
    candidate_digest = project_digest(candidate)
    if preview:
        return {"schema": "skeleton.game.frontier_studio_preview.v1",
                "source_sha256": before, "candidate_sha256": candidate_digest,
                "batch_receipt": result["receipt"],
                "summary": authored_summary(candidate),
                "persisted": False}
    if before == candidate_digest:
        raise GameLearningError("frontier_pre_dispatch", "Unchanged edits cannot create a redundant project revision.")
    rendered = authored_document(candidate)
    files = [{"path": item["path"], "content": item["content"]}
             for item in owner["files"] if item["path"] != SOURCE_PATH]
    files.append({"path": SOURCE_PATH, "content": rendered})
    origin = {"kind": "frontier_authoring.v1", "request_digest": request_digest,
              "source_sha256": before, "candidate_sha256": candidate_digest,
              "batch_receipt": result["receipt"]}
    await workspace.save_editor(scope, project_id, {
        "expected_version": owner["version"],
        "idempotency_key": body["idempotency_key"],
        "files": files,
        "entrypoint": owner["entrypoint"],
    }, origin=origin)
    original = await workspace.editor_origin_receipt(scope, project_id, body["idempotency_key"], request_digest)
    if original is None or not original["committed"]:
        raise GameLearningError("frontier_save_unconfirmed", "The original save has no verified committed receipt. Its authoring steps were not repeated.", 409)
    return _committed_authoring_result(project_id, original, replayed=False)


def _committed_authoring_result(project_id: str, original: Mapping[str, Any], *, replayed: bool) -> dict:
    origin = original["origin"]
    source = next(item for item in original["files"] if item["path"] == SOURCE_PATH)
    candidate = load_authored_document(source["content"], project_id=project_id)
    return {"schema": "skeleton.game.frontier_studio_committed.v1",
            "project_id": project_id, "expected_version": original["version"],
            "source_sha256": origin["candidate_sha256"],
            "batch_receipt": origin["batch_receipt"],
            "summary": authored_summary(candidate),
            "persisted": True, "request_id": original["request_id"],
            "origin_request_digest": origin["request_digest"],
            "original_source_sha256": origin["source_sha256"],
            "head_version": original["head_version"], "replayed": replayed}


async def compile_game(scope: Mapping[str, str], project_id: str,
                       *, seed: int, islands: int, include_godot: bool) -> dict:
    owner, authored = await _source(scope, project_id)
    profile = ArchipelagoProfile(seed=seed, islands=islands, caverns=0,
                                 include_underwater=True, include_portals=True)
    output = compile_studio_expedition(
        authored, profile, playtest_routes=4, include_godot=include_godot)
    files = output.get("godot_project_files")
    if files is not None:
        if sum(len(data.encode("utf-8")) for data in files.values()) > 2_000_000:
            raise StudioError("native playable game files exceed bounded response")
    return {
        "schema": "skeleton.game.frontier_studio_build.v1",
        "project_id": project_id, "source_version": owner["version"],
        "source_sha256": project_digest(authored),
        "world_sha256": output["world_digest"],
        "gameplay": output["playtest"],
        "world_nodes": output["waypoints"],
        "travel_edges": output["travel_edges"],
        "file_count": len(files) if files is not None else 0,
        "godot_project_files": files,
        "native_engine_executed": False,
        "release_certified": False,
        "receipt_sha256": output["receipt_digest"],
    }


def catalog() -> dict:
    return {"schema": "skeleton.game.frontier_studio_authoring_catalog.v1",
            "actions": AUTHORING_ACTIONS[:500], "action_count": len(AUTHORING_ACTIONS),
            "core_action_count": 500, "recipe_count": len(AUTHORING_ACTIONS) - 500,
            "classic_recipe_count": 4500, "expanded_recipe_count": 45000,
            "directed_recipe_count": 450000,
            "final_recipe_count": 4500000,
            "worldline_recipe_count": 45000000,
            "phase_recipe_count": 450000000,
            "campaign_recipe_count": 4500000000,
            "chronicle_recipe_count": 45000000000,
             "epoch_recipe_count": 450000000000,
            "continuity_recipe_count": 4500000000000,
            "recipe_search_path": "/api/game-frontier-authoring/recipes",
            "persistence_owner": "canonical_game_learning_workspace",
            "source_file": SOURCE_PATH}



async def export_native_project(scope: Mapping[str, str], project_id: str,
                                body: Mapping[str, Any]) -> dict:
    """Write an actually emitted Godot project into canonical owned project files.

    The game comes from Forge's existing original expedition compiler, and the
    versioned workspace save transaction is authoritative. No mock binaries,
    arbitrary filesystem locations or second project DB are created.
    """
    owner, authored = await _source(scope, project_id)
    if (owner["version"] != body.get("expected_version")
            or project_digest(authored) != body.get("expected_sha256")):
        raise GameLearningError("studio_source_conflict",
                                "Studio project changed before native build.", 409)
    seed, islands = body.get("seed"), body.get("islands")
    if (type(seed) is not int or not 0 <= seed <= 2**63 - 1
            or type(islands) is not int or not 3 <= islands <= 64):
        raise StudioError("bounded original world generation profile required")
    original = compile_studio_expedition(
        authored, ArchipelagoProfile(seed=seed, islands=islands, caverns=0),
        playtest_routes=4, include_godot=True,
    )
    generated = original["godot_project_files"]
    folder = "game/generated/frontier_native/" + original["world_digest"][:16] + "/"
    paths = [folder + leaf for leaf in generated]
    if len(set(paths)) != len(paths):
        raise StudioError("duplicate native Godot source file")
    existing = {f["path"] for f in owner["files"]}
    if any(path in existing for path in paths):
        raise GameLearningError("studio_build_collision",
                                "Native output for this exact content already exists.", 409)
    files = [{"path": f["path"], "content": f["content"]} for f in owner["files"]]
    files.extend({"path": folder + name, "content": content}
                 for name, content in sorted(generated.items()))
    saved = await workspace.save_editor(scope, project_id, {
        "expected_version": owner["version"],
        "idempotency_key": body["idempotency_key"],
        "files": files, "entrypoint": owner["entrypoint"],
    })
    saved_paths = {f["path"] for f in saved["files"]}
    if not set(paths) <= saved_paths:
        raise GameLearningError("studio_native_save_mismatch",
                                "Native build was not committed to project source.", 409)
    return {
        "schema": "skeleton.game.frontier_studio_native_export.v1",
        "project_id": project_id, "source_sha256": project_digest(authored),
        "game_world_sha256": original["world_digest"],
        "expected_version": saved["version"],
        "file_count": len(paths), "file_paths": paths,
        "playtest": original["playtest"],
        "receipt_sha256": original["receipt_digest"],
        "saved": True, "native_executed": False, "release_certified": False,
    }



async def simulate_gameplay(scope: Mapping[str, str], project_id: str,
                            body: Mapping[str, Any]) -> dict:
    """Actually evaluate authored RPG signals, 3D zone occupancy and field force.

    Uses canonical deterministic Forge RPG evaluator and native body force
    equation; the position and sensor snapshot are declared simulation inputs.
    Results are playable *reference* mechanics, not a fabricated native capture.
    """
    from dataclasses import asdict
    from hashlib import sha256
    import json
    import math
    from skeleton.forge.game_frontier_rpg_events import evaluate_environment_events
    from skeleton.forge.game_frontier_studio import (
        compile_studio_gameplay_zones, compile_studio_gameplay_force_fields,
    )
    from skeleton.jeeves.game_frontier_native_fields import calculated_native_field_force

    version, authored = await _source(scope, project_id)
    xyz = body.get("position_xyz_m")
    mass = body.get("mass_kg")
    if (type(xyz) is not list or len(xyz) != 3 or
            any(type(v) not in (int, float) or not math.isfinite(v) or abs(v) > 1e7
                for v in xyz) or type(mass) not in (int, float)
            or not math.isfinite(mass) or not 0 < mass <= 100000):
        raise StudioError("gameplay simulation needs bounded position and body mass")
    zones = compile_studio_gameplay_zones(authored)["zones"]
    fields = compile_studio_gameplay_force_fields(authored)["fields"]
    entered = []
    for zone in zones:
        center = zone["center_xyz_m"]
        delta_squared = sum((a-b)**2 for a, b in zip(xyz, center))
        if delta_squared <= zone["radius_m"] ** 2:
            entered.append({
                "zone_id": zone["id"],
                "actor_id": zone["actor_id"],
                "event_page_id": zone["event_page_id"],
                "action_kind": zone["action_kind"],
            })
    forces = []
    total = [0.0, 0.0, 0.0]
    for field in fields:
        force = calculated_native_field_force(field, xyz, mass)
        total = [a+b for a,b in zip(total,force)]
        forces.append({
            "field_id": field["id"], "force_xyz_n": list(force),
        })
    evaluation = evaluate_environment_events(
        authored.environmental_pages,
        current=body.get("current_signals", {}),
        previous=body.get("previous_signals", {}),
        flags=body.get("flags", {}),
        now_ms=body.get("now_ms", 0),
    )
    result = {
        "schema": "skeleton.game.frontier_studio_gameplay_reference.v1",
        "project_id": project_id,
        "source_version": version["version"],
        "source_sha256": project_digest(authored),
        "position_xyz_m": xyz, "mass_kg": mass,
        "occupied_zones": entered,
        "zone_count": len(zones),
        "force_field_count": len(fields),
        "field_forces": forces,
        "net_force_xyz_n": total,
        "environment_accepted": [asdict(item) for item in evaluation.accepted],
        "environment_suppressed": list(evaluation.suppressed),
        "missing_sensor_signals": list(evaluation.missing_signals),
        "source_observed": False, "native_engine_executed": False,
    }
    result["receipt_sha256"] = sha256(json.dumps(
        result, sort_keys=True, separators=(",", ":"),
        allow_nan=False).encode("utf-8")).hexdigest()
    return result


async def audit_epic_interlayer(scope: Mapping[str, str], project_id: str,
                                body: Mapping[str, Any]) -> dict:
    """Recheck registered interlayer references against authoritative project.

    No native transfer and no new source owner. Each receipt binds the exact
    canonical project revision and is independently replayed before reply.
    """
    from skeleton.forge.game_frontier_studio_epic_route_graph import (
        audit_epic_interlayer_routes, verify_epic_interlayer_routes,
    )
    owner, authored = await _source(scope, project_id)
    report = audit_epic_interlayer_routes(authored, body)
    if not verify_epic_interlayer_routes(authored, body, report):
        raise StudioError("Epic route witness failed replay against saved source")
    return {
        **report, "source_version": owner["version"],
        "verified_against_authoritative_source": True,
    }


async def audit_walkable_routes(scope: Mapping[str, str], project_id: str,
                                body: Mapping[str, Any]) -> dict:
    """Inspect up to 100 source-tile routes without modifying project state.

    Existing game-learning workspace authorization and versioning remain the
    only source owners. Reference replay is not a native Godot playthrough.
    """
    from skeleton.forge.game_frontier_studio_route_assurance import (
        audit_route_playthroughs, verify_route_playthroughs,
    )

    owner, authored = await _source(scope, project_id)
    scenarios = body.get("scenarios")
    report = audit_route_playthroughs(authored, scenarios)
    if not verify_route_playthroughs(authored, scenarios, report):
        raise StudioError("route replay proof diverged from the authored source")
    return {
        **report,
        "source_version": owner["version"],
        "verified_against_authoritative_source": True,
    }


# Player progress is separate from editable source. The workspace still owns
# access, including the source-rights and revision checks in _source.
GAME_SAVE_DB_ENV = "SKELETON_GAME_SAVE_DB"
_SAVE_DB = Path(__file__).resolve().parents[1] / "data" / "game_frontier.sqlite3"
_save_connection: sqlite3.Connection | None = None
_save_lock = threading.Lock()
_save_capacity = threading.BoundedSemaphore(8)


def _reset_save_plane() -> None:
    """Release the handle; subsequent operations reload committed state."""
    global _save_connection
    with _save_lock:
        if _save_connection is not None:
            _save_connection.close()
            _save_connection = None


def _save_prefix(scope: Mapping[str, str], project_id: str) -> str:
    parts = (scope["tenant_id"], scope["owner_id"], project_id)
    # Retain unambiguous GF-B keys. A slash in any original scope field
    # cannot alias another tenant/project in the escaped namespace.
    if any("/" in value for value in parts):
        return "gf-b2:" + _digest(parts) + "/"
    return "/".join(parts) + "/"


def _save_operation(prefix: str, name: str, operation, write: bool) -> dict:
    global _save_connection
    try:
        with _save_lock:
            if _save_connection is None:
                path = os.environ.get(GAME_SAVE_DB_ENV)
                if path is None:
                    _SAVE_DB.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                    path = str(_SAVE_DB)
                if not path.strip():
                    raise OSError("invalid game save location")
                _save_connection = open_game_save_db(path)
            with game_save_transaction(_save_connection, prefix, write=write):
                return operation(_save_connection, prefix + name)
    except (sqlite3.Error, OSError) as exc:
        raise GameLearningError(
            "game_save_unavailable", "Game progress storage is unavailable.", 503
        ) from exc
    except (KeyError, TypeError, ValueError, RecursionError, OverflowError) as exc:
        raise SavePlaneError("game progress record is invalid") from exc


async def _owned_progress(scope, project_id, name, operation, *, write=False):
    scope = workspace._scope(scope["tenant_id"], scope["owner_id"])
    if (not name or len(name) > 128 or name != name.strip() or "/" in name
            or any(ord(char) < 32 for char in name)):
        raise GameLearningError("invalid_progress_name", "Choose a valid save slot or replay name.")
    await _source(scope, project_id)
    if not _save_capacity.acquire(blocking=False):
        raise GameLearningError("game_save_busy", "Game progress storage is busy. Retry shortly.", 503)
    try:
        task = asyncio.create_task(asyncio.to_thread(
            _save_operation, _save_prefix(scope, project_id), name, operation, write
        ))
        # Cancellation cannot release a worker slot mid-transaction.
        try:
            result = await asyncio.shield(task)
        except asyncio.CancelledError:
            while not task.done():
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    break
            if not task.cancelled():
                task.exception()
            raise
    finally:
        _save_capacity.release()
    # Access may have changed during SQLite I/O. Never return an old
    # project's private progress based only on the initial workspace check.
    await _source(scope, project_id)
    return result


def _progress_number(value, minimum=0, maximum=2**63 - 1):
    if type(value) is not int or not minimum <= value <= maximum:
        raise GameLearningError("invalid_progress_range", "Invalid progress range.")


async def save_game_state(scope, project_id, slot, sequence, sections, receipts=None):
    _progress_number(sequence)
    receipts = [] if receipts is None else receipts
    if (type(sections) is not dict or len(sections) > 64
            or any(not key or len(key) > 256 or type(value) is not dict for key, value in sections.items())
            or type(receipts) is not list or len(receipts) > 10000):
        raise GameLearningError("invalid_save", "Invalid game state or receipt collection.")
    payload = _json({"sections": sections, "receipts": receipts}, maximum=1024 * 1024)

    def save(conn, key):
        request = json.loads(payload)
        chunks = ChunkReceiptStore()
        for item in request["receipts"]:
            if (type(item) is not dict or set(item) != {"chunk_id", "body"}
                    or type(item["chunk_id"]) is not str or not 1 <= len(item["chunk_id"]) <= 256
                    or type(item["body"]) is not dict):
                raise GameLearningError("invalid_receipt", "Invalid chunk receipt.")
            chunks.put(item["chunk_id"], item["body"])
        plane = GameSavePlane(store=SqliteCheckpointStore(conn, component=GameSavePlane.COMPONENT_PREFIX + key))
        checkpoint = plane.save(key, sequence, request["sections"], receipts=chunks if request["receipts"] else None)
        return {"schema": "skeleton.game.frontier_save.v1", "project_id": project_id,
                "slot": slot, "sequence": checkpoint.sequence, "seal": checkpoint.seal,
                "receipt_root": checkpoint.state.get("receipt_root")}

    return await _owned_progress(scope, project_id, slot, save, write=True)


async def restore_game_state(scope, project_id, slot, sequence=None, receipt_cursor=0, receipt_limit=100):
    if sequence is not None:
        _progress_number(sequence)
    _progress_number(receipt_cursor)
    _progress_number(receipt_limit, 1, 500)

    def restore(conn, key):
        component = GameSavePlane.COMPONENT_PREFIX + key
        plane = GameSavePlane(store=SqliteCheckpointStore(conn, component=component))
        sections, receipts = plane.restore(key, sequence=sequence)
        selected = (plane.store.restore(component) if sequence is None else
                    next(c for c in plane.store.history(component) if c.sequence == sequence))
        result = {"schema": "skeleton.game.frontier_restore.v1", "project_id": project_id,
                  "slot": slot, "sequence": selected.sequence, "seal": selected.seal,
                  "sections": sections, "backups": list(plane.backups(key)), "receipts": None}
        if receipts is not None:
            page = receipts.page(cursor=receipt_cursor, limit=receipt_limit)
            result["receipts"] = {
                "items": [{"chunk_id": item.chunk_id, "digest": item.digest, "body": item.body}
                          for item in page.items],
                "next_cursor": page.next_cursor, "total": page.total, "root": receipts.root(),
            }
        return result

    return await _owned_progress(scope, project_id, slot, restore)


async def record_replay_frames(scope, project_id, stream, frames):
    if type(frames) is not list or not 1 <= len(frames) <= 4096:
        raise GameLearningError("invalid_replay", "Submit between 1 and 4096 frames.")
    payload = _json(frames, maximum=1024 * 1024)

    def record(conn, key):
        check_replay_capacity(conn, key)
        journal = SqliteReplayJournal(conn, key)
        for item in json.loads(payload):
            if type(item) is not dict or set(item) != {"frame", "event"} or type(item["event"]) is not dict:
                raise GameLearningError("invalid_frame", "Invalid replay frame.")
            _progress_number(item["frame"])
            _json(item["event"], maximum=16384)
            journal.append(item["frame"], item["event"])
        check_replay_capacity(conn, key)
        return {"stream": stream, "head_digest": journal.head_digest(), "frames": len(journal.frames())}

    return await _owned_progress(scope, project_id, stream, record, write=True)


async def replay_frames(scope, project_id, stream, after=-1, upto=None, context_upto=None, limit=512):
    _progress_number(after, -1)
    _progress_number(limit, 1, 512)
    if upto is not None:
        _progress_number(upto, max(0, after))
    if context_upto is not None:
        _progress_number(context_upto)

    def read(conn, key):
        check_replay_capacity(conn, key)
        journal = SqliteReplayJournal(conn, key)
        frames = []
        next_after = None
        for frame, event in journal.frames(after=after):
            if upto is not None and frame > upto:
                break
            if len(frames) == limit:
                next_after = frames[-1]["frame"]
                break
            frames.append({"frame": frame, "event": event})
        return {"stream": stream, "frames": frames, "next_after": next_after,
                "ai_context": journal.ai_context(upto=upto if context_upto is None else context_upto),
                "head_digest": journal.head_digest()}

    return await _owned_progress(scope, project_id, stream, read)
