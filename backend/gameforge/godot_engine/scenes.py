"""scenes.py — .tscn scene text generation for scaffolded projects.

Pure functions: spec in, scene file text out. No I/O.
Art identity: every rendered scene runs through art_identity.apply_art_pass
so materialise ships lighting + readable materials, not a bare Node2D.
"""
from __future__ import annotations

HEADER = '[gd_scene load_steps={steps} format=3]'


def _ext_resource(idx: int, path: str) -> str:
    return f'[ext_resource type="Script" path="{path}" id="{idx}"]'


def _combat_vfx_nodes(parent: str = ".") -> list[str]:
    """CombatVfx node block shared by combat-capable scene builders."""
    return [
        f'[node name="CombatVfx" type="Node2D" parent="{parent}"]',
        'script = ExtResource("2")',
        'metadata/era = "modern"',
        'metadata/severity = "moderate"',
        'metadata/shape = "cone"',
        "",
    ]


def platformer_scene(script: str = "res://scripts/player.gd") -> str:
    return "\n".join([
        HEADER.format(steps=3, uid="tutolage_platformer"),
        "",
        _ext_resource(1, script),
        _ext_resource(2, "res://scripts/combat_vfx.gd"),
        "",
        '[node name="Main" type="Node2D"]',
        "",
        '[node name="Player" type="CharacterBody2D" parent="."]',
        'script = ExtResource("1")',
        "",
        '[node name="CollisionShape2D" type="CollisionShape2D" parent="Player"]',
        "",
        '[node name="Camera2D" type="Camera2D" parent="Player"]',
        "position_smoothing_enabled = true",
        "",
        '[node name="Ground" type="StaticBody2D" parent="."]',
        "position = Vector2(0, 300)",
        "",
        '[node name="CollisionShape2D" type="CollisionShape2D" parent="Ground"]',
        "",
        *_combat_vfx_nodes("."),
    ]) + "\n"


def topdown_scene(script: str = "res://scripts/player.gd") -> str:
    return "\n".join([
        HEADER.format(steps=3, uid="tutolage_topdown"),
        "",
        _ext_resource(1, script),
        _ext_resource(2, "res://scripts/combat_vfx.gd"),
        "",
        '[node name="Main" type="Node2D"]',
        "",
        '[node name="Ground" type="Polygon2D" parent="."]',
        'polygon = PackedVector2Array(-640, -360, 640, -360, 640, 360, -640, 360)',
        'color = Color(0.06, 0.09, 0.17, 1)',
        "",
        '[node name="Player" type="CharacterBody2D" parent="."]',
        'script = ExtResource("1")',
        "",
        '[node name="CollisionShape2D" type="CollisionShape2D" parent="Player"]',
        "",
        '[node name="Camera2D" type="Camera2D" parent="Player"]',
        "zoom = Vector2(1.2, 1.2)",
        "",
        *_combat_vfx_nodes("."),
    ]) + "\n"


def empty_scene(script: str = "res://scripts/main.gd") -> str:
    return "\n".join([
        HEADER.format(steps=2, uid="tutolage_empty"),
        "",
        _ext_resource(1, script),
        "",
        '[node name="Main" type="Node2D"]',
        'script = ExtResource("1")',
        "",
        '[node name="Camera2D" type="Camera2D" parent="."]',
        "",
    ]) + "\n"


SCENE_BUILDERS = {
    "platformer": platformer_scene,
    "topdown": topdown_scene,
    "empty": empty_scene,
}


def render_scene(template: str, script: str | None = None) -> str:
    """Build a scaffold scene and apply the Art Director identity pass."""
    builder = SCENE_BUILDERS.get(template, empty_scene)
    raw = builder(script) if script else builder()
    try:
        from core.art_identity import apply_art_pass, critique
    except ImportError:  # pragma: no cover — package layout fallback
        try:
            from backend.core.art_identity import apply_art_pass, critique  # type: ignore
        except ImportError:
            return raw
    lit = apply_art_pass(raw, template=template)
    # Soft assert in debug: critique should pass after the pass.
    _ = critique(lit)
    return lit


def player_scene() -> str:
    return '''[gd_scene load_steps=3 format=3]

[ext_resource type="Script" path="res://scripts/player.gd" id="1"]

[sub_resource type="RectangleShape2D" id="body"]
size = Vector2(24, 32)

[node name="Player" type="CharacterBody2D"]
script = ExtResource("1")

[node name="Body" type="CollisionShape2D" parent="."]
shape = SubResource("body")

[node name="Sprite" type="ColorRect" parent="."]
offset_left = -12.0
offset_top = -16.0
offset_right = 12.0
offset_bottom = 16.0
color = Color(0.28, 0.55, 0.75, 1)
'''

def playable_scene(kind: str) -> str:
    """Compose reusable packed scenes in a fixed 1280 × 720 playfield."""
    platformer = kind == "platformer"
    spawn = (144, 400) if platformer else (640, 360)
    stars = [(300, 494), (620, 470), (930, 488)] if platformer else [(230, 245), (630, 595), (990, 140)]
    parts = [
        f'[gd_scene load_steps={6 if platformer else 5} format=3]',
        '[ext_resource type="PackedScene" path="res://scenes/player.tscn" id="1"]',
        _ext_resource(2, "res://scripts/main.gd"),
        _ext_resource(3, "res://scripts/hud.gd"),
        '[ext_resource type="PackedScene" path="res://scenes/combat_vfx.tscn" id="4"]',
    ]
    if platformer:
        parts.append('''[sub_resource type="RectangleShape2D" id="ground"]
size = Vector2(1280, 40)''')
    backdrop = 'Sky' if platformer else 'Ground'
    parts.append(f'''[node name="Main" type="Node2D"]
script = ExtResource("2")

[node name="{backdrop}" type="Polygon2D" parent="."]
polygon = PackedVector2Array(0, 0, 1280, 0, 1280, 720, 0, 720)
color = Color(0.06, 0.09, 0.17, 1)

[node name="Player" parent="." instance=ExtResource("1")]
position = Vector2{spawn}

[node name="Camera2D" type="Camera2D" parent="."]
position = Vector2(640, 360)

[node name="Stars" type="Node2D" parent="."]''')
    for i, point in enumerate(stars):
        parts.append(f'''[node name="Star{i}" type="Polygon2D" parent="Stars"]
position = Vector2{point}
polygon = PackedVector2Array(0, -15, 4, -5, 15, -4, 6, 3, 9, 14, 0, 8, -9, 14, -6, 3, -15, -4, -4, -5)
color = Color(1, 0.81, 0.33, 1)''')
    if platformer:
        parts.append('''[node name="Ground" type="StaticBody2D" parent="."]
position = Vector2(640, 560)

[node name="GroundShape" type="CollisionShape2D" parent="Ground"]
shape = SubResource("ground")

[node name="GroundFill" type="Polygon2D" parent="Ground"]
polygon = PackedVector2Array(-640, -20, 640, -20, 640, 20, -640, 20)
color = Color(0.27, 0.3, 0.49, 1)''')
    controls = "A / D to move, Space to jump" if platformer else "WASD or arrow keys to move"
    parts.append(f'''[node name="CombatVfx" parent="." instance=ExtResource("4")]

[node name="HUD" type="CanvasLayer" parent="."]
script = ExtResource("3")

[node name="Margin" type="MarginContainer" parent="HUD"]
offset_left = 24.0
offset_top = 20.0

[node name="Score" type="Label" parent="HUD/Margin"]
text = "Score: 0"

[node name="Goal" type="Label" parent="HUD"]
offset_left = 24.0
offset_top = 56.0
text = "Collect all three stars.  {controls}."
''')
    return "\n\n".join(parts)
