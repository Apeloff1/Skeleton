"""Godot 4 player for the same immutable Quest story as the browser game."""

PROJECT = """config_version=5

[application]
config/name="Lanternwake"
run/main_scene="res://main.tscn"
[display]
window/size/viewport_width=1120
window/size/viewport_height=720
window/size/window_width_override=1008
window/size/window_height_override=648
window/stretch/mode="canvas_items"
window/stretch/aspect="keep"
[rendering]
renderer/rendering_method="gl_compatibility"
renderer/rendering_method.mobile="gl_compatibility"
"""

SCENE = """[gd_scene load_steps=2 format=3]

[ext_resource type="Script" path="res://main.gd" id="1"]

[node name="Lanternwake" type="Control"]
layout_mode = 3
anchors_preset = 15
anchor_right = 1.0
anchor_bottom = 1.0
grow_horizontal = 2
grow_vertical = 2
script = ExtResource("1")
"""

GODOT = r'''extends Control

const INK = Color("#fff4df")
const DIM = Color("#c5c4dd")
const NIGHT = Color("#101125")
const CARD = Color("#1c1d34")
var game: Dictionary
var choices: Array = []
var state: Dictionary
var labels: Dictionary = {}
var answers: Array[Button] = []
var back: Button
var accent: Color
var ready_to_play := false


func _ready():
    var source = JSON.parse_string(FileAccess.get_file_as_string("res://game.json"))
    if not source is Dictionary or not source.has("chapters"):
        _text("error", 40, 40, 900, 26).text = "Extract game.json beside main.gd to open this project."
        return
    game = source
    accent = Color(game.colors[4])
    _text("mark", 40, 23, 500, 14, accent).text = "JEEVES    /    QUEST"
    _text("title", 40, 43, 450, 32).text = game.title
    _text("city", 52, 388, 420, 19, accent).text = game.city.to_upper()
    _text("loadout", 52, 427, 419, 18, DIM).text = game.role + "   /   " + game.cargo
    _text("gauges", 52, 477, 445, 20)
    _text("mission", 52, 528, 419, 17, DIM)
    _text("stats", 52, 607, 445, 20, accent)
    _text("time", 540, 119, 515, 15, accent)
    _text("where", 540, 150, 515, 27)
    _text("response", 540, 200, 515, 17, accent)
    _text("prompt", 540, 279, 515, 21)
    _text("final", 540, 438, 515, 20, DIM)
    for i in 2:
        answers.append(_button(540, 419 + i * 87, 510, 75, pick.bind(i)))
    back = _button(540, 604, 246, 42, rewind)
    back.text = "Undo   U / Y"
    _button(804, 604, 246, 42, reset).text = "Restart   R / X"
    _text("keys", 40, 676, 1080, 16, DIM).text = "Pick 1 or 2  ·  Gamepad A or B  ·  Earn 16 trust for extra fuel  ·  Each missing fuel costs 10 points"
    ready_to_play = true
    refresh()


func _text(key: String, x: int, y: int, width: int, font_size: int, color := INK) -> Label:
    var label := Label.new()
    label.position = Vector2(x, y)
    label.size.x = width
    label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
    label.add_theme_font_size_override("font_size", font_size)
    label.add_theme_color_override("font_color", color)
    labels[key] = label
    add_child(label)
    return label


func _button(x: int, y: int, w: int, h: int, action: Callable) -> Button:
    var button := Button.new()
    button.position = Vector2(x, y)
    button.size = Vector2(w, h)
    button.focus_mode = Control.FOCUS_NONE
    button.add_theme_font_size_override("font_size", 18)
    for kind in ["normal", "hover", "pressed", "disabled"]:
        var panel := StyleBoxFlat.new()
        panel.bg_color = Color("#292c49") if kind != "pressed" else Color("#4f4567")
        panel.border_color = accent if kind == "hover" else Color("#484966")
        panel.set_border_width_all(2)
        panel.set_corner_radius_all(10)
        button.add_theme_stylebox_override(kind, panel)
    button.pressed.connect(action)
    add_child(button)
    return button


func _input(event):
    if not ready_to_play or not event.is_pressed() or event.is_echo():
        return
    if event is InputEventKey:
        match event.keycode:
            KEY_1, KEY_KP_1: pick(0)
            KEY_2, KEY_KP_2: pick(1)
            KEY_U: rewind()
            KEY_R: reset()
    elif event is InputEventJoypadButton:
        match event.button_index:
            JOY_BUTTON_A: pick(0)
            JOY_BUTTON_B: pick(1)
            JOY_BUTTON_Y: rewind()
            JOY_BUTTON_X: reset()


func pick(n: int):
    if choices.size() < game.chapters.size() and n in [0, 1]:
        choices.append(n)
        refresh()


func rewind():
    if choices.size():
        choices.pop_back()
        refresh()


func reset():
    choices.clear()
    refresh()


func refresh():
    state = game.start.duplicate()
    state.merge({"rescues": 0, "ending": "", "last": ""})
    var tokens := []
    for i in choices.size():
        var chapter = game.chapters[i]
        var a = chapter.answers[choices[i]]
        var before = state[a.ally]
        state.last = a.result
        state[a.ally] += a.trust
        state.fuel += a.fuel
        if before < 16 and state[a.ally] >= 16:
            state.fuel += 1
            state.last += " " + a.ally.capitalize() + " shares a fuel flask."
        if state.fuel < 0:
            state.rescues -= state.fuel
            state.fuel = 0
            state.last += " The tug crew tows you clear."
        tokens.append("choice:" + chapter.id + ":" + a.id)
    var index := choices.size()
    var done: bool = index == game.chapters.size()
    if done:
        for route in game.routes:
            if route.requires.all(func(token): return token in tokens):
                state.ending = route.id
                break
    var target = game.settings.objective
    var bonus := 25 if state.ending == target else 0
    state.score = maxi(0, int(40 + state.rue + state.ivo + 3 * state.fuel - 10 * state.rescues + bonus))
    labels.gauges.text = "Rue   %d      /      Ivo   %d      /      Fuel   %d" % [state.rue, state.ivo, state.fuel]
    labels.stats.text = "%d points     ·     %d fuel shortfalls" % [state.score, state.rescues]
    labels.mission.text = "Explore all four endings." if target == "free" else "Aim for %s to earn 25 bonus points." % game.endings[target].name
    labels.response.text = state.last
    labels.final.visible = done
    back.disabled = choices.is_empty()
    for b in answers:
        b.visible = not done
    if done:
        var epilogue = game.endings[state.ending]
        labels.time.text = "EPILOGUE"
        labels.where.text = epilogue.name
        labels.prompt.text = epilogue.line
        var leader := "Rue and Ivo agree to share the helm."
        if state.rue != state.ivo:
            leader = "Rue draws a new map in your honor." if state.rue > state.ivo else "Ivo names the first orchard after you."
        labels.final.text = "%s\n\nFinal score · %d" % [leader, state.score]
    else:
        var c = game.chapters[index]
        labels.time.text = "CHAPTER %d / %d      ·      %02d:%02d      ·      %s" % [index + 1, game.chapters.size(), 16 + floori(index * 0.5), 30 * (index % 2), c.speaker.to_upper()]
        labels.where.text = c.name
        labels.prompt.text = c.line
        for j in 2:
            var a = c.answers[j]
            var fuel = ("+" if a.fuel >= 0 else "") + str(int(a.fuel))
            answers[j].text = "%d   %s\n%s +%d   ·   Fuel %s%s" % [j + 1, a.label, a.ally.capitalize(), a.trust, fuel, "   ·   Skilled" if a.trained else ""]
    queue_redraw()


func _draw():
    draw_rect(Rect2(0, 0, 1120, 720), NIGHT)
    if not ready_to_play:
        return
    draw_rect(Rect2(30, 100, 460, 560), CARD)
    draw_rect(Rect2(515, 100, 565, 560), CARD)
    var colors = game.colors
    var dark := Color(colors[0])
    var mid := Color(colors[1])
    var sun := Color(colors[2])
    var rock := Color(colors[3])
    var progress: float = float(choices.size()) / game.chapters.size()
    var rng := RandomNumberGenerator.new()
    rng.seed = int(game.settings.seed)
    for row in 88:
        var color := dark.lerp(mid, row / 42.0) if row <= 42 else mid.lerp(sun, (row - 42) / 46.0)
        draw_rect(Rect2(30, 100 + row * 3, 460, 3), color)
    for i in 70:
        draw_circle(Vector2(rng.randi_range(32, 488), rng.randi_range(101, 205)), 1, INK)
    draw_circle(Vector2(360 - 100 * progress, 167 + 70 * progress), 34, INK)
    for i in 8:
        var x := 30 + 57 * i
        draw_colored_polygon(PackedVector2Array([Vector2(x,364), Vector2(x+28, rng.randi_range(251,313)), Vector2(x+57,364)]), Color(rock, 0.55))
    draw_colored_polygon(PackedVector2Array([Vector2(178,275), Vector2(288,348), Vector2(380,275)]), rock)
    for x in range(190, 364, 15):
        var t := rng.randi_range(18, 50)
        draw_rect(Rect2(x, 275-t, 15, t), NIGHT)
        for y in range(6,t,8):
            draw_rect(Rect2(x+5, 275-y, 3, 4), sun)
    draw_rect(Rect2(305, 202, 15, 75), NIGHT)
    draw_rect(Rect2(300, 203, 25, 8), sun)
    draw_line(Vector2(178,275), Vector2(380,275), accent, 3)
    var airship := Vector2(91 + progress * 145, 184 - sin(progress * PI)*25)
    for x in [-17,0,17]:
        draw_line(airship+Vector2(x,0), airship+Vector2(x,34), rock, 2)
    for x in range(-40,41,8):
        var half := sqrt(1.0 - x*x / 1764.0)*18.0
        draw_rect(Rect2(airship.x+x-3, airship.y-half, 7, half*2), sun if x%16 == 0 else accent)
    draw_rect(Rect2(airship+Vector2(-22,28), Vector2(46,10)), rock)
    draw_circle(airship+Vector2(22,26), 4, INK)
'''
