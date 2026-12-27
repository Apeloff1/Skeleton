"""Attach an optional Jeeves field challenge to the maintained Forge scene.

The ordinary emitter is unchanged. Only scripts compiled into this package
are extended. Challenge content travels as plain JSON, outside executable
source. Attempts and awards belong to the current run, like expedition offers.
"""
from __future__ import annotations

from .playable_runtime import PLAYABLE_GD, SMOKE_GD


def _extend(source: str, edits: tuple[tuple[str, str], ...]) -> str:
    for anchor, replacement in edits:
        if source.count(anchor) != 1:
            raise ValueError("Forge challenge template changed")
        source = source.replace(anchor, replacement, 1)
    return source


def challenge_runtime(source: str) -> str:
    """Extend the existing scene at checked input, draw and reset hooks."""
    if source != PLAYABLE_GD:
        raise ValueError("Expected the maintained Forge game")
    return _extend(source, (
        ('var score: int = 0', _STATE),
        ('    _read_expedition()', '    _read_expedition()\n    _read_challenge()'),
        ('        "forge_convoy":', '        "forge_challenge": [KEY_J],\n        "forge_convoy":'),
        ('    score = 0', '    score = 0\n    challenge_open = false\n    challenge_answer = -1'),
        ('        paused = not paused', '        paused = not paused\n        challenge_open = false'),
        ('        _choose_expedition()', _PAUSED_INPUT),
        ('func _unhandled_input(event: InputEvent) -> void:', _POINTER_INPUT),
        ('        _text(Vector2(204, 165), "PAUSED    /    FIELD GUIDE", 15, _ink(4))', _GUIDE),
        ('        "hp": hp, "elapsed": elapsed,', '        "challenge_answer": challenge_answer,\n'
         '        "challenge_points": _challenge_points(),\n        "hp": hp, "elapsed": elapsed,'),
    )) + _CHALLENGE


def challenge_smoke(source: str) -> str:
    """Add input-driven challenge checks to the ordinary full replay."""
    if source != SMOKE_GD:
        raise ValueError("Expected the maintained Forge replay")
    return _extend(source, (
        ('    var paused_time: float = float(game.elapsed)', _CHECK_AWARD),
        ('    receipt["pause_verified"] = true', _CHECK_RESTART),
    )) + _CLICK


_STATE = '''var score: int = 0
const CHALLENGE_POINTS: int = 250
const CHALLENGE_TAB: Rect2 = Rect2(618, 132, 298, 48)
var challenge: Dictionary = {}
var challenge_open: bool = false
var challenge_answer: int = -1'''

_PAUSED_INPUT = '''        if Input.is_action_just_pressed("forge_challenge"):
            _toggle_challenge()
        elif challenge_open:
            for index: int in range(3):
                if Input.is_action_just_pressed("forge_weapon_%d" % (index + 1)):
                    _answer_challenge(index)
                    break
        else:
            _choose_expedition()'''

_POINTER_INPUT = '''func _unhandled_input(event: InputEvent) -> void:
    if paused and event is InputEventMouseButton and event.pressed and event.button_index == MOUSE_BUTTON_LEFT:
        var point: Vector2 = screen_to_world(event.position)
        if not challenge_open and CHALLENGE_TAB.has_point(point):
            _toggle_challenge()
        elif challenge_open:
            if Rect2(730, 58, 130, 46).has_point(point):
                _toggle_challenge()
            elif Rect2(860, 58, 157, 46).has_point(point):
                challenge_open = false
                paused = false
            else:
                for index: int in range(3):
                    if _option_box(index).has_point(point):
                        _answer_challenge(index)
                        break'''

_GUIDE = '''        if challenge_open:
            _draw_challenge()
            return
        _text(Vector2(204, 165), "PAUSED    /    FIELD GUIDE", 15, _ink(4))
        var challenge_label: String = "J    ·    Field challenge     +250 pts"
        if challenge.is_empty():
            challenge_label = "Challenge unavailable"
        elif challenge_answer >= 0:
            challenge_label = "J    ·    Review answer     +%d pts" % _challenge_points()
        draw_style_box(_panel(_ink(0), _ink(2), 9), CHALLENGE_TAB)
        _text(Vector2(642, 162), challenge_label, 15, _ink(3))'''

_CHALLENGE = r'''
func _field_text(value: Variant, limit: int) -> bool:
    if not value is String or value.length() > limit or value.strip_edges().is_empty():
        return false
    for i: int in range(value.length()):
        var code: int = value.unicode_at(i)
        if code < 32 or (code >= 127 and code <= 159) or (code >= 8232 and code <= 8238):
            return false
    return true

func _read_challenge() -> void:
    var file: FileAccess = FileAccess.open("res://data/field_challenge.json", FileAccess.READ)
    if file == null or file.get_length() > 16384:
        return
    var raw: String = file.get_as_text()
    if not str(spec.get("brief", "")).ends_with("Field challenge SHA256 " + raw.sha256_text() + "."):
        return
    var data: Variant = JSON.parse_string(raw)
    if not data is Dictionary or data.get("schema_version") != "skeleton.forge.field_challenge.v1":
        return
    var limits: Dictionary = {"title": 64, "prompt": 140, "hint": 150, "explanation": 180}
    for key: String in limits:
        if not _field_text(data.get(key), limits[key]):
            return
    var correct: Variant = data.get("correct")
    # JSON numbers can be floats, including a zero-based answer index.
    if not (correct is float or correct is int) or not (correct == 0 or correct == 1 or correct == 2):
        return
    if not data.get("options") is Array or data.options.size() != 3:
        return
    var seen: Array[String] = []
    for option: Variant in data.options:
        if not _field_text(option, 100) or option.strip_edges() in seen:
            return
        seen.append(option.strip_edges())
    challenge = data

func _toggle_challenge() -> void:
    if not challenge.is_empty() and phase == "playing" and paused:
        challenge_open = not challenge_open

func _challenge_points() -> int:
    if challenge_answer >= 0 and challenge_answer == int(challenge.correct):
        return CHALLENGE_POINTS
    return 0

func _answer_challenge(index: int) -> void:
    if not paused or phase != "playing" or not challenge_open or challenge_answer >= 0:
        return
    if index < 0 or index > 2 or challenge.is_empty():
        return
    challenge_answer = index
    score += _challenge_points()
    _cue("reward" if _challenge_points() > 0 else "hit")

func _option_box(index: int) -> Rect2:
    return Rect2(108, 244 + index * 83, 904, 74)

func _field_label(box: Rect2, label: String, size_value: int, ink: Color) -> void:
    # Fit long unbroken tokens as well as prose in the shared logical viewport.
    var font: Font = ThemeDB.fallback_font
    var flags: int = TextServer.BREAK_MANDATORY | TextServer.BREAK_WORD_BOUND | TextServer.BREAK_ADAPTIVE
    while size_value > 10:
        var bounds: Vector2 = font.get_multiline_string_size(label, HORIZONTAL_ALIGNMENT_LEFT, box.size.x, size_value, -1, flags)
        if bounds.y <= box.size.y and bounds.x <= box.size.x:
            break
        size_value -= 1
    var origin: Vector2 = box.position + Vector2(0, font.get_ascent(size_value))
    draw_multiline_string(font, origin, label, HORIZONTAL_ALIGNMENT_LEFT, box.size.x, size_value, -1, ink, flags)

func _draw_challenge() -> void:
    var answered: bool = challenge_answer >= 0
    var paper: Color = Color("#f1f2ed")
    draw_style_box(_panel(_ink(1), _ink(3, 0.55), 20), Rect2(68, 36, 984, 648))
    _diamond(Vector2(118, 79), 11, _ink(4))
    _text(Vector2(145, 85), "JEEVES     /     FIELD CHALLENGE", 15, _ink(4))
    _text(Vector2(747, 85), "J   ·   Guide         H   ·   Resume", 16, _ink(3))
    _field_label(Rect2(108, 103, 904, 54), challenge.title, 27, paper)
    _field_label(Rect2(108, 165, 904, 74), challenge.prompt, 19, _ink(3))
    for index: int in range(3):
        var rect: Rect2 = _option_box(index)
        var top: float = rect.position.y
        var right: bool = answered and index == int(challenge.correct)
        var chosen: bool = challenge_answer == index
        var accent: Color = _ink(3) if right else _ink(5) if chosen else _ink(4)
        draw_style_box(_panel(_ink(0), accent if right or chosen else _ink(2), 10), rect)
        draw_circle(Vector2(147, top + 37), 18, accent)
        _text(Vector2(142, top + 43), str(index + 1), 17, _ink(0))
        _field_label(Rect2(188, top + 13, 688, 49), challenge.options[index], 17, paper)
        if right or chosen:
            _text(Vector2(896, top + 43), "CORRECT" if right else "YOUR PICK", 15, accent)
    var heading: String = "HINT     /     One attempt per run"
    if answered:
        heading = "CORRECT     /     +250 points" if _challenge_points() else "MISSED     /     Restart to try again"
    _text(Vector2(108, 523), heading, 16, _ink(4))
    _field_label(Rect2(108, 538, 904, 87), challenge.explanation if answered else challenge.hint, 16, paper)
    var help: String = "Press 1, 2 or 3 or click an answer. A correct pick earns 250 points."
    if answered:
        help = "Run score    %d pts        ·        H   Resume        ·        R   Restart" % score
    _text(Vector2(108, 651), help, 16, _ink(3))
'''

_CHECK_AWARD = '''    var paused_time: float = float(game.elapsed)
    if game.challenge.is_empty() or game.challenge_answer != -1 or game.challenge_open:
        _fail("missing or invalid field challenge")
        return
    var correct: int = int(game.challenge.correct)
    var right: String = "forge_weapon_%d" % (correct + 1)
    var wrong: String = "forge_weapon_%d" % ((correct + 1) % 3 + 1)
    var before: int = int(game.score)
    await _records_action("forge_challenge")
    if not game.challenge_open:
        _fail("field challenge did not open from the guide")
        return
    await _records_action("forge_courier")
    await _records_action(right)
    await _records_action(wrong)
    await _records_action(right)
    if game.challenge_answer != correct or game.score != before + 250 or not game.expedition_choice.is_empty():
        _fail("field challenge did not isolate input or award exactly once")
        return
    await _records_action("forge_challenge")
    if game.challenge_open or not game.paused:
        _fail("field challenge did not return to the paused guide")
        return'''

_CHECK_RESTART = '''    if game.challenge_answer != -1 or game.challenge_open or game.score != 0:
        _fail("restart did not clear field challenge")
        return
    if not game.paused:
        await _records_action("forge_pause")
    await _click_challenge(Vector2(767, 156))
    if not game.challenge_open:
        _fail("field challenge pointer did not open the tab")
        return
    await _click_challenge(Vector2(560, 281 + 83 * ((correct + 1) % 3)))
    await _records_action(right)
    if game.challenge_answer != (correct + 1) % 3 or game.score != 0:
        _fail("missed challenge allowed another attempt")
        return
    await _click_challenge(Vector2(795, 81))
    if game.challenge_open or not game.paused:
        _fail("field challenge pointer did not return to the guide")
        return
    await _click_challenge(Vector2(767, 156))
    await _click_challenge(Vector2(940, 81))
    if game.challenge_open or game.paused:
        _fail("field challenge pointer did not resume play")
        return
    receipt["challenge_pointer_verified"] = true
    receipt["challenge_verified"] = true
    receipt["pause_verified"] = true'''

_CLICK = '''
func _click_challenge(point: Vector2) -> void:
    for pressed: bool in [true, false]:
        var event: InputEventMouseButton = InputEventMouseButton.new()
        event.button_index = MOUSE_BUTTON_LEFT
        event.pressed = pressed
        event.position = game.world_to_screen(point)
        root.push_input(event, true)
        await physics_frame
'''
