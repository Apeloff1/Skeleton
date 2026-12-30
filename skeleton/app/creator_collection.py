"""Review an ordered set of local projects and export a standalone Game Room."""
from __future__ import annotations

from base64 import b64encode
import gzip
from hashlib import sha256
from importlib.resources import files
import json
from pathlib import Path
import sys
import zlib

from skeleton.app import creator_design as design, creator_desktop as ui

MODE = "Game Room"
MAX_PROJECTS = 32
MAX_PAGE = 32 * 1024 * 1024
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


def _digest(items, template):
    # The final Dragon project is materialized only after the plan has been accepted.
    records = [(p.mode, p.plan, p.digest, p.activities, fields) for p, fields in items]
    return sha256(_text([records, *template]).encode()).hexdigest()


def preview(paths: tuple[Path, ...], *, authorized: bool) -> ui.Review:
    if authorized is not True:
        raise PermissionError("local access required")
    if not 1 <= len(paths) <= MAX_PROJECTS:
        raise ValueError("choose between 1 and 32 projects")
    seen, items, lines = set(), [], []
    for path in paths:
        mode, fields, moves = design.load_project(path)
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
    summary = (f"Game Room   /   {len(items)} projects\n\n"
               "Save one offline HTML library. Pin, reorder and re-export selections inside the library. "
               "Saved expedition runs include their move history.\n\n" + "\n\n".join(lines))
    return ui.Review(MODE, summary, _digest(items, _template()), activities=(MODE,), collection=tuple(items))


def render(plan: ui.Review, *, authorized: bool, accepted: bool) -> bytes:
    if authorized is not True or accepted is not True:
        raise PermissionError("review the collection before export")
    shell, script = _template()
    if (plan.mode != MODE or not 1 <= len(plan.collection) <= MAX_PROJECTS
            or plan.digest != _digest(plan.collection, (shell, script))):
        raise ValueError("collection plan changed")
    rows, parts, projects = [], [], []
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
        rows.append(dict(product=product, title=f"{index+1:02}  {title}", note=note,
                         modes=item.activities, designs=[doc], filters=filters))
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
    variables = (f"const inventory={_text(_packed(rows))},parts64={_text(parts)},"
                 f"projects={_text(projects)},roomName=\"My arcade\";\n")
    page = (shell + variables + script + "</script></body></html>\n").encode()
    if len(page) > MAX_PAGE:
        raise ValueError("collection too large")
    return page


def add_parser(sub):
    command = sub.add_parser("collection", allow_abbrev=False, help="bundle reviewed local designs in one Game Room")
    command.add_argument("projects", type=Path, nargs="+", help="design, saved run or unchanged workshop ZIP")
    command.add_argument("--trusted-local-operator", action="store_true")
    command.add_argument("--accept-plan", help="the exact SHA-256 from the preview")
    command.add_argument("--out", type=Path, help="new HTML file")
    command.add_argument("--json", action="store_true", dest="as_json")


def run(args):
    try:
        review = preview(tuple(args.projects), authorized=args.trusted_local_operator)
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
        message = "Choose 1–32 distinct local designs, runs or unchanged workshop ZIPs and a new HTML file."
    print(message, file=sys.stderr)
    return 2
