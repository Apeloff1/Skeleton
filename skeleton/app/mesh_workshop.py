"""Build an original 3D prop, an interactive Godot physics scene and a local viewer."""
from __future__ import annotations

from hashlib import sha256
from io import BytesIO
import json
import math
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

_COLORS = {
    "lagoon": "#17a796ff", "ochre": "#ee8324ff", "indigo": "#4c48caff",
    "rose": "#d12e58ff", "cobalt": "#1954caff", "porcelain": "#e4dbbfff",
    "charcoal": "#161c28ff", "moss": "#78a732ff",
}
# PBR metallic, roughness and physical density in kg/m³.
_FINISHES = {
    "ceramic": (0, 235, 2300), "alloy": (850, 320, 2700),
    "rubber": (0, 950, 1100), "timber": (0, 640, 650),
}
_ROOT = "game/frontier/meshes/prop"
_LIMIT = 512 * 1024


def options() -> list:
    return [
        ("shape", "Shape", ("orb", "drum", "pillar", "cube", "beam", "tile"), "orb"),
        ("layout", "Arrangement", ("single", "tower", "ring", "pyramid", "row"), "pyramid"),
        ("color", "Pigment", tuple(_COLORS), "lagoon"),
        ("finish", "Material", tuple(_FINISHES), "ceramic"),
        ("size", "Width (cm)", (20, 160), "80"),
        ("detail", "Round segments", (16, 40), "24"),
        ("bounce", "Bounce (%)", (0, 95), "48"),
    ]


def _validate(fields: dict) -> None:
    if type(fields) is not dict or set(fields) != {k for k, *_ in options()}:
        raise ValueError("Choose all prop settings.")
    for key, label, domain, _ in options():
        val = fields[key]
        if type(val) is not str or len(val) > 16:
            raise ValueError("Invalid " + label)
        if isinstance(domain[0], int):
            if (not val.isascii() or not val.isdigit() or str(int(val)) != val
                    or not domain[0] <= int(val) <= domain[1]):
                raise ValueError("Check " + label)
        elif val not in domain:
            raise ValueError("Choose a listed " + label)


def _record(key, facet, doc, *parents):
    from skeleton.jeeves.ai.studio_interaction_contract import digest

    deps = list(parents)
    return dict(record_id=key, facet=facet, revision=1, document=doc, depends_on=deps,
                source_sha256=digest([key, facet, 1, doc, deps]))


def _layout(layout, width, height):
    # Leave a small gap between colliders when the bodies are first released.
    step = width * 1.06
    lift = height * 1.04
    if layout == "tower":
        return [(0, i * lift, 0) for i in range(4)]
    if layout == "ring":
        return [(step * 1.45 * math.cos(i * math.pi / 4), 0,
                 step * 1.45 * math.sin(i * math.pi / 4)) for i in range(8)]
    if layout == "pyramid":
        return [(step * (i - (2 - j) / 2), lift * j, 0) for j in range(3) for i in range(3 - j)]
    if layout == "row":
        return [(i * step, 0, 0) for i in range(-2, 3)]
    return [(0, 0, 0)]


def _compile(fields):
    from skeleton.jeeves.ai.studio_original_mesh import compile_original_mesh
    from skeleton.jeeves.ai.studio_original_mesh_godot import (
        compile_mesh_godot_resources, verify_mesh_godot_resources,
    )
    from skeleton.jeeves.ai.studio_original_mesh_lod import compile_original_mesh_lod_set
    from skeleton.jeeves.ai.studio_original_mesh_physics import compile_original_mesh_physics
    from skeleton.jeeves.ai.studio_original_mesh_placements import (
        PLACEMENT_SOURCE, compile_original_mesh_placement_source_bundle, compile_original_mesh_placements,
    )
    from skeleton.app.creator_design import document
    from skeleton.app.creator_workshops import MESH
    from skeleton.app.mesh_view import godot_files, render

    size = int(fields["size"]) * 10
    shape = fields["shape"]
    primitive = {"orb": "uv_sphere", "drum": "cylinder", "pillar": "cylinder"}.get(shape, "box")
    height = {"pillar": size * 2, "beam": size // 3, "tile": size // 6}.get(shape, size)
    depth = size // 3 if shape == "beam" else size
    metallic, roughness, density = _FINISHES[fields["finish"]]
    segments = int(fields["detail"])
    base = _record("model", "asset_forge", dict(
        kind="procedural_mesh", primitive=primitive, asset_id="prop", size_mm=[size, height, depth],
        segments=segments, color_rgba=_COLORS[fields["color"]],
        metallic_per_mille=metallic, roughness_per_mille=roughness,
    ))
    physics = _record("body", "physics", dict(
        kind="procedural_mesh_physics", base_record_id="model", asset_id="prop",
        body_type="rigid", density_kg_m3=density, friction_per_mille=680,
        restitution_per_mille=int(fields["bounce"]) * 10, collision_layer=1, collision_mask=1,
    ), "model")
    records = {"model": base, "body": physics}
    radial = primitive != "box"
    body = compile_original_mesh_physics(base, physics, has_lod=radial)
    props = body["metadata"]
    mesh = compile_original_mesh(base)
    info = mesh["metadata"]
    files = {
        _ROOT + ".glb": mesh["glb"],
        _ROOT + ".source.json": dict(record=base, metadata=info),
        _ROOT + ".physics.tscn": body["scene"],
        _ROOT + ".physics.source.json": dict(base_record=base, author_record=physics, metadata=props),
        "design.json": document(MESH, fields),
    }
    positions = _layout(fields["layout"], size, height)
    for i, (x, y, z) in enumerate(positions):
        key = "piece_" + str(i)
        records[key] = _record(key, "scene_forge", dict(
            kind="original_mesh_instance", instance_id=key, base_record_id="model",
            asset_id="prop", physics_record_id="body", position_mm=[round(x), round(y + height/2), round(z)],
            rotation_deg=[0, 0, 0], scale_per_mille=1000,
        ), "model", "body")
    radius = max(math.hypot(x, z) + size for x, _, z in positions)
    top = max(y for _, y, _ in positions) + height
    span = round(max(radius * 2, top))
    levels, variants = [], [mesh["glb"]]
    manifest = None
    if radial:
        lod = records["distance"] = _record("distance", "asset_forge", dict(
            kind="procedural_mesh_lod_set", asset_id="prop", base_record_id="model",
            levels=[dict(level=1, segments=segments//2, switch_distance_mm=max(2400, span * 3)),
                    dict(level=2, segments=max(6, segments//4), switch_distance_mm=max(4800, span * 6))],
        ), "model")
        result = compile_original_mesh_lod_set(base, lod)
        manifest = result["manifest"]
        files[_ROOT + ".lods.source.json"] = dict(base_record=base, author_record=lod, manifest=manifest)
        for variant in result["levels"]:
            files[_ROOT + ".lod" + str(variant["level"]) + ".glb"] = variant["glb"]
            variants.append(variant["glb"])
    scenes = compile_mesh_godot_resources(info, lod_manifest=manifest)
    scene_receipt = verify_mesh_godot_resources(info, scenes, lod_manifest=manifest)
    files.update(scenes)
    if radial:
        levels.append(dict(
            asset_id="prop", source_record_id="distance", source_sha256=lod["source_sha256"],
            base_glb_sha256=info["glb_sha256"], lod_manifest_sha256=manifest["receipt_sha256"],
            levels=len(manifest["levels"]), godot_source_receipt_sha256=scene_receipt["receipt_sha256"],
        ))
    placement = compile_original_mesh_placements(
        records, lod_assets=frozenset({"prop"} if radial else ()), physics_assets=frozenset({"prop"}),
    )
    files.update(placement["files"])
    files[PLACEMENT_SOURCE] = compile_original_mesh_placement_source_bundle(records, placement)
    files["inventory.json"] = dict(
        native_mesh_lod_switching_verified=False, native_collision_physics_verified=False,
        packaged_original_mesh_lods=levels, packaged_original_mesh_physics=[dict(
            asset_id="prop", source_record_id="body", source_sha256=physics["source_sha256"],
            base_glb_sha256=info["glb_sha256"], metadata_receipt_sha256=props["receipt_sha256"],
            lod_bound=radial, scene_sha256=props["scene_sha256"],
        )],
    )
    points = [entry["position_mm"] for entry in placement["metadata"]["instances"]]
    files.update(godot_files(span, top))
    files["index.html"] = render(fields, variants, points, span, top, props["rigid_mass_kg"])
    summary = (
        f"{shape.title()}   /   {fields['layout'].title()}   /   {len(points)} bodies\n"
        f"{size} × {height} × {depth} mm   /   {props['rigid_mass_kg']:.2f} kg each\n"
        f"{info['vertices']} vertices   /   {info['triangles']} triangles per model\n"
        f"{props['collider']['shape']}   /   Bounce {fields['bounce']}%\n"
        + ("Three mesh detail levels" if radial else "Fixed six-face mesh, independent of round segments")
        + "\n\nDrag in the viewer to orbit. Save the ZIP, extract it and import project.godot "
          "in Godot 4. Press F5, then Space to launch the props. R resets the scene."
    )
    return files, info, summary


def build(fields: dict[str, str]) -> tuple[bytes, str]:
    from skeleton.jeeves.ai.studio_original_mesh import verify_original_mesh
    from skeleton.jeeves.ai.studio_original_mesh_lod_package_verify import verify_original_mesh_archive_resources
    from skeleton.jeeves.ai.studio_original_mesh_physics_package_verify import verify_original_mesh_physics_archive

    _validate(fields)
    files, info, summary = _compile(fields)
    out = BytesIO()
    hashes = {}
    with ZipFile(out, "w") as z:
        for name, content in sorted(files.items()):
            if isinstance(content, dict):
                content = json.dumps(content, sort_keys=True, separators=(",", ":"), allow_nan=False)
            raw = content.encode() if isinstance(content, str) else content
            hashes[name] = sha256(raw).hexdigest()
            item = ZipInfo(name)
            item.create_system = 3
            item.external_attr = 0o100644 << 16
            z.writestr(item, raw, compress_type=ZIP_DEFLATED)
    if out.tell() > _LIMIT:
        raise ValueError("Prop bundle exceeds desktop size limit")
    with ZipFile(out) as archive:
        source = json.loads(archive.read(_ROOT + ".source.json"))
        verify_original_mesh(source["record"], archive.read(_ROOT + ".glb"), info)
        proof = json.loads(archive.read("inventory.json"))
        models = [dict(metadata=info)]
        verify_original_mesh_archive_resources(archive, hashes, proof, models)
        verify_original_mesh_physics_archive(archive, hashes, proof, models)
    return out.getvalue(), summary


def standalone(payload: bytes) -> bytes:
    from skeleton.app.creator_design import replay
    from skeleton.app.creator_workshops import MESH

    return replay(payload, expected=MESH)[2]
