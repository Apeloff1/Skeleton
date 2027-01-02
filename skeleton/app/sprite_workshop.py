"""Local sprite authoring via the canonical project store and atlas exporter."""
from __future__ import annotations

from hashlib import sha256
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

# Outline, shade, body, rim, trim, light, boots and visor.
_PALETTES = {
    "lagoon": "101e35 176978 34b29d a1f5c3 ff865f fff9cf 794c56 142f4a",
    "ember": "301835 a93946 e06439 ffc67c 65ddd8 fff9d6 683956 422331",
    "orchid": "201633 683c99 ab70c7 f3bbef 74e5ee fff4dc 603950 321f4d",
    "cobalt": "141d39 284f99 488cef 9ae9ff ffb749 fff4ce 665177 1c2545",
    "brass": "291d2e 965031 e49c39 ffe787 eb5d72 fff4e9 5e3743 40283d",
    "lichen": "152b30 45704c 81ad50 ddf578 e88b57 fff8df 7b503e 23363e",
    "glacier": "1b294d 497aa2 99c5d9 d9f6fd e35869 fff6bd 654c6a 334065",
    "berry": "2a173c a73572 dc6190 fcbab2 93df8f fff4e2 583460 472140",
}
_PROJECT = "lantern_trail"


def options() -> list:
    return [
        ("actor", "Character", ("scout", "sprout", "owl", "beetle"), "scout"),
        ("palette", "Palette", tuple(_PALETTES), "lagoon"),
        ("gear", "Equipment", ("scarf", "wings", "lantern", "satchel"), "scarf"),
        ("speed", "Walk cycle (fps)", (4, 20), "10"),
        ("scale", "Pixel scale", (1, 4), "2"),
        ("padding", "Atlas gutter (px)", (0, 4), "1"),
    ]


def _check(fields):
    if type(fields) is not dict or set(fields) != {k for k, *_ in options()}:
        raise ValueError("Choose all six sprite controls.")
    for key, label, choices, _ in options():
        value = fields[key]
        if type(choices[0]) is int:
            choices = tuple(str(i) for i in range(choices[0], choices[1] + 1))
        if type(value) is not str or value not in choices:
            raise ValueError(f"Invalid {label.lower()}.")


def _pixels(actor, gear, heading, step, blink=False):
    """16×16 originals. Feet, hands, gear and silhouette move on separate beats."""
    grid = [0] * 256
    lift = step % 2
    turn = 2 if heading == "east" else int(heading.endswith("east"))
    away = heading.startswith("north")
    swing = (1, 0, -1, 0)[step]

    def bar(x, y, n, colour):
        assert 0 <= x < x+n <= 16 and 0 <= y < 16
        grid[y*16+x:y*16+x+n] = [colour]*n

    def stamp(x, y, *rows):
        for j, row in enumerate(rows):
            for i, c in enumerate(row):
                if c != ".":
                    bar(x+i, y+j, 1, int(c))

    if gear == "wings":
        for x in (0, 12):
            stamp(x, 6+lift*2, "1111", "1441", "1461", ".131", "..11")
    elif gear == "scarf":
        stamp(0, 8+lift, "15551", ".15551", "....11")
    for side in (-1, 1):
        x = (5 if side < 0 else 8) + (swing*side if turn else 0)
        y = 13 - int(swing*side < 0)
        stamp(x, y, "171", "171", "111")
        stamp(2 if side < 0 else 11, 9+lift+swing*side, "111", "131", "161", ".1.")
    stamp(4, 8+lift, "11111111", "15555551", "12344321", "12333321", "11222211", ".111111.")
    if gear == "satchel" or away:
        stamp(5, 9+lift, "111111", "155551", "175571", "171171", "111111")
    if gear == "lantern":
        stamp(11, 9+lift, ".111.", "11511", "15651", "15651", ".111.")
    x = 2 + min(turn, 1)
    stamp(x, 2+lift, "...111111...", ".1144443311.", "143333333321",
          "143333333321", "133333333321", "123333333221", ".1222222221.", "..11111111..")
    if away:
        stamp(x+2, 5+lift, "23333332", "22311322", "22255222")
        if turn:
            stamp(x+9, 5+lift, "181", "161", "111")
    else:
        fx = x+1+turn
        width = 10-turn
        for j, colour in enumerate((1, 8, 8, 1)):
            bar(fx, 5+lift+j, width, colour)
            bar(fx, 5+lift+j, 1, 1)
            bar(fx+width-1, 5+lift+j, 1, 1)
        for xx in (fx+2, fx+width-3):
            if not blink:
                bar(xx, 6+lift, 1, 6)
            bar(xx, 7+lift, 1, 4 if blink else 6)
    if actor == "scout":
        stamp(x+3, lift, "11", "15", ".11")
        bar(x+5, 3+lift, 3, 5)
    elif actor == "sprout":
        stamp(x+1, lift, "111...111", "1441.1431", ".1331331.", "...121...")
    elif actor == "owl":
        stamp(x+1, 1+lift, "1........1", "141....141", "1431..1341")
        if not away:
            stamp(x+5+turn, 7+lift, "55", ".5")
    else:
        stamp(x+3, lift, "1....1", ".1..1.", "..11..", "..22..", "..22..")
        bar(x+3, 4+lift, 1, 5)
        bar(x+8, 4+lift, 1, 5)
    return grid


def _palette(name):
    return ["#00000000", *("#"+x+"ff" for x in _PALETTES[name].split())]


def _design(fields):
    from skeleton.jeeves.ai.studio_sprite_direction import FACING, validate_directional_animations

    def pixels(heading, step, blink=False):
        return _pixels(fields["actor"], fields["gear"], heading, step, blink)

    frames = [dict(frame_id="rest", duration_ms=950, pixels=pixels("south", 1)),
              dict(frame_id="blink", duration_ms=130, pixels=pixels("south", 1, True))]
    animations = [dict(name="idle", frame_ids=["rest", "blink"], loop=True)]
    variants, cues = [], []
    duration = round(1000 / int(fields["speed"]))
    for name in FACING:
        ids = []
        for step in range(4):
            frame = f"{name}_{step}"
            ids.append(frame)
            if name.endswith("west"):
                variants.append(dict(frame_id=frame, source_frame_id=frame.replace("west", "east"),
                                     transform="flip_horizontal", duration_ms=duration))
            else:
                frames.append(dict(frame_id=frame, duration_ms=duration, pixels=pixels(name, step)))
            if step in (0, 2):
                cues.append(dict(animation=name, frame_index=step, category="footstep",
                                 event_id="left_boot" if step == 0 else "right_boot"))
        animations.append(dict(name=name, frame_ids=ids, loop=True))
    validate_directional_animations({n: n for n in FACING},
                                    available=[a["name"] for a in animations], default="idle")
    gutter = int(fields["padding"])
    return dict(kind="pixel_sprite", asset_id="runner", width=16, height=16,
                pixel_scale=int(fields["scale"]), palette=_palette(fields["palette"]),
                frames=frames, animations=animations, variants=variants, cues=cues,
                atlas=dict(columns=6, padding_px=gutter, extrude_edges=bool(gutter),
                           power_of_two=False, alpha_threshold=1, pivot_px=[8, 8]))


def _assets(fields):
    from skeleton.forge.creator.command_surface import build_creator_command
    from skeleton.jeeves.ai.studio_creator_source import CreatorProjectSourceStore

    def command(op, **payload):
        return build_creator_command(op, project_id=_PROJECT, payload=payload)

    main = _design(fields)
    names = list(_PALETTES)
    second = names[(names.index(fields["palette"]) + 3) % len(names)]
    swaps = {a: b for a, b in zip(main["palette"], _palette(second), strict=True) if a != b}
    skin = dict(kind="sprite_palette_variant", parent_record_id="runner",
                asset_id="alternate", color_map=swaps)
    with TemporaryDirectory(prefix="jeeves-sprites-") as folder:
        root = Path(folder).resolve()
        with CreatorProjectSourceStore(root / "source.sqlite", project_id=_PROJECT,
                                       export_root=root) as store:
            for doc, deps in ((main, []), (skin, ["runner"])):
                store.create(command("create", intent=dict(record_id=doc["asset_id"],
                                     facet="sprite_forge", document=doc, depends_on=deps)))
            store.verify()
            exported = store.export(command("export", format="sprite-atlas-zip", artifact_name="art"))
            source = store.export(command("export", format="game-source-json", artifact_name="art"))
            package = (root / exported["artifact_name"]).read_bytes()
            records = (root / source["artifact_name"]).read_bytes()
    proof = exported["disk_verification"]
    if (proof["asset_count"] != 2 or proof["palette_variants_replayed"] != 1
            or not proof["all_rgba_hitbox_and_resource_bytes_replayed"]
            or proof["frame_cue_resources_replayed"] != 2
            or sha256(package).hexdigest() != proof["archive_sha256"]
            or sha256(records).hexdigest() != source["artifact_sha256"]):
        raise ValueError("Sprite export did not replay.")
    with ZipFile(io.BytesIO(package)) as z:
        files = {name: z.read(name) for name in z.namelist()}
    files["authoring.json"] = records
    files["art.zip"] = package
    files["art-verification.json"] = json.dumps(proof, sort_keys=True).encode()
    return files, second


def build(fields: dict[str, str]) -> tuple[bytes, str]:
    """Build an editable Godot 4 project, its original inputs and an offline player."""
    from skeleton.app.creator_design import document
    from skeleton.app.creator_workshops import SPRITE
    from skeleton.app.sprite_player import browser, native

    _check(fields)
    fields = dict(sorted(fields.items()))
    files, second = _assets(fields)
    meta = json.loads(files["sprites/runner.json"])
    files.update(native(meta["pixel_scale"]))
    design = document(SPRITE, fields)
    files["design.json"] = json.dumps(design, sort_keys=True).encode()
    files["index.html"] = browser(fields, second, files)
    summary = (
        f"Lantern Trail   /   {fields['actor'].title()} with {fields['gear']}\n"
        f"Palettes   /   {fields['palette'].title()} and {second.title()}\n"
        f"{len(meta['frames'])} frames per palette   /   {len(meta['animations'])} animations\n"
        f"PNG atlas   /   {meta['sheet_width_px']} × {meta['sheet_height_px']} pixels\n\n"
        "Move with the arrows to catch six lights. Press C to change palettes and R to restart. "
        "Use the browser inspector to step through frames, check collision masks and save PNGs.\n\n"
        "Extract the ZIP, import project.godot in Godot 4 and press F5. "
        "The art package includes replayed PNG, timing, hitbox and resource checks."
    )
    files["README.txt"] = (summary + "\n\nOpen index.html to play offline. See authoring.json "
                           "for source pixels, design.json to reopen the settings, sprites/ for Godot "
                           "resources and art.zip for the independently checked atlas package. "
                           "Changing extracted files requires a fresh review.\n").encode()
    output = io.BytesIO()
    with ZipFile(output, "w") as archive:
        for name, data in sorted(files.items()):
            info = ZipInfo(name)
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, data, compress_type=ZIP_DEFLATED)
    payload = output.getvalue()
    if len(payload) > 512 * 1024:
        raise ValueError("Sprite project exceeds the desktop archive limit.")
    return payload, summary


def standalone(payload: bytes) -> bytes:
    from skeleton.app.creator_design import replay
    from skeleton.app.creator_workshops import SPRITE

    return replay(payload, expected=SPRITE)[2]
