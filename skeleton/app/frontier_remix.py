"""Self-contained Frontier campaign editor for a reviewed map and sprite project."""
from __future__ import annotations

from base64 import b64encode
from hashlib import sha256
from io import BytesIO
import json
from importlib.resources import files
from zipfile import ZipFile

from . import creator_design, frontier_player, frontier_workshop
from .creator_workshops import FRONTIER, SPRITE


def _asset(name: str) -> str:
    """Use literal resource paths that work in the wheel and the frozen application."""
    if name == "editor.js":
        return files("skeleton.app").joinpath("remix_assets", "editor.js").read_text(encoding="utf-8")
    if name == "hero.js":
        return files("skeleton.app").joinpath("remix_assets", "hero.js").read_text(encoding="utf-8")
    if name == "remix-export.js":
        return files("skeleton.app").joinpath("remix_assets", "remix-export.js").read_text(encoding="utf-8")
    if name == "editor.css":
        return files("skeleton.app").joinpath("remix_assets", "editor.css").read_text(encoding="utf-8")
    if name == "editor.html":
        return files("skeleton.app").joinpath("remix_assets", "editor.html").read_text(encoding="utf-8")
    if name == "remix.gd":
        return files("skeleton.app").joinpath("remix_assets", "remix.gd").read_text(encoding="utf-8")
    raise ValueError("unknown editor resource")


def editor(campaign: bytes, sprite: bytes) -> bytes:
    """Rebuild both projects before opening any data. Only installed templates run."""
    creator_design.replay(campaign, expected=FRONTIER)
    _, fields, page = creator_design.replay(sprite, expected=SPRITE)
    with ZipFile(BytesIO(campaign)) as archive:
        game = json.loads(archive.read("campaign.json"))

    # Decode only the JSON literal from the regenerated Sprite player. Use the
    # same two palette names, animation timing and rectangles as its inspector.
    _, marker, text = page.decode("utf-8").partition("const data=")
    if not marker:
        raise ValueError("missing sprite player data")
    art, _ = json.JSONDecoder().raw_decode(text)
    # Scripts stay static as the player receives a new design. Both script
    # hashes must pass the editor policy inherited by sandboxed iframe previews.
    player = ('const remixData = JSON.parse(document.getElementById("remixData").textContent);\n'
              + frontier_player.SCRIPT.replace("@DATA@", "remixData.game") + _asset("hero.js"))
    page_template = frontier_player.PAGE.replace(
        "<script>@SCRIPT@", '<script type="application/json" id="remixData">@DATA@</script><script>@SCRIPT@'
    )
    assets = {
        "game": game,
        "template": sha256(campaign).hexdigest(),
        "fields": fields,
        "art": {name: art[name] for name in ("title", "frames", "animations", "skins")},
        "palettes": frontier_workshop._PALETTES,
        "reserve": frontier_workshop._RESERVE[game["settings"]["difficulty"]],
        "templates": {
            "page": page_template, "script": player,
            "project": frontier_player.PROJECT, "scene": frontier_player.SCENE,
            "guide": frontier_workshop._GUIDE, "gd": _asset("remix.gd"),
        },
    }
    # Keep template markup and campaign strings inside a single data argument.
    data = json.dumps(assets, separators=(",", ":"), allow_nan=False).replace("<", r"\u003c")
    script = "\n".join((_asset("remix-export.js"), _asset("editor.js"), f"installRemix({data});"))
    if "</script" in script.lower():
        raise ValueError("invalid installed editor script")

    def pin(code: str) -> str:
        return b64encode(sha256(code.encode("utf-8")).digest()).decode("ascii")

    document = (_asset("editor.html").replace("@EDITOR_HASH@", pin(script))
                .replace("@PLAYER_HASH@", pin(player)).replace("@STYLE@", _asset("editor.css"))
                .replace("@SCRIPT@", script))
    return document.encode("utf-8")
