"""Account for a pinned review cohort without promoting tests, tools or mirrors."""
from __future__ import annotations

from collections import Counter, defaultdict, deque
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import re

from .runtime_trace import _python_imports, _python_target, _roles

_LIMIT = 64 * 1024 * 1024
_OBJECT = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")


def _bounded(path, limit):
    if not path.is_file() or not 0 < path.stat().st_size <= limit:
        raise ValueError("missing or oversized review input")
    with path.open("rb") as src:
        data = src.read(limit + 1)
    if len(data) > limit:
        raise ValueError("review input too large")
    return data


def baseline(directory, schema):
    """Require an intact review file. The caller supplies a trusted prior manifest."""
    folder = Path(directory)
    meta = json.loads(_bounded(folder / "manifest.json", 8 * 1024 * 1024))
    if (meta["schema"] != schema or not _OBJECT.fullmatch(meta["source_commit"])
            or meta["coverage"] != "complete"):
        raise ValueError("invalid review manifest")
    expected = meta["artifacts"]["review.jsonl"]
    # An empty review is valid if and only if the manifest describes zero rows.
    path = folder / "review.jsonl"
    raw = b"" if path.is_file() and path.stat().st_size == 0 else _bounded(path, _LIMIT)
    if expected["size"] != len(raw) or expected["sha256"] != sha256(raw).hexdigest():
        raise ValueError("stale baseline review")
    old = {}
    for line in raw.splitlines():
        item = json.loads(line)
        name = item["path"]
        if (not name or name in old or name.startswith("/") or "\\" in name or "\x00" in name
                or PurePosixPath(name).as_posix() != name or {"", ".", ".."}.intersection(name.split("/"))
                or not _OBJECT.fullmatch(item["oid"]) or len(item["oid"]) != len(meta["source_commit"])):
            raise ValueError("invalid or duplicate baseline row")
        old[name] = item["oid"]
    if len(old) != meta["review"]["paths"]:
        raise ValueError("incomplete review cohort")
    return meta["source_commit"], old


def supporting_imports(records, read, pending, max_bytes):
    """Report direct test/tool references only. Never mutate the application graph."""
    paths = set(records)
    refs = defaultdict(lambda: defaultdict(list))
    skipped = {}
    batch = []
    size = 0

    def scan():
        for path, data in read(batch).items():
            role = _roles(path, str(records[path]["mode"]))
            try:
                targets = {_python_target(name, path, paths)
                           for name, edge in _python_imports(path, data) if edge != "package-resource"}
            except (SyntaxError, UnicodeError, ValueError, RecursionError):
                skipped[path] = "unparsed"
                continue
            for target in targets & pending:
                refs[target][role].append(path)

    for name, row in records.items():
        if not name.endswith(".py") or _roles(name, str(row["mode"])) not in {"test", "tooling"}:
            continue
        length = int(row["size"])
        if length > max_bytes:
            skipped[name] = "oversized"
            continue
        if batch and (size + length > 16 * 1024 * 1024 or len(batch) >= 512):
            scan()
            batch = []
            size = 0
        batch.append(name)
        size += length
    if batch:
        scan()
    return refs, skipped


def work_groups(review):
    """Find source SCCs, including cycles with no ordinary root. Assign shared
    dependencies once to a nearest root, keeping every caller in review.jsonl.
    """
    graph = {p: row["dependencies"] for p, row in review.items() if "dependencies" in row}
    seen, order = set(), []
    for path in graph:
        stack = [(path, False)]
        while stack:
            node, closing = stack.pop()
            if closing:
                order.append(node)
            elif node not in seen:
                seen.add(node)
                stack.append((node, True))
                stack.extend((p, False) for p in graph[node] if p not in seen)
    assigned, roots = set(), []
    for path in reversed(order):
        if path in assigned:
            continue
        pending, members = [path], set()
        incoming = False
        while pending:
            node = pending.pop()
            if node in assigned:
                incoming = True
            elif node not in members:
                members.add(node)
                pending.extend(review[node]["callers"])
        assigned.update(members)
        if not incoming:
            roots.append(min(members))
    group = {p: p for p in sorted(roots)}
    queue = deque(group)
    while queue:
        node = queue.popleft()
        for child in graph[node]:
            if child not in group:
                group[child] = group[node]
                queue.append(child)
    if group.keys() != graph.keys():
        raise ValueError("incomplete review graph")
    return group


def _action(row, path, group, refs):
    kind = row["kind"]
    if kind == "mirror":
        return "follow-original" if row["status"] == "pinned-source-untraced" else "repair-mirror"
    if kind == "facade":
        return ("verify-compatibility" if row["facade"]["status"] == "owner-linked"
                else "repair-facade-owner")
    if kind == "unsupported-source":
        return "verify-native-or-external"
    if kind not in ("root", "isolated", "dependency"):
        return "repair-trace"
    if group[path] != path:
        return "verify-dependency"
    if row.get("main_candidate"):
        return "check-operator-entry"
    if refs.get("tooling"):
        return "check-tool-boundary"
    if refs.get("test"):
        return "connect-tested-surface"
    return "find-owner-and-caller"


def reconcile(trace, previous, refs):
    """Keep missing, changed-role and new paths visible, including mirror failures."""
    review = trace.review
    groups = work_groups(review)
    for path, row in review.items():
        if row["kind"] == "mirror" and row["status"] == "pinned-source-untraced" and row["source"] in review:
            groups[path] = groups.get(row["source"], row["source"])
        groups.setdefault(path, path)
    counts = Counter(groups.values())
    for path in sorted(previous.keys() | review.keys()):
        old = previous.get(path)
        entry = {"path": path, "baseline_oid": old, "references": refs.get(path, {})}
        if path in review:
            row = review[path]
            entry.update(action=_action(row, path, groups, entry["references"]), blocked=True,
                         kind=row["kind"], group=groups[path], group_paths=counts[groups[path]])
        else:
            source = trace.implementation(path)
            if source:
                entry.update(action="confirm-in-use" if source == path else "confirm-pinned-copy",
                             implementation=source, blocked=False, route=trace.explain(source)["direct_route"])
            else:
                entry.update(action="investigate-removal-or-reclassification", blocked=True)
        yield entry
