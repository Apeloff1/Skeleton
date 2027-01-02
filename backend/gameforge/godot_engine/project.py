"""
godot_engine.project — compile complete Godot 4 projects from specs.

Not just a project.godot: a spec becomes a *playable* scaffold with real
scenes and controllers — the kind of starting point that actually runs.

Templates
---------
* ``platformer2d`` — CharacterBody2D player (run/jump/gravity), Camera2D,
  jumping course, collectible stars and HUD with score label.
* ``topdown2d``    — 8-direction player, collectible stars and HUD.
* ``blank2d``      — minimal Node2D root (previous behaviour, kept for CI).

Combat-capable templates (``platformer2d``, ``topdown2d``) also emit:
    scenes/combat_vfx.tscn · scripts/combat_vfx.gd and nest CombatVfx in main.

Every template emits:
    project.godot · export_presets.cfg (Linux/Windows/Web/Android) ·
    scenes/main.tscn · scripts/main.gd · icon.svg

Safety
------
* :func:`scaffold_project` never silently overwrites: if ``root/<slug>``
  already contains a ``project.godot``, it raises :class:`ProjectExistsError`
  unless ``overwrite=True``.
* The slug is derived from the title and validated to stay a simple
  directory name — no path traversal through user input.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from .combat_vfx import combat_vfx_scene, combat_vfx_script
from .controllers import DEFAULT_INPUT_ACTIONS, controller_for
from .presets import preset_names, render_export_presets
from .scenes import empty_scene, player_scene, playable_scene

CONFIG_VERSION = 5

_HUD = '''class_name Hud
extends CanvasLayer

signal score_changed(value: int)

var score: int = 0:
    set(v):
        score = v
        score_changed.emit(v)
        if _label:
            _label.text = "Score: %d" % v

@onready var _label: Label = $Margin/Score


func add(points: int) -> void:
    score += points
'''

_MAIN = '''extends Node2D

@onready var player: CharacterBody2D = $Player
@onready var stars: Node2D = $Stars
@onready var spawn: Vector2 = player.position

func _ready() -> void:
    print("%s ready" % ProjectSettings.get_setting("application/config/name"))

func _physics_process(_delta: float) -> void:
    if player.position.y > 780.0:
        player.position = spawn
        player.velocity = Vector2.ZERO
    player.position.x = clampf(player.position.x, 12.0, 1268.0)
    if $Ground is Polygon2D:
        player.position.y = clampf(player.position.y, 16.0, 704.0)
    for star in stars.get_children():
        if star.visible and player.position.distance_to(star.position) < 32.0:
            star.hide()
            $HUD.add(1)
            $CombatVfx.position = star.position
            $CombatVfx.play_cue("ring", 420, 16, 0.0)
    if $HUD.score == stars.get_child_count():
        $HUD/Margin/Score.text = "All stars collected!   Press Enter to play again"
        if Input.is_action_just_pressed("ui_accept"):
            get_tree().reload_current_scene()
'''


def _playable_files(kind: str) -> dict[str, str]:
    player_name, controller = controller_for(kind)
    return {
        "scenes/main.tscn": playable_scene(kind),
        "scenes/player.tscn": player_scene(),
        "scenes/combat_vfx.tscn": combat_vfx_scene("modern"),
        f"scripts/{player_name}": controller,
        "scripts/main.gd": _MAIN,
        "scripts/hud.gd": _HUD,
        "scripts/combat_vfx.gd": combat_vfx_script(),
    }


_TEMPLATES = {
    "platformer2d": _playable_files("platformer"),
    "topdown2d": _playable_files("topdown"),
    "blank2d": {
        "scenes/main.tscn": empty_scene(),
        "scripts/main.gd": controller_for("empty")[1],
    },
}

_KEYCODES = {
    "KEY_SPACE": 32, "KEY_A": 65, "KEY_D": 68, "KEY_S": 83, "KEY_W": 87,
    "KEY_LEFT": 4194319, "KEY_RIGHT": 4194321, "KEY_UP": 4194320, "KEY_DOWN": 4194322,
}

_SLUG_RE = re.compile(r"[^a-z0-9_]+")


def _slug(name: str) -> str:
    """Filesystem-safe slug: lowercase alnum+underscore, never empty,
    never containing separators or dots (traversal-proof)."""
    s = _SLUG_RE.sub("_", name.strip().lower()).strip("_")
    s = re.sub(r"_{2,}", "_", s)[:48].strip("_")
    return s or "tutolage_game"


class ProjectExistsError(FileExistsError):
    """A project with this slug already exists and overwrite was not set."""

    def __init__(self, slug: str, project_dir: Path):
        super().__init__(
            f"project {slug!r} already exists at {project_dir} "
            "(pass overwrite=True to replace it)"
        )
        self.slug = slug
        self.project_dir = project_dir


@dataclass
class ProjectSpec:
    title: str
    description: str = ""
    template: str = "platformer2d"          # platformer2d | topdown2d | blank2d
    main_scene: str = "res://scenes/main.tscn"
    renderer: str = "gl_compatibility"
    window_width: int = 1280
    window_height: int = 720
    features: list[str] = field(default_factory=lambda: ["4.2"])
    autoloads: dict[str, str] = field(default_factory=dict)
    input_actions: dict[str, list[str]] = field(default_factory=dict)


@dataclass
class ScaffoldResult:
    project_dir: Path
    files_written: list[str]
    slug: str
    template: str
    overwritten: bool = False

    def to_dict(self) -> dict:
        return {
            "project_dir": str(self.project_dir),
            "slug": self.slug,
            "template": self.template,
            "files_written": self.files_written,
            "file_count": len(self.files_written),
            "export_presets": preset_names(),
            "overwritten": self.overwritten,
        }


def available_templates() -> list[dict]:
    return [
        {"id": k, "files": sorted(v), "controllers":
         [f.split("/")[-1][:-3] for f in v if f.endswith(".gd")]}
        for k, v in _TEMPLATES.items()
    ]


def _render_project_godot(spec: ProjectSpec) -> str:
    actions = {**DEFAULT_INPUT_ACTIONS, **spec.input_actions}
    features = spec.features or ["4.2"]
    feature_list = ", ".join(json.dumps(f, ensure_ascii=False) for f in features)
    lines: list[str] = [
        "; Generated by Tutolage godot_engine.project v2",
        "",
        "config_version=5",
        "",
        "[application]",
        "",
        f"config/name={json.dumps(spec.title, ensure_ascii=False)}",
        f"config/description={json.dumps(spec.description, ensure_ascii=False)}",
        f"config/features=PackedStringArray({feature_list})",
        f"run/main_scene={json.dumps(spec.main_scene, ensure_ascii=False)}",
        'icon="res://icon.svg"',
        "",
        "[display]",
        "",
        f"window/size/viewport_width={spec.window_width}",
        f"window/size/viewport_height={spec.window_height}",
        "",
        "[rendering]",
        "",
        f"renderer/rendering_method={json.dumps(spec.renderer)}",
        "",
        "[input]",
        "",
    ]
    for action, keys in actions.items():
        events = []
        for key in keys:
            code = _KEYCODES.get(key, 0)
            events.append(
                'Object(InputEventKey,"resource_local_to_scene":false,'
                f'"keycode":{code},"script":null)'
            )
        lines.append(f'{action}={{"deadzone": 0.5, "events": [{", ".join(events)}]}}')
    if spec.autoloads:
        lines += ["", "[autoload]", ""]
        lines += [f'{name}="*{path}"' for name, path in spec.autoloads.items()]
    return "\n".join(lines) + "\n"


def scaffold_project(
    spec: ProjectSpec, root: Path, *, overwrite: bool = False
) -> ScaffoldResult:
    """Write a complete, playable Godot project under ``root/<slug>/``.

    Raises :class:`ValueError` for an unknown template and
    :class:`ProjectExistsError` when the target already holds a project
    and ``overwrite`` is not set — a scaffold never silently clobbers.
    """
    if spec.template not in _TEMPLATES:
        raise ValueError(
            f"unknown template {spec.template!r}; pick from {sorted(_TEMPLATES)}"
        )
    slug = _slug(spec.title)
    project_dir = root / slug
    # Defense in depth: resolved path must stay inside root.
    resolved_root = root.resolve()
    resolved_dir = project_dir.resolve()
    if resolved_dir != resolved_root and resolved_root not in resolved_dir.parents:
        raise ValueError(f"project path escapes root: {slug!r}")
    existed = (project_dir / "project.godot").is_file()
    if existed and not overwrite:
        raise ProjectExistsError(slug, project_dir)
    files: dict[str, str] = {
        "project.godot": _render_project_godot(spec),
        "export_presets.cfg": render_export_presets(spec.title),
        "icon.svg": (
            '<svg xmlns="http://www.w3.org/2000/svg" width="128" height="128">'
            '<rect width="128" height="128" rx="24" fill="#478cbf"/></svg>'
        ),
        **_TEMPLATES[spec.template],
    }
    written: list[str] = []
    for rel, content in files.items():
        path = project_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        written.append(rel)
    return ScaffoldResult(
        project_dir=project_dir, files_written=sorted(written),
        slug=slug, template=spec.template, overwritten=existed,
    )
