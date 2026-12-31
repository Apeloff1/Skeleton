"""Review an ordered set of local projects and export a standalone Game Room."""
from __future__ import annotations

from base64 import b64encode
import gzip
from io import BytesIO
from zipfile import ZipFile
from hashlib import sha256
from importlib.resources import files
import json
from pathlib import Path
import sys
import zlib

from skeleton.app import creator_bundle as bundle, creator_design as design, creator_desktop as ui
from skeleton.jeeves.native_fabric.laptop_ops.strict_json import decode

MODE = "Game Room"
MAX_PROJECTS = bundle.MAX_PROJECTS
MAX_PAGE = bundle.MAX_PAGE
SCHEMA = "skeleton.creator.collection.v1"
FORMATS = {"Playable HTML": ".html", "Editable ZIP": ".zip", "Project list": ".json"}
_NAMES = {ui.JEEVES: "Jeeves", ui.DRAGON: "Dragon", ui.STORY: "Stories", ui.LAB: "Lab"}


def _text(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).replace("<", r"\u003c")


def _base64(raw):
    return b64encode(raw).decode("ascii")


def _packed(value):
    return _base64(gzip.compress(_text(value).encode(), mtime=0))


def _template():
    shell = files("skeleton.app").joinpath("collection_assets", "room.html").read_text(encoding="utf-8")
    script = files("skeleton.app").joinpath("collection_assets", "room.js").read_text(encoding="utf-8")
    if not shell.endswith("<script>\n") or script.count("@SHELL@") != 1 or "</script" in script.lower():
        raise ValueError("invalid Game Room template")
    return shell, script.replace("@SHELL@", _base64(shell.encode()))


def _digest(items, template, title):
    # The final Dragon project is materialized only after the plan has been accepted.
    records = [(p.mode, p.plan, p.digest, p.activities, fields) for p, fields in items]
    return sha256(_text([SCHEMA, title, records, *template]).encode()).hexdigest()


def _title(value):
    if (type(value) is not str or not value.isprintable() or not 1 <= len(value) <= 54
            or not value.strip() or value.strip() != value):
        raise ValueError("choose a name of 1 to 54 printable characters")
    return value


def _inputs(path, remaining):
    # Read each input once. Import only inert fields, never a project's HTML,
    # paths, previous approval state or the code inside a nested project.
    expected = None
    if path.suffix.lower() == ".zip":
        raw = design._read(path, ".zip", bundle.MAX_BUNDLE)
        if len(raw) <= ui.MAX_ZIP:
            try:
                mode, fields, _, moves = design._rebuild(raw)
            except ValueError:
                pass
            else:
                return None, [(mode, fields, moves)]
        data, expected = bundle.read_list(raw)
    else:
        data = design._read(path, ".json", bundle.MAX_LIST)
    doc = decode(data, maximum=bundle.MAX_LIST)
    if expected is None and (type(doc) is not dict or doc.get("schema") != SCHEMA):
        return None, [design.decode_project(data)]
    if (type(doc) is not dict or set(doc) != {"schema", "title", "projects"}
            or doc["schema"] != SCHEMA or type(doc["projects"]) is not list
            or not 1 <= len(doc["projects"]) <= remaining):
        raise ValueError("invalid project list")
    title = _title(doc["title"])
    inputs = [_text(value).encode() for value in doc["projects"]]
    if expected is not None and inputs != expected:
        raise ValueError("project list differs from the individual inputs")
    return title, [design.decode_project(raw) for raw in inputs]


def preview(paths: tuple[Path, ...], *, authorized: bool, title: str | None = None) -> ui.Review:
    if authorized is not True:
        raise PermissionError("local access required")
    if not 1 <= len(paths) <= MAX_PROJECTS:
        raise ValueError("choose between 1 and 32 projects")
    seen, items, lines = set(), [], []
    selected = []
    for path in paths:
        if len(selected) >= MAX_PROJECTS:
            raise ValueError("too many projects")
        name, batch = _inputs(path, MAX_PROJECTS - len(selected))
        if title is None and len(paths) == 1:
            title = name
        selected.extend(batch)
    title = _title("My arcade" if title is None else title)
    for mode, fields, moves in selected:
        values = fields.copy()
        if mode == ui.STORY:
            values["project"] = next(row["id"] for row in ui._catalog()
                                     if row["genre"] == fields["genre"] and row["biome"] == fields["biome"])
        plan = ui.preview(mode, values, authorized=authorized, moves=moves)
        if plan.digest in seen:
            raise ValueError("duplicate collection project")
        seen.add(plan.digest)
        items.append((plan, tuple(sorted(fields.items()))))
        lines.append(f"{len(items):02}   {mode}\n{plan.summary}\nZIP SHA-256\n{plan.digest}")
    summary = (f"Game Room   /   {title}   /   {len(items)} projects\n\n"
               "Save a playable HTML library, an editable ZIP with every project, or a JSON list to rebuild later. "
               "Saved expedition runs include their move history.\n\n" + "\n\n".join(lines))
    return ui.Review(MODE, summary, _digest(items, _template(), title), activities=(MODE,),
                     collection=tuple(items), collection_title=title)


def render(plan: ui.Review, *, authorized: bool, accepted: bool, suffix=".html") -> bytes:
    if authorized is not True or accepted is not True:
        raise PermissionError("review the collection before export")
    shell, script = _template()
    if (suffix not in FORMATS.values() or plan.mode != MODE or not 1 <= len(plan.collection) <= MAX_PROJECTS
            or plan.digest != _digest(plan.collection, (shell, script), _title(plan.collection_title))):
        raise ValueError("collection plan changed")
    rows, parts, projects, sources = [], [], [], []
    total = 0
    for index, (item, original) in enumerate(plan.collection):
        if item.collection or item.remix or item.mode not in ui._HELP:
            raise ValueError("nested project")
        payload = ui._approved(item, authorized, accepted)
        fields = dict(original)
        product = _NAMES.get(item.mode, item.mode)
        title = item.summary.splitlines()[0].split("   /   ")[0][:80]
        note = " · ".join(item.summary.splitlines()[1:3]).strip(" ·")
        filters = {k: v for k, v in original if k not in ("seed", "title") and not k.startswith("control_")}
        doc = design.document(item.mode, fields)
        project = doc
        if item.mode == ui.JEEVES:
            with ZipFile(BytesIO(payload)) as archive:
                checkpoint = decode(archive.read("run.json"), maximum=design.LIMIT)
            if checkpoint["moves"]:
                project = checkpoint
        sources.append((_text(project).encode(), payload))
        if suffix == ".json":
            continue
        rows.append(dict(product=product, title=f"{index+1:02}  {title}", note=note,
                         modes=item.activities, designs=[doc], filters=filters))
        if project is not doc:
            rows[-1]["run"] = project
        pages = []
        for activity in item.activities:
            content = ui._standalone(item.mode, payload, activity)
            if len(content) > ui.MAX_MEMBER:
                raise ValueError("activity too large")
            pages.append(_packed(content.decode("utf-8")))
        pack = dict(ids=[index], sha256=item.digest, size=len(payload), crc=zlib.crc32(payload),
                    name=f"Skeleton-{index+1:02}-{product.replace(' ', '-')}.zip")
        parts.append(_base64(payload))
        projects.append(dict(packs=[pack], pages=pages))
        total += len(parts[-1]) + sum(map(len, pages))
        if total > MAX_PAGE:
            raise ValueError("collection too large")
    doc = dict(schema=SCHEMA, title=plan.collection_title,
               projects=[json.loads(raw) for raw, _ in sources])
    project_list = _text(doc).encode()
    if len(project_list) > bundle.MAX_LIST:
        raise ValueError("project list too large")
    if suffix == ".json":
        return project_list
    variables = (f"const inventory={_text(_packed(rows))},parts64={_text(parts)},"
                 f"projects={_text(projects)},roomName={_text(plan.collection_title)};\n")
    page = (shell + variables + script + "</script></body></html>\n").encode()
    if len(page) > MAX_PAGE:
        raise ValueError("collection too large")
    return bundle.build(page, project_list, sources) if suffix == ".zip" else page


def add_parser(sub):
    command = sub.add_parser("collection", allow_abbrev=False, help="bundle reviewed local designs in one Game Room")
    command.add_argument("projects", type=Path, nargs="+", help="design, saved run, project list, bundle or unchanged workshop ZIP")
    command.add_argument("--title", help="name for the library, up to 54 characters")
    command.add_argument("--trusted-local-operator", action="store_true")
    command.add_argument("--accept-plan", help="the exact SHA-256 from the preview")
    command.add_argument("--out", type=Path, help="new .html library, .json project list or editable .zip bundle")
    command.add_argument("--json", action="store_true", dest="as_json")


def run(args):
    try:
        review = preview(tuple(args.projects), authorized=args.trusted_local_operator, title=getattr(args, "title", None))
        if (args.out is not None and args.accept_plan != review.digest
                or args.out is None and args.accept_plan is not None):
            raise PermissionError("matching plan and destination required")
        report = dict(plan_sha256=review.digest, projects=len(review.collection), summary=review.summary)
        if args.out is not None:
            ui.deliver(review, args.out, authorized=args.trusted_local_operator, accepted=True)
            report["file_sha256"] = sha256(args.out.read_bytes()).hexdigest()
        if args.as_json:
            print(json.dumps(report))
        else:
            print(review.summary)
            print("Plan SHA-256", review.digest)
            if args.out is None:
                print("After review, repeat with --accept-plan", review.digest, "--out NEW.html")
            else:
                print("Saved. File SHA-256", report["file_sha256"])
        return 0
    except FileExistsError:
        message = "Destination exists. Choose a new filename."
    except PermissionError:
        message = "Confirm --trusted-local-operator. Export needs --out and the matching --accept-plan."
    except (ValueError, OSError, RuntimeError, KeyError, TypeError, ImportError):
        message = "Choose 1–32 distinct projects, a valid collection name and a new HTML, JSON or ZIP file."
    print(message, file=sys.stderr)
    return 2
