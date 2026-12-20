"""Social ingest — extract pointers from a stimulus, file as citation atoms.

Robots/throttle law: default path is regex-only. No GET. Bodies stay
on the far side of the URL.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List

from skeleton.research.social.archivex import parse_arxiv, parse_x_status, pointer
from skeleton.research.social.cdx import probe
from skeleton.research.social.sources import SOTA_POINTERS, classify

_URL_RE = re.compile(r"https?://[^\s)>\]]+", re.I)
_TRAILING_URL_PUNCTUATION = ".,;:!?"


def extract_urls(text: str) -> List[str]:
    return [u.rstrip(_TRAILING_URL_PUNCTUATION) for u in _URL_RE.findall(text or "")]


# Extra review suggestions are limited to the five GB-46 source houses.
# A legacy classification by substring alone cannot admit a reference.
_REVIEW_HOUSES = {
    "arxiv": ("arxiv", ("arxiv.org",), "check-version"),
    "github-oss": ("github", ("github.com",), "check-license"),
    "x-status": ("x", ("x.com", "twitter.com"), "check-original"),
    "xarchive": ("xarchive", ("xarchive.net",), "check-capture"),
    "wayback": ("archive", ("web.archive.org",), "check-capture"),
}


def _review_queue(urls: list[str], cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Prefer one handle from each house before repeated sources, in input order."""
    from hashlib import sha256
    from urllib.parse import urlsplit
    from skeleton.cue.gb46.conductor import reference_cue

    groups: dict[str, list[tuple[int, str, str]]] = {}
    seen = set()
    # Only already classified explicit URL slots are eligible. Archive redirects
    # and bare IDs inferred by a text search cannot add a source here.
    for index, url in enumerate(urls[:32]):
        profile = _REVIEW_HOUSES.get(cards[index].get("source_id"))
        if profile is None or len(url) > 2048 or "\\" in url or not url.isascii():
            continue
        house, hosts, action = profile
        try:
            parts = urlsplit(url)
            host = (parts.hostname or "").removeprefix("www.")
            if (host not in hosts or parts.username is not None or parts.port is not None
                    or parts.scheme not in ("http", "https")):
                continue
        except ValueError:
            continue
        # The old pointer parser also recognizes identifiers nested in
        # other links. Never present such a rewritten target for review.
        if house not in {"x", "arxiv"} and cards[index].get("kind") != "url":
            continue
        path = parts.path.rstrip("/")
        if house == "arxiv":
            match = re.fullmatch(r"/(?:abs|pdf|html)/([0-9]{4}\.[0-9]{4,5}(?:v[0-9]+)?)(?:\.pdf)?", path)
            if not match:
                continue
            path = match[1]
        elif house == "x":
            match = re.fullmatch(r"/[A-Za-z0-9_]{1,15}/status/([0-9]{1,24})", path)
            if not match:
                continue
            path = match[1]
        elif house == "github":
            if not re.fullmatch(r"/[A-Za-z0-9-]+/[A-Za-z0-9_.-]+(?:/.*)?", path):
                continue
            path = "/".join(path.lower().split("/")[:3]).removesuffix(".git")
        elif not path:
            continue
        digest = sha256((house + "\0" + path).encode("ascii")).hexdigest()
        if digest in seen:
            continue
        seen.add(digest)
        groups.setdefault(house, []).append((index, digest, action))
    queue = []
    for slot in range(5):
        for house, rows in groups.items():
            if slot < len(rows):
                index, digest, action = rows[slot]
                queue.append({"card_index": index, "action": action, "cue": reference_cue(house, digest)})
                if len(queue) == 5:
                    return queue
    return queue


def ingest(stimulus: str, *, live: bool = False) -> Dict[str, Any]:
    urls = extract_urls(stimulus)
    cards: List[Dict[str, Any]] = []
    houses: List[str] = []
    source_ids: List[str] = []
    for u in urls:
        card = pointer(u)
        src = classify(u)
        if src:
            card["source_id"] = src["id"]
            card["house"] = src["house"]
            source_ids.append(str(src["id"]))
            houses.append(str(src["house"]))
        cards.append(card)
    xs = parse_x_status(stimulus)
    if xs and not any(c.get("kind") == "x-status" for c in cards):
        cards.append({**xs, "source_id": "x-status", "house": "X"})
        source_ids.append("x-status")
        houses.append("X")
    ax = parse_arxiv(stimulus)
    if ax and not any(c.get("kind") == "arxiv" for c in cards):
        cards.append({**ax, "source_id": "arxiv", "house": "arXiv"})
        source_ids.append("arxiv")
        houses.append("arXiv")
    probes: List[Dict[str, Any]] = []
    if live:
        for card in cards[:2]:
            target = str(card.get("url") or "")
            if target.startswith("http"):
                probes.append(probe(target, live=True))
    return {
        "kind": "social-ingest",
        "urls": urls,
        "cards": cards,
        "review_queue": _review_queue(urls, cards),
        "houses": sorted(set(houses)),
        "source_ids": sorted(set(source_ids)),
        "x_posts": sum(1 for c in cards if c.get("kind") == "x-status"),
        "papers": sum(1 for c in cards if c.get("kind") == "arxiv"),
        "archives": sum(1 for c in cards if "xarchive" in c or c.get("kind") == "url"),
        "cdx": probes,
        "stored_prose": 0,
    }


def seed_sota() -> List[Dict[str, str]]:
    return [dict(p) for p in SOTA_POINTERS]
