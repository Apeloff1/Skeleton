"""Portable creator inputs. Designs are data only and carry no authorizations."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import stat

SCHEMA = "skeleton.creator.design.v1"
LIMIT = 16384


def _local(path: Path, suffix=".json"):
    if (path.suffix.lower() != suffix or ".." in path.parts
            or str(path).startswith(("//", "\\\\")) or ":" in path.name):
        raise ValueError("choose a local design file")


def _read(path: Path, suffix: str, limit: int) -> bytes:
    _local(path, suffix)
    before = path.lstat()
    if (not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= limit
            or getattr(before, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError("invalid design file")

    def snapshot(info):
        return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)

    flags = (os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
             | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(os.open(path, flags), "rb") as stream:
        opened = os.fstat(stream.fileno())
        if not stat.S_ISREG(opened.st_mode) or snapshot(opened) != snapshot(before):
            raise ValueError("design changed")
        data = stream.read(limit + 1)
        if (len(data) != before.st_size or snapshot(os.fstat(stream.fileno())) != snapshot(before)
                or snapshot(path.lstat()) != snapshot(before)):
            raise ValueError("design changed")
    return data


def _validate(mode, fields):
    from skeleton.app import creator_desktop as ui

    if (type(mode) is not str or mode not in ui._HELP or type(fields) is not dict
            or any(type(v) is not str or not 0 < len(v) <= 128 for v in fields.values())):
        raise ValueError("invalid design fields")
    if mode == ui.LAB:
        from skeleton.app.creator_mechanics import selection
        if not {"family", "genre", "variant"} <= fields.keys():
            raise ValueError("incomplete mechanic settings")
        selection(fields)
        return
    catalog = ui._catalog() if mode == ui.STORY else ()
    controls = ui._fields(mode, catalog)
    # Map paths and approval state never leave the session.
    if set(fields) != {key for key, *_ in controls if key != "level_map"}:
        raise ValueError("missing or extra fields")
    for name, _, choices, _ in controls:
        if name == "level_map":
            continue
        value = fields[name]
        if choices and type(choices[0]) is int:
            if (not re.fullmatch(r"-?[0-9]{1,10}", value) or not choices[0] <= int(value) <= choices[1]
                    or (mode in ui.ACTIVITIES and str(int(value)) != value)):
                raise ValueError("out of range")
        elif choices:
            if value not in choices:
                raise ValueError("unknown option")
        elif name == "seed":
            ui._number(fields, name, 0, 2**32-1 if mode == ui.DRAGON else 2**31-1)
        elif name == "title":
            if not re.fullmatch(r"[\w][\w .,'!()-]{0,63}", value) or value != value.strip():
                raise ValueError("invalid title")
        else:
            raise ValueError("unsupported text field")
    if mode == ui.STORY and not any(
        r["genre"] == fields["genre"] and r["biome"] == fields["biome"] for r in catalog
    ):
        raise ValueError("unknown story")


def document(mode: str, fields: dict) -> dict:
    """Encode known, validated form values. Never serialize local file paths."""
    if "level_map" in fields:
        raise ValueError("map path cannot be shared")
    return {"schema": SCHEMA, "mode": mode, "settings": dict(fields)}


def save(path: Path, mode: str, fields: dict):
    from skeleton.app.creator_desktop import DRAGON
    from skeleton.app.mechanic_build import _publish_bytes

    _local(path)
    settings = dict(fields)
    if mode == DRAGON and settings.pop("level_map", ""):
        raise ValueError("save the Dragon map separately")
    _validate(mode, settings)
    data = json.dumps(document(mode, settings),
                      ensure_ascii=False, sort_keys=True, indent=2).encode()
    if len(data) > LIMIT:
        raise ValueError("design too large")
    _publish_bytes(path, data)


def load(path: Path, *, lab_genre="platformer"):
    """Read settings only. Never run project code or import a previous approval."""
    mode, fields, _ = load_project(path, lab_genre=lab_genre)
    return mode, fields


def load_project(path: Path, *, lab_genre="platformer"):
    """Read a single snapshot and retain verified expedition moves for the desktop."""
    from skeleton.app.creator_desktop import MAX_ZIP

    if path.suffix.lower() == ".zip":
        mode, fields, _, moves = _rebuild(_read(path, ".zip", MAX_ZIP))
        return mode, fields, moves
    return decode_project(_read(path, ".json", LIMIT), lab_genre=lab_genre)


def decode_project(data: bytes, *, lab_genre="platformer"):
    """Validate standalone and embedded inputs through the same bounded readers."""
    from skeleton.app.creator_desktop import JEEVES
    from skeleton.app import jeeves_expedition_run as run
    from skeleton.jeeves.native_fabric.laptop_ops.strict_json import decode

    doc = decode(data, maximum=LIMIT)
    if type(doc) is dict and doc.get("schema") == run.SCHEMA:
        game, moves, _ = run.decode_run(data)
        return JEEVES, run.fields_for(game), moves
    return (*_decode(data, lab_genre=lab_genre), "")


def _decode(data: bytes, *, lab_genre: str):
    from skeleton.jeeves.native_fabric.laptop_ops.strict_json import decode
    from skeleton.app.creator_desktop import LAB

    doc = decode(data, maximum=LIMIT)
    if type(doc) is not dict:
        raise ValueError("expected an object")
    if set(doc) == {"family", "variant", "controls"}:
        controls = doc["controls"]
        if (type(doc["variant"]) is not int or type(controls) is not dict
                or any(type(v) is not int for v in controls.values())):
            raise ValueError("invalid lab selection")
        fields = dict(family=doc["family"], variant=str(doc["variant"]), genre=lab_genre)
        fields.update({"control_" + k: str(v) for k, v in controls.items()})
        mode = LAB
    elif set(doc) == {"schema", "mode", "settings"} and doc["schema"] == SCHEMA:
        mode, fields = doc["mode"], doc["settings"]
    else:
        raise ValueError("unsupported design")
    _validate(mode, fields)
    return mode, fields


def replay(payload: bytes, *, expected: str | None = None) -> tuple[str, dict, bytes]:
    """Read one bounded design and reproduce the ZIP before returning a rebuilt page."""
    mode, fields, page, _ = _rebuild(payload, expected=expected)
    return mode, fields, page


def _rebuild(payload: bytes, *, expected: str | None = None):
    from io import BytesIO
    from zipfile import BadZipFile, ZipFile, ZIP_DEFLATED
    from zlib import error as CompressionError

    from skeleton.app.creator_desktop import MAX_ZIP, JEEVES
    from skeleton.app.creator_workshops import ACTIVITIES, workshop

    if type(payload) is not bytes or not 0 < len(payload) <= MAX_ZIP:
        raise ValueError("invalid workshop archive size")
    try:
        with ZipFile(BytesIO(payload)) as src:
            records = src.infolist()
            if len(records) > 128 or sum(m.filename == "design.json" for m in records) != 1:
                raise ValueError("expected one workshop design")
            member = src.getinfo("design.json")
            if (member.orig_filename != member.filename or member.flag_bits & 1
                    or member.compress_type != ZIP_DEFLATED or not 0 < member.file_size <= LIMIT):
                raise ValueError("invalid workshop design")
            with src.open(member) as stream:
                data = stream.read(LIMIT + 1)
            initial = None
            if any(m.filename == "run.json" for m in records):
                marker = src.getinfo("run.json")
                if (marker.orig_filename != marker.filename or marker.flag_bits & 1
                        or marker.compress_type != ZIP_DEFLATED or not 0 < marker.file_size <= LIMIT):
                    raise ValueError("invalid expedition save")
                with src.open(marker) as stream:
                    initial = stream.read(LIMIT + 1)
    except (BadZipFile, EOFError, CompressionError, RuntimeError, OverflowError) as exc:
        raise ValueError("invalid workshop archive") from exc
    mode, fields = _decode(data, lab_genre="platformer")
    moves = ""
    if expected is not None and expected != mode:
        raise ValueError("different workshop")
    if mode == JEEVES and initial:
        from skeleton.app import jeeves_expedition_run as run, jeeves_studio_tools

        game, moves, _ = run.decode_run(initial)
        if fields != run.fields_for(game):
            raise ValueError("different expedition")
        rebuilt = jeeves_studio_tools._archive(game, native=True, moves=moves)
    elif mode in ACTIVITIES:
        rebuilt, _ = workshop(mode).build(fields)
    else:
        raise ValueError("different workshop")
    if rebuilt != payload:
        raise ValueError("workshop export has changed")
    with ZipFile(BytesIO(rebuilt)) as src:
        return mode, fields, src.read("index.html"), moves
