"""Offline project creator for Jeeves, original Dragon games and studio stories."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import io
from pathlib import Path
from queue import Empty, Queue
import secrets
import tempfile
from threading import Thread
from types import SimpleNamespace
from zipfile import ZipFile

from skeleton.app import jeeves_studio_tools as expedition
from skeleton.app.creator_workshops import (
    ACTIVITIES, ARCADE, DELVE, FRONTIER, MESH, QUEST, SKY, SPRITE, TIDES, workshop,
)

JEEVES = "Jeeves Expedition"
DRAGON = "Dragon Original"
STORY = "Studio Story"
LAB = "Mechanic Lab"
_STORY_PAGES = {
    "Story": "story.html", "Walk the world": "walk.html", "Rehearse scenes": "rehearsal.html",
    "Route challenge": "campaign.html", "Route guide": "routes.html", "Maze": "maze.html",
}
MAX_ZIP = 512 * 1024
MAX_MEMBER = 1024 * 1024


@dataclass(frozen=True)
class Review:
    mode: str
    summary: str
    digest: str
    payload: bytes | None = None
    dragon_options: tuple = ()
    plan: str = ""
    activities: tuple[str, ...] = ("Game",)
    remix: tuple[bytes, bytes] | None = None
    collection: tuple = ()
    collection_title: str = ""

    @property
    def html(self):
        return self.remix is not None or bool(self.collection)


def _number(fields, name, low, high):
    raw = fields[name]
    if not raw.isascii() or not raw.isdigit() or len(raw) > 10 or not low <= int(raw) <= high:
        raise ValueError("number outside supported range")
    return int(raw)


def _dragon(options, *, authorized, target=None, plan=None):
    from skeleton.app.dragon_tools import _build

    # No database, feedback files or authority flags are taken from the form.
    return _build(SimpleNamespace(
        **dict(options), trusted_local_operator=authorized, original=True,
        database=None, owner=None, query=None, feedback=None, out=target, accept_plan=plan,
    ))


def preview(mode: str, fields: dict, *, authorized: bool, moves: str = "") -> Review:
    """Create a local preview. Dragon approval belongs to a later, explicit step."""
    if authorized is not True:
        raise PermissionError("local operator acknowledgement required")
    if moves and mode != JEEVES:
        raise ValueError("only expeditions accept saved runs")
    if mode == DRAGON:
        options = dict(title=fields["title"], genre=fields["genre"], theme=fields["theme"],
                       seed=_number(fields, "seed", 0, 2**32-1),
                       pickups=_number(fields, "pickups", 0, 40),
                       enemies=_number(fields, "enemies", 0, 12),
                       rooms=_number(fields, "rooms", 2, 20) if fields["genre"] == "exploration" else None)
        if (options["genre"] not in ("platformer", "action", "exploration")
                or options["theme"] not in ("fantasy", "cyber", "desert", "ice", "forest", "space")):
            raise ValueError("invalid template")
        if fields.get("level_map"):
            path = Path(fields["level_map"])
            if (not path.is_absolute() or str(path).startswith(("\\\\", "//"))
                    or path.suffix.lower() != ".json" or ".." in path.parts):
                raise ValueError("choose a local map")
            options["level_map"] = path
        request = tuple(options.items())
        result = _dragon(request, authorized=authorized)
        rooms = f"   /   {result['rooms']} rooms" if result["rooms"] else ""
        summary = (
            f"{result['title']}\n{result['genre'].title()}   /   {result['theme'].title()}{rooms}\n"
            f"Seed {result['seed']}   /   {result['pickups']} pickups   /   {result['enemies']} enemies\n\n"
            f"{result['route_tiles']} route tiles   /   {result['estimated_seconds']} estimated seconds\n"
            + "\n".join(result["recommendations"]) + "\n\n"
            + ("Edited map verified. " if result["map"] else "")
            + "The ZIP includes the level editor, game assets and a Godot 4 project in godot/.\n\n"
            "Plan digest\n" + result["plan_digest"]
        )
        return Review(mode, summary, result["archive_sha256"], dragon_options=request, plan=result["plan_digest"],
                      activities=("Game", "Level editor"))
    activities = ("Game",)
    if mode in ACTIVITIES:
        payload, summary = workshop(mode).build(fields)
        if not isinstance(payload, bytes) or not 0 < len(payload) <= MAX_ZIP:
            raise ValueError("invalid workshop archive")
        activities = (ACTIVITIES[mode],)
    elif mode == LAB:
        from skeleton.app.creator_mechanics import build

        payload, summary = build(fields)
        activities = ("Field challenge",)
    elif mode == JEEVES:
        from skeleton.app import jeeves_expedition_run

        contract = fields.get("contract", "classic")
        game = jeeves_expedition_run.from_fields({"contract": contract, **fields})
        settings = game["settings"]
        receipt = jeeves_expedition_run.verify(game, moves)
        payload = expedition._archive(game, native=True, moves=moves)
        route_moves = sum(len(room["route"]) for room in game["rooms"])
        summary = (
            f"Signal Deep   /   {settings['difficulty'].title()}   /   {settings['kit'].title()}\n"
            f"{game['width']} x {game['height']}   /   Seed {settings['seed']}   /   Signal {game['optical']:.0%}\n\n"
            f"Safe route replayed in {route_moves} moves\n{game['replay']['salvage']} salvage points\n\n"
            + "\n".join(f"{i:02}   {room['name']}   /   {room['turns']} moves   /   {len(room['loot'])} loot"
                        for i, room in enumerate(game["rooms"], 1))
            + f"\n\n{contract.replace('_', ' ').title()} contract"
            + "".join(f"\n{i:02}   {r['contract']['goal']}  +{r['contract']['bonus']} pts"
                      for i, r in enumerate(game["rooms"], 1) if "contract" in r)
            + "\n\nCollect the rune and reach the exit. Use arrows or WASD. Trail reveals a safe route."
        )
        summary += "\nSave a run to continue in the browser, desktop or Godot 4."
        if moves:
            summary = (
                f"Replayed {receipt['moves']} moves   /   Room {receipt['room']}   /   {receipt['score']} points\n"
                f"{receipt['hp']} HP   /   {receipt['remaining']} moves left   /   "
                f"{receipt['ending'] or 'In progress'}\n"
                f"Visited {', '.join(receipt['locations'])}\n\n" + summary
            )
    elif mode == STORY:
        from skeleton.app.story_tools import _build

        payload, result = _build(fields["project"], campaign=fields["campaign"] == "Include",
                                 maze=fields["maze"] == "Include", authorized=authorized)
        activities = tuple(name for name, page in _STORY_PAGES.items() if page in result["files"])
        summary = (
            f"{result['title']}\n{result['project_id']}\n\n"
            f"{result['stages']} story stages   /   {result['walk_moves']} replayed steps\n\n"
            f"Select an activity to play, explore or edit scene timing.\n\n"
            "Included files\n" + "\n".join(sorted(result["files"]))
        )
    else:
        raise ValueError("unknown project")
    return Review(mode, summary, hashlib.sha256(payload).hexdigest(), payload, activities=activities)


def preview_remix(fields: dict, hero: dict, *, authorized: bool) -> Review:
    """Pin the two source projects and the exact self-contained editor shown for review."""
    if authorized is not True:
        raise PermissionError("local operator acknowledgement required")
    from skeleton.app.frontier_remix import editor

    campaign = preview(FRONTIER, fields, authorized=authorized)
    sprite = preview(SPRITE, hero, authorized=authorized)
    sources = (campaign.payload, sprite.payload)
    page = editor(*sources)
    if type(page) is not bytes or not 0 < len(page) <= MAX_MEMBER:
        raise ValueError("invalid campaign editor")
    summary = (
        campaign.summary.split("\n\n", 1)[0] + "\n\n"
        + sprite.summary.split("\n\n", 1)[0] + "\n\n"
        "Edit six charts, paint terrain and place landmarks. Save the remix JSON to continue later. "
        "Check all routes and export your browser game and Godot project from inside the editor."
    )
    return Review(FRONTIER, summary, hashlib.sha256(page).hexdigest(), page,
                  activities=("Campaign editor",), remix=sources)


def _approved(review, authorized, accepted):
    if authorized is not True or accepted is not True:
        raise PermissionError("review and operator acknowledgement required")
    if review.collection:
        from skeleton.app.creator_collection import render
        return render(review, authorized=authorized, accepted=accepted)
    payload = review.payload
    if review.remix is not None:
        from skeleton.app.frontier_remix import editor

        if (review.mode != FRONTIER or not payload or len(payload) > MAX_MEMBER
                or hashlib.sha256(payload).hexdigest() != review.digest or editor(*review.remix) != payload):
            raise ValueError("reviewed editor changed")
        return payload
    if review.mode == DRAGON:
        with tempfile.TemporaryDirectory(prefix="skeleton-review-") as folder:
            target = Path(folder) / "project.zip"
            _dragon(review.dragon_options, authorized=authorized, target=target, plan=review.plan)
            with target.open("rb") as stream:
                payload = stream.read(MAX_ZIP + 1)
    if not payload or len(payload) > MAX_ZIP or hashlib.sha256(payload).hexdigest() != review.digest:
        raise ValueError("reviewed archive changed")
    return payload


def _standalone(mode, payload, activity=None):
    """Only read fixed, bounded members of a freshly built, digest-checked archive."""
    if mode in ACTIVITIES:
        if activity is not None and activity != ACTIVITIES[mode]:
            raise ValueError("unknown workshop activity")
        return workshop(mode).standalone(payload)
    with ZipFile(io.BytesIO(payload)) as bundle:
        def read(name):
            info = bundle.getinfo(name)
            if not 0 < info.file_size <= MAX_MEMBER:
                raise ValueError("invalid game asset size")
            with bundle.open(info) as stream:
                data = stream.read(MAX_MEMBER + 1)
            if len(data) != info.file_size:
                raise ValueError("invalid game asset")
            return data

        if mode == STORY:
            if activity is not None and activity not in _STORY_PAGES:
                raise ValueError("unknown story activity")
            content = read(_STORY_PAGES[activity or "Story"])
            # An isolated rehearsal has no adjacent story index.
            return content.replace('<a href="index.html">← Story activities</a>'.encode(), b"")
        if mode == LAB:
            from skeleton.app.creator_mechanics import challenge_page
            from skeleton.forge.mechanic_game import CHALLENGE_PATH

            return challenge_page(read(CHALLENGE_PATH))
        if mode == JEEVES:
            return read("index.html")
        if mode != DRAGON:
            raise ValueError("unknown project")
        if activity == "Level editor":
            return read("studio.html")
        from skeleton.ai.webcrawler.game_scale_integration import standalone_game_html

        files = [f"assets/{name}.svg" for name in ("hero", "enemy", "collectible", "portal")]
        files += [f"assets/{name}.wav" for name in ("pickup", "hit", "jump", "win", "dash")]
        html = read("index.html").decode("utf-8")
        html = html.replace('<p><a href="studio.html" style="color:#86d4ff">Open Level Editor</a></p>', "")
        return standalone_game_html(html, tuple((name, read(name)) for name in files)).encode()


def deliver(review: Review, target: Path | None, *, authorized: bool, accepted: bool,
            activity: str | None = None) -> Path:
    from skeleton.app.mechanic_build import publish_archive

    if activity is not None and (activity not in review.activities or target is not None):
        raise ValueError("activity unavailable")
    if review.collection and target is not None:
        from skeleton.app.creator_collection import render
        from skeleton.app.creator_design import _local
        from skeleton.app.mechanic_build import _publish_bytes

        suffix = target.suffix.lower()
        _local(target, suffix)
        data = render(review, authorized=authorized, accepted=accepted, suffix=suffix)
        _publish_bytes(target, data)
        return target
    payload = _approved(review, authorized, accepted)
    if target is not None:
        if str(target).startswith(("\\\\", "//")):
            raise ValueError("choose a local folder")
        if review.html:
            from skeleton.app.mechanic_build import _publish_bytes

            if target.suffix.lower() != ".html" or ".." in target.parts or ":" in target.name:
                raise ValueError("choose a new HTML file")
            _publish_bytes(target, payload)
        else:
            publish_archive(target, payload)
        return target
    data = payload if review.html else _standalone(review.mode, payload, activity)
    # Keep this one page available to reload after closing the builder. Never
    # launch a selected destination, even if it contains a previous game.
    directory = Path(tempfile.mkdtemp(prefix="skeleton-play-")).absolute()
    if str(directory).startswith(("\\\\", "//")):
        raise ValueError("choose local temporary storage")
    page = directory / "index.html"
    with page.open("xb") as stream:
        stream.write(data)
    return page


def _catalog():
    from skeleton.ai.game_builder.studio_ecosystem_catalog import list_blueprints

    return list_blueprints()


def _fields(mode, catalog):
    if mode in ACTIVITIES:
        return workshop(mode).options()
    if mode == JEEVES:
        return [
            ("era", "Era", tuple(expedition.ERAS), "crystal"),
            ("kit", "Starting kit", tuple(expedition.KITS), "runner"),
            ("difficulty", "Difficulty", expedition.DIFFICULTIES, "normal"),
            ("contract", "Contract", expedition.CONTRACTS, "classic"),
            ("size", "Map size", tuple(expedition.SIZES), "standard"),
            ("rooms", "Rooms", (1, 10), "5"),
            ("signal", "Signal", (80, 100), "90"),
            ("seed", "Seed", None, "84"),
        ]
    if mode == DRAGON:
        return [
            ("title", "Game title", None, "Dragon Paths"),
            ("genre", "Genre", ("platformer", "action", "exploration"), "platformer"),
            ("theme", "Theme", ("fantasy", "cyber", "desert", "ice", "forest", "space"), "fantasy"),
            ("rooms", "Rooms", (2, 20), "8"),
            ("pickups", "Pickups", (0, 40), "8"),
            ("enemies", "Enemies", (0, 12), "3"),
            ("seed", "Seed", None, "1"),
            ("level_map", "Edited map", None, ""),
        ]
    if mode == LAB:
        from skeleton.app.creator_mechanics import options

        return [("family", "Rule family", tuple(row["key"] for row in catalog), catalog[0]["key"]),
                *options(catalog[0], "platformer")]
    if mode != STORY:
        raise ValueError("unknown project type")
    genres = sorted({r["genre"] for r in catalog})
    biomes = sorted({r["biome"] for r in catalog})
    return [
        ("genre", "Genre", genres, catalog[0]["genre"]),
        ("biome", "Biome", biomes, catalog[0]["biome"]),
        ("campaign", "Route challenge", ("Include", "Skip"), "Skip"),
        ("maze", "Maze", ("Include", "Skip"), "Skip"),
    ]


_HELP = {
    JEEVES: (
        "Signal Deep\n\nBuild a turn-based extraction game. Collect the rune and reach the exit. "
        "Each room has a verified safe route and optional loot.\n\n"
        "Guard reduces damage. Runner gains time and loot. Seer raises signal for rift rewards.\n\n"
        "Open design accepts saved runs as well as settings. The ZIP includes both the browser and "
        "Godot 4 players. Use a seed from 0 to 2147483647 to reproduce your map."
    ),
    DRAGON: (
        "Original Canvas game\n\nDesign a platformer, action level or connected exploration world. "
        "Rooms apply to exploration only.\n\nChoose a plain title of up to 64 characters "
        "and a seed from 0 to 4294967295.\n\nThe ZIP includes an editable level and local playtest tools. "
        "Open Level editor to paint tiles, export a map, then choose it here to rebuild."
    ),
    STORY: (
        "Interactive story\n\nChoose a genre and biome to explore the installed collection. "
        "Preview checks the authored stages and replays a walk through the world.\n\n"
        "Play opens the branching story. The ZIP also includes the walkable world, scene timing editor, transcripts "
        "and any compatible route challenge or maze you add."
    ),
    LAB: (
        "Jeeves rule experiments\n\nChoose a family, variant and game style. "
        "Tune the controls to compare your result with the default readings.\n\n"
        "Preview creates an editable Godot 4 project. Try its field challenge "
        "in your browser or save the ZIP to play the full game."
    ),
    SPRITE: (
        "Sprite animator\n\nChoose a character, equipment and palette. Preview its movement "
        "and compare frames before exporting the animation assets and Godot project."
    ),
    MESH: (
        "3D prop designer\n\nChoose a shape and finish. Inspect the generated model "
        "from different angles, then export the project and its assets."
    ),
    FRONTIER: (
        "Frontier campaign\n\nCombine a quest with a terrain generator. Change the seed "
        "to explore new routes. Play locally or export the Godot project.\n\n"
        "Set up a character on Sprites. Back here, Preview remix combines that character "
        "with your campaign in a portable map editor."
    ),
    DELVE: (
        "Delve\n\nBuild a dungeon and play it in your browser or Godot 4. "
        "Change the seed to create a different map using the same settings."
    ),
    QUEST: (
        "Lanternwake\n\nDesign a branching conversation adventure. Set a role, cargo and objective, "
        "then explore how your choices affect the journey."
    ),
    ARCADE: (
        "Dragon Arcade\n\nBuild a multi-stage game. Choose a style, chapter count, progression path "
        "and starting kit. Play the campaign or edit individual stages."
    ),
    SKY: (
        "Sky Atlas\n\nBuild an archipelago, choose a promise and chart a route to one of three endings. "
        "The project also includes a free-roaming Godot expedition."
    ),
    TIDES: (
        "Tides\n\nDesign a sailing course. Set the coastline, weather, light, hull and difficulty. "
        "Sail between the markers and bring the rescue crew home."
    ),
}


class Creator:
    """Tk stays on its main thread. Only immutable previews can reach delivery."""

    def __init__(self, root):
        import tkinter as tk
        from tkinter import ttk, font

        self.root = root
        self.catalog = ()
        self.rules = ()
        self.drafts = {}
        self.run_moves = ""
        self.rendered = None
        self.activity = tk.StringVar(root)
        self.review = None
        self.busy = False
        self.revision = 0
        self.authorized = tk.BooleanVar(root)
        self.accepted = tk.BooleanVar(root)
        self.status = tk.StringVar(root)
        self.mode = tk.StringVar(root, JEEVES)
        self.values = {}
        self.widgets = {}
        self.tabs = []
        self.remix_button = None
        root.title("Skeleton  /  Game Creator")
        root.geometry("1000x700")
        root.minsize(835, 615)
        root.configure(bg="#101a26")
        root.columnconfigure(0, weight=1, uniform="panels")
        root.columnconfigure(1, weight=1, uniform="panels")
        root.rowconfigure(2, weight=1)
        family = font.nametofont("TkDefaultFont", root=root).actual("family")
        self._style(ttk.Style(root), family)

        top = ttk.Frame(root, style="Base.TFrame")
        top.grid(row=0, column=0, columnspan=2, sticky="ew", padx=24, pady=(16, 12))
        ttk.Label(top, text="Game Creator", style="Title.TLabel").pack(side="left")
        self.open_design = ttk.Button(top, text="Open design", command=self.load_design)
        self.open_design.pack(side="left", padx=(24, 6))
        self.save_design = ttk.Button(top, text="Save design", command=self.save_inputs)
        self.save_design.pack(side="left")
        self.collection_button = ttk.Button(top, text="Build collection", command=self.collection)
        self.collection_button.pack(side="left", padx=6)
        self.times_button = ttk.Button(top, text="Playtests", command=self.playtest_times)
        self.times_button.pack(side="left")
        self.labs_button = ttk.Button(top, text="Labs", command=self.labs, width=5)
        self.labs_button.pack(side="left", padx=6)
        ttk.Label(top, text="OFFLINE", style="Mark.TLabel").pack(side="right")
        nav = ttk.Frame(root, style="Base.TFrame")
        nav.grid(row=1, column=0, columnspan=2, sticky="ew", padx=18, pady=(0, 8))
        for column in range(len(_HELP)):
            nav.columnconfigure(column, weight=1, uniform="modes")
        for mode in _HELP:
            label = {JEEVES: "Jeeves", DRAGON: "Dragon", STORY: "Stories", SKY: "Sky"}.get(mode, mode)
            tab = ttk.Radiobutton(nav, text=label, value=mode, variable=self.mode,
                                  command=self.switch, style="Tab.TRadiobutton")
            tab.grid(row=0, column=len(self.tabs), sticky="ew", padx=2)
            self.tabs.append(tab)

        left = ttk.Frame(root, padding=18)
        left.grid(row=2, column=0, sticky="nsew", padx=(23, 6))
        left.columnconfigure(0, weight=1)
        left.rowconfigure(1, weight=1)
        ttk.Label(left, text="01     DESIGN", style="Heading.TLabel").grid(sticky="w")
        self.inputs = ttk.Frame(left)
        self.inputs.grid(row=1, column=0, sticky="nsew", pady=(8, 10))
        self.inputs.columnconfigure(1, weight=1)
        self.permission = ttk.Checkbutton(left, text="I am authorized to build on this computer",
                                          variable=self.authorized, command=self.changed)
        self.permission.grid(row=2, sticky="w", pady=(0, 10))
        self.build = ttk.Button(left, text="Preview project", style="Action.TButton", command=self.generate)
        self.build.grid(row=3, sticky="ew")

        right = ttk.Frame(root, padding=18)
        right.grid(row=2, column=1, sticky="nsew", padx=(6, 23))
        right.columnconfigure(0, weight=1)
        right.rowconfigure(1, weight=1)
        ttk.Label(right, text="02     REVIEW", style="Heading.TLabel").grid(sticky="w")
        body = ttk.Frame(right)
        body.grid(row=1, column=0, sticky="nsew", pady=(12, 12))
        self.text = tk.Text(body, font=(family, -14), width=24, height=8, wrap="word",
                            relief="flat", borderwidth=0, background="#132030", foreground="#e2edf6",
                            selectbackground="#34506e", padx=12, pady=12, spacing3=3)
        scroll = ttk.Scrollbar(body, command=self.text.yview)
        scroll.pack(side="right", fill="y")
        self.text.configure(yscrollcommand=scroll.set)
        self.text.pack(expand=True, fill="both")
        launch = ttk.Frame(right)
        launch.grid(row=2, sticky="ew", pady=(0, 8))
        launch.columnconfigure(1, weight=1)
        self.choice_label = ttk.Label(launch, text="Open")
        self.choice_label.grid(row=0, column=0, padx=(0, 10))
        self.chooser = ttk.Combobox(launch, textvariable=self.activity, state="disabled")
        self.chooser.grid(row=0, column=1, sticky="ew")
        self.confirm = ttk.Checkbutton(right, text="I reviewed and accept this project plan",
                                       variable=self.accepted, command=self.buttons)
        self.confirm.grid(row=3, sticky="w", pady=(0, 10))
        actions = ttk.Frame(right)
        actions.grid(row=4, sticky="ew")
        self.play = ttk.Button(actions, text="Play locally", command=lambda: self.export(True))
        self.save = ttk.Button(actions, text="Save ZIP...", command=lambda: self.export(False),
                               style="Action.TButton")
        self.play.pack(side="left", expand=True, fill="x", padx=(0, 4))
        self.save.pack(side="right", expand=True, fill="x", padx=(4, 0))
        ttk.Label(root, textvariable=self.status, style="Status.TLabel", anchor="w").grid(
            row=3, column=0, columnspan=2, sticky="ew", padx=24, pady=12)
        self.switch()

    @staticmethod
    def _style(style, family):
        style.theme_use("clam")
        base, card, mint = "#101a26", "#1b2b3d", "#6fe7bf"
        style.configure(".", font=(family, -14), background=card, foreground="#edf4fb")
        style.configure("Base.TFrame", background=base)
        style.configure("Title.TLabel", background=base, font=(family, -27, "bold"))
        style.configure("Mark.TLabel", background=base, foreground=mint, font=(family, -12, "bold"))
        style.configure("Status.TLabel", background=base, foreground="#b9ccdf")
        style.configure("Heading.TLabel", foreground=mint, font=(family, -13, "bold"))
        style.configure("TCheckbutton", padding=(0, 3), indicatorbackground="#ecf5fb")
        style.map("TCheckbutton", background=[("active", card)], foreground=[("disabled", "#91a6ba")])
        for name in ("TCombobox", "TEntry", "TSpinbox"):
            style.configure(name, padding=5, foreground="#112439", fieldbackground="#eef5fa")
            style.map(name, fieldbackground=[("disabled", "#7f91a3"), ("readonly", "#eef5fa")],
                      foreground=[("disabled", "#36485d"), ("readonly", "#112439")])
        for name in ("TButton", "Action.TButton", "Tab.TRadiobutton"):
            primary = name == "Action.TButton"
            style.configure(name, padding=9, anchor="center", font=(family, -14, "bold"),
                            background=mint if primary else "#273b50",
                            foreground=base if primary else "#eff7ff", borderwidth=0)
            style.map(name, background=[("disabled", "#2b3a4e"), ("selected", "#33665d"),
                                        ("active", "#97efd2" if primary else "#3d546e")],
                      foreground=[("disabled", "#8fa3b9")])
        style.layout("Tab.TRadiobutton", style.layout("TButton"))
        style.configure("Tab.TRadiobutton", padding=(2, 9), font=(family, -13, "bold"), width=5)

    def show(self, message):
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.insert("end", message)
        self.text.configure(state="disabled")
        self.text.yview_moveto(0)

    def switch(self, *, reset_rule=False, design=None):
        import tkinter as tk
        from tkinter import ttk

        mode = self.mode.get()
        if self.rendered and self.values:
            self.drafts[self.rendered] = {k: v.get() for k, v in self.values.items()}
        if design is not None:
            self.drafts[mode] = design
        saved = self.drafts.get(mode, {})
        if reset_rule:
            saved = {k: saved[k] for k in ("family", "genre") if k in saved}
        for child in self.inputs.winfo_children():
            child.destroy()
        for row in range(9):
            self.inputs.rowconfigure(row, weight=0)
        self.values.clear()
        self.widgets.clear()
        self.remix_button = None
        self.rendered = mode
        self.changed()
        if mode == STORY and not self.catalog:
            self.work(_catalog, self.loaded, "Loading the installed stories...")
            return
        if mode == LAB and not self.rules:
            from skeleton.app.creator_mechanics import catalog
            self.work(catalog, self.loaded, "Loading Jeeves rules...")
            return
        fields = _fields(mode, self.rules if mode == LAB else self.catalog)
        if mode == LAB:
            from skeleton.app.creator_mechanics import options

            rule = next((r for r in self.rules if r["key"] == saved.get("family")), self.rules[0])
            fields[1:] = options(rule, saved.get("genre", "platformer"))
        for i, (name, label, choices, default) in enumerate(fields):
            var = self.values[name] = tk.StringVar(self.root, saved.get(name, default))
            self.inputs.rowconfigure(i, weight=1)
            if choices and isinstance(choices[0], int):
                label += f"   {choices[0]} to {choices[1]}"
                widget = ttk.Spinbox(self.inputs, from_=choices[0], to=choices[1], textvariable=var, width=11)
            elif choices:
                widget = ttk.Combobox(self.inputs, values=choices, textvariable=var, state="readonly", width=15)
            else:
                widget = ttk.Entry(self.inputs, textvariable=var, width=12)
            ttk.Label(self.inputs, text=label, wraplength=176).grid(row=i, column=0, sticky="w", padx=(0, 8))
            widget.grid(row=i, column=1, sticky="ew", pady=1)
            self.widgets[name] = widget
            var.trace_add("write", self.changed)
            if name == "seed":
                ttk.Button(self.inputs, text="Roll", width=5,
                           command=lambda bound=choices[1]+1 if choices else 2**31:
                               self.values["seed"].set(str(secrets.randbelow(bound)))
                           ).grid(row=i, column=2, padx=(6, 0))
            elif name == "level_map":
                ttk.Button(self.inputs, text="Open", width=5, command=self.pick_map).grid(
                    row=i, column=2, padx=(6, 0))
            elif name == "family":
                widget.bind("<<ComboboxSelected>>", lambda _: self.switch(reset_rule=True))
        if mode == FRONTIER:
            hero = self.sprite_settings()
            ttk.Label(self.inputs, text="Hero from Sprites", wraplength=135).grid(
                row=len(fields), column=0, sticky="w")
            ttk.Label(self.inputs, text=f"{hero['actor'].title()} / {hero['gear'].title()}",
                      wraplength=150).grid(row=len(fields), column=1, columnspan=2, sticky="w")
            self.remix_button = ttk.Button(self.inputs, text="Preview remix editor",
                                           command=lambda: self.generate(remix=True))
            self.remix_button.grid(row=len(fields)+1, column=0, columnspan=3, sticky="ew", pady=(5, 0))
        if mode == STORY:
            ttk.Label(self.inputs, text=f"{len(self.catalog)} installed projects").grid(
                row=len(fields), column=0, columnspan=2, sticky="w")
        elif mode == LAB:
            ttk.Label(self.inputs, text=f"{rule['title']}   /   {rule['count']} variants").grid(
                row=len(fields), column=0, columnspan=2, sticky="w")
            ttk.Button(self.inputs, text="Use defaults", command=lambda: self.switch(reset_rule=True)).grid(
                row=len(fields)+1, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        self.changed()

    def load_design(self):
        from tkinter import filedialog
        from skeleton.app import creator_design

        if self.busy or not self.authorized.get():
            return
        path = filedialog.askopenfilename(parent=self.root, title="Open design, saved run, project ZIP or Mechanic Lab inputs",
                                          filetypes=[("Creator files", ("*.json", "*.zip")),
                                                     ("JSON design", "*.json"), ("Workshop ZIP", "*.zip")])
        if not path:
            return
        lab = self.drafts.get(LAB, {})
        genre = (self.values["genre"].get() if self.rendered == LAB else lab.get("genre", "platformer"))
        revision = self.revision

        def apply(result):
            if revision != self.revision or not self.authorized.get():
                self.status.set("Settings changed. Open the design again.")
                return
            mode, values, moves = result
            self.mode.set(mode)
            self.switch(design=values)
            if moves:
                self.run_moves = moves
                self.status.set("Run checked. Preview to continue. Changing a setting starts a fresh run.")
            elif not self.busy:
                self.status.set("Design loaded. Preview to review the project.")

        self.work(lambda: creator_design.load_project(Path(path), lab_genre=genre), apply,
                  "Checking saved settings...", invalid="Choose a valid design, Signal Deep run, unchanged project ZIP or Lab input file.")

    def save_inputs(self):
        from tkinter import filedialog
        from skeleton.app import creator_design

        if self.busy or not self.authorized.get() or not self.values:
            return
        mode = self.mode.get()
        fields = {key: value.get() for key, value in self.values.items()}
        if fields.get("level_map"):
            self.status.set("Keep your exported map. Clear Edited map to save the base template separately.")
            return
        path = filedialog.asksaveasfilename(parent=self.root, title="Save settings to a new file",
                                            defaultextension=".json", initialfile=mode.replace(" ", "-")+".json",
                                            filetypes=[("Creator settings", "*.json")], confirmoverwrite=False)
        if path and self.authorized.get():
            self.work(lambda: creator_design.save(Path(path), mode, fields),
                      lambda _: self.status.set("Design saved. Open design restores these settings."),
                      "Saving settings...", invalid="Check the settings and use a new local JSON file.")

    def pick_map(self):
        from tkinter import filedialog

        if self.busy:
            return
        path = filedialog.askopenfilename(
            parent=self.root, title="Choose a map exported from this Dragon template",
            filetypes=[("Dragon level map", "*.json")])
        if path:
            self.values["level_map"].set(path)

    def loaded(self, rows):
        if not rows:
            self.status.set("No installed options found. Choose another builder.")
            return
        if self.mode.get() == LAB:
            self.rules = rows
        else:
            self.catalog = rows
        self.switch()

    def changed(self, *_):
        self.run_moves = ""
        self.revision += 1
        self.review = None
        self.accepted.set(False)
        self.activity.set("")
        self.chooser.configure(values=())
        self.show(_HELP[self.mode.get()])
        if self.mode.get() == DRAGON and "rooms" in self.widgets:
            state = "normal" if self.values["genre"].get() == "exploration" else "disabled"
            self.widgets["rooms"].configure(state=state)
        self.status.set("Choose settings and preview the project." if self.authorized.get()
                        else "Choose settings, then confirm your local access to preview.")
        self.buttons()

    def buttons(self):
        ready = not self.busy and self.authorized.get() and bool(self.values)
        reviewed = ready and self.review is not None
        for widget in [*self.tabs, self.permission]:
            widget.configure(state="disabled" if self.busy else "normal")
        self.open_design.configure(state="normal" if self.authorized.get() and not self.busy else "disabled")
        self.times_button.configure(state="normal" if self.authorized.get() and not self.busy else "disabled")
        self.labs_button.configure(state="normal" if self.authorized.get() and not self.busy else "disabled")
        self.collection_button.configure(state="normal" if ready else "disabled")
        self.save_design.configure(state="normal" if ready else "disabled")
        self.build.configure(state="normal" if ready else "disabled")
        if self.remix_button is not None:
            self.remix_button.configure(state="normal" if ready else "disabled")
        self.save.configure(text="Save collection..." if self.review and self.review.collection else
                            "Save editor..." if self.review and self.review.remix else "Save ZIP...")
        self.confirm.configure(state="normal" if reviewed else "disabled")
        collection = reviewed and bool(self.review.collection)
        self.choice_label.configure(text="Save as" if collection else "Open")
        self.chooser.configure(state="readonly" if collection or (reviewed and len(self.review.activities) > 1)
                               else "disabled")
        self.play.configure(text="Try challenge" if self.mode.get() == LAB and not (self.review and self.review.collection)
                            else "Open locally")
        for button in (self.play, self.save):
            button.configure(state="normal" if reviewed and self.accepted.get() else "disabled")

    def work(self, job, finish, message, *, invalid=None):
        if self.busy:
            return
        self.busy = True
        self.status.set(message)
        self.buttons()
        replies = Queue(maxsize=1)

        def worker():
            try:
                result = job()
            except FileExistsError:
                replies.put((None, "That file already exists. Choose a new name."))
            except (ImportError, OSError):
                replies.put((None, "Check the installed files and your local folder permissions."))
            except Exception:
                # Do not disclose paths or project data through exception messages.
                replies.put((None, invalid or "Check the options and supported ranges. Try a different seed or skip story additions."))
            else:
                replies.put((result, ""))

        def check():
            try:
                result, error = replies.get_nowait()
            except Empty:
                self.root.after(60, check)
                return
            self.busy = False
            if error:
                if self.review is None:
                    self.show(_HELP[self.mode.get()])
                self.status.set(error)
            else:
                finish(result)
            self.buttons()

        Thread(target=worker, daemon=True).start()
        self.root.after(60, check)

    def sprite_settings(self):
        defaults = {key: value for key, _, _, value in workshop(SPRITE).options()}
        return dict(self.drafts.get(SPRITE, defaults))

    def labs(self):
        from skeleton.app.creator_labs import Labs

        if not self.busy and self.authorized.get():
            self.workbench = Labs(self)

    def playtest_times(self):
        from tkinter import filedialog, messagebox
        from skeleton.app import playtest_report

        if self.busy or not self.authorized.get():
            return
        path = filedialog.askopenfilename(parent=self.root, title="Open times from the Game Room playtest timer",
                                          filetypes=[("Playtest times", "*.json")])
        if not path or self.busy or not self.authorized.get():
            return

        def finish(result):
            if self.authorized.get():
                self.status.set("Pacing report ready. Your current project is unchanged.")
                messagebox.showinfo("Playtest pacing", playtest_report.describe(result), parent=self.root)

        self.work(lambda: playtest_report.read_times(Path(path), authorized=True), finish,
                  "Reviewing local playtest times...", invalid=playtest_report.INVALID_TIMES)

    def collection(self):
        from tkinter import filedialog
        from skeleton.app import creator_collection

        if self.busy or not self.authorized.get():
            return
        paths = filedialog.askopenfilenames(parent=self.root, title="Choose project lists, bundles, designs, runs or workshop ZIPs",
                                            filetypes=[("Projects", ("*.json", "*.zip"))])
        if not paths or not self.authorized.get() or self.busy:
            return
        revision = self.revision
        self.review = None
        self.accepted.set(False)
        self.activity.set("")
        self.chooser.configure(values=())
        self.show("Rebuilding collection projects...")

        def finish(result):
            if revision != self.revision or not self.authorized.get():
                self.status.set("Settings changed. Choose the collection again.")
                return
            self.review = result
            self.chooser.configure(values=tuple(creator_collection.FORMATS))
            self.activity.set(next(iter(creator_collection.FORMATS)))
            self.show(result.summary + "\n\nCollection plan SHA-256\n" + result.digest)
            self.status.set("Review every project before opening or saving the collection.")

        self.work(lambda: creator_collection.preview(tuple(map(Path, paths)), authorized=True), finish,
                  "Rebuilding collection projects...",
                  invalid="Choose up to 32 distinct projects. For older ZIPs, extract the JSON inputs first.")

    def generate(self, *, remix=False):
        mode, revision = self.mode.get(), self.revision
        moves = self.run_moves
        if self.busy or (remix and mode != FRONTIER):
            return
        hero = self.sprite_settings() if remix else None
        allowed = self.authorized.get()
        fields = {key: value.get() for key, value in self.values.items()}
        if mode == STORY:
            fields["project"] = next((row["id"] for row in self.catalog if row["genre"] == fields["genre"]
                                      and row["biome"] == fields["biome"]), "")
        self.accepted.set(False)
        self.review = None
        self.show("Preparing your project...")

        def finish(result):
            if revision != self.revision:
                self.status.set("Settings changed. Preview the current project again.")
                return
            self.review = result
            self.chooser.configure(values=result.activities)
            self.activity.set(result.activities[0])
            label = "Editor" if result.remix else "ZIP"
            self.show(result.summary + f"\n\n{label} SHA-256\n" + result.digest)
            self.status.set("Review the plan, then accept to open an activity or save the project ZIP.")

        if remix:
            self.work(lambda: preview_remix(fields, hero, authorized=allowed), finish,
                      "Checking the campaign and the Sprites character...",
                      invalid="Check both the Sprites and Frontier settings before creating the editor.")
        else:
            self.work(lambda: preview(mode, fields, authorized=allowed, **({"moves": moves} if moves else {})), finish,
                      "Building and checking the local preview...")

    def export(self, play):
        from tkinter import filedialog
        import webbrowser

        review = self.review
        if review is None or not self.accepted.get() or not self.authorized.get():
            return
        target = None
        activity = self.activity.get() if play and not review.collection else None
        if not play:
            suffix = ".html" if review.html else ".zip"
            if review.collection:
                from skeleton.app.creator_collection import FORMATS
                suffix = FORMATS[self.activity.get()]
            label = {".html": "HTML document", ".json": "Project list", ".zip": "ZIP archive"}[suffix]
            name = filedialog.asksaveasfilename(
                parent=self.root, title="Save a new " + label,
                defaultextension=suffix,
                initialfile="Frontier-Editor.html" if review.remix else review.mode.replace(" ", "-") + suffix,
                filetypes=[(label, "*" + suffix)], confirmoverwrite=False,
            )
            if not name:
                return
            target = Path(name)
            if target.suffix.lower() != suffix:
                self.status.set("Use the selected extension " + suffix + " for this export.")
                return
        allowed, accepted = self.authorized.get(), self.accepted.get()
        if self.review is not review:
            return

        def finish(path):
            if not play and review.collection:
                self.status.set({
                    ".html": "Collection saved. Open the HTML file in a browser to play offline.",
                    ".json": "Project list saved. Choose Build collection to rebuild it from these inputs.",
                    ".zip": "Bundle saved. Extract and open index.html to play, or use Build collection to reopen the ZIP.",
                }[path.suffix.lower()])
            elif not play and review.remix:
                self.status.set("Editor saved. Open the HTML in your browser to edit and export the game.")
            elif not play:
                instructions = ("Import project.godot in Godot 4." if review.mode == LAB
                                else "Open index.html or import project.godot." if review.mode in ACTIVITIES or review.mode == JEEVES
                                else "Open index.html.")
                self.status.set("Saved " + path.name[:48] + ". Extract the ZIP. " + instructions)
            elif self.review is review:
                try:
                    opened = webbrowser.open_new_tab(path.as_uri())
                except (webbrowser.Error, OSError):
                    opened = False
                hint = ("Save collection to keep the library." if review.collection else
                        "Save editor to keep a copy." if review.remix else "Save ZIP to keep the project.")
                self.status.set(("Opened " + activity + ". " if opened else "Cannot open the browser. ") + hint)

        self.work(lambda: deliver(review, target, authorized=allowed, accepted=accepted, activity=activity), finish,
                  "Verifying the approved project...")


def main() -> int:
    import sys
    try:
        import tkinter as tk
    except ImportError:
        print("Game Creator needs Python with Tk support.", file=sys.stderr)
        return 2
    try:
        root = tk.Tk()
    except tk.TclError:
        print("Game Creator needs a graphical desktop and a working Tcl/Tk installation.", file=sys.stderr)
        return 2
    Creator(root)
    root.mainloop()
    return 0


def smoke() -> int:
    """Construct and lay out the same native window without showing it."""
    try:
        import tkinter as tk
    except ImportError:
        return 2
    try:
        root = tk.Tk()
        try:
            root.withdraw()
            Creator(root)
            root.update_idletasks()
        finally:
            root.destroy()
    except tk.TclError:
        return 2
    return 0
