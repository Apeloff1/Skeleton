extends Node2D

# A chart step is one turn. Animation interpolates the view only.
const WALK_TIME := 0.16
const TILE_PIXELS := 16.0
const MINT := Color("9cfad8")
const GOLD := Color("ffe79c")
const WHITE := Color("f8faff")
var campaign: Dictionary
var level: Dictionary
var stage: int
var bank: int
var state: Dictionary
var steps: Array[Dictionary] = []
var trail := false
var columns: int
var rows: int
var palette: Array[Color] = []
var unit: float
var origin: Vector2
var actor := AnimatedSprite2D.new()
var hero_name: String
var walk_from := Vector2.ZERO
var walking := 0.0
var exit_index := 0
var stick := Vector2.ZERO
var held := 0
var holding := ""
var repeat_time := 0.0

func _ready() -> void:
    campaign = JSON.parse_string(FileAccess.get_file_as_string("res://campaign.json"))
    columns = int(campaign.width)
    rows = int(campaign.height)
    unit = floorf(minf(906.0 / columns, 452.0 / rows))
    origin = Vector2((960 - columns * unit) / 2, 91).round()
    for color in campaign.colors:
        palette.append(Color(color))
    get_window().focus_exited.connect(release_controls)
    Input.joy_connection_changed.connect(func(_device: int, connected: bool):
        if not connected:
            release_controls()
    )
    build_actor()
    begin(int(campaign.start), 0)

func build_actor() -> void:
    var hero: Dictionary = JSON.parse_string(FileAccess.get_file_as_string("res://hero.json"))
    hero_name = hero.title
    var sheet: Texture2D
    if ResourceLoader.exists("res://hero.png"):
        sheet = load("res://hero.png")
    else:
        # Also run directly from a freshly extracted project, before editor import.
        var img := Image.new()
        var error := img.load_png_from_buffer(FileAccess.get_file_as_bytes("res://hero.png"))
        if error != OK:
            push_error("Unable to read the hero sprite sheet")
            return
        sheet = ImageTexture.create_from_image(img)
    var clips := SpriteFrames.new()
    clips.remove_animation("default")
    for anim in hero.animations:
        clips.add_animation(anim)
        clips.set_animation_speed(anim, 10.0)
        clips.set_animation_loop(anim, true)
        for frame_id in hero.animations[anim]:
            var frame: Array = hero.frames[frame_id]
            var rect: Array = frame[0]
            var image := AtlasTexture.new()
            image.atlas = sheet
            image.region = Rect2(rect[0], rect[1], rect[2], rect[3])
            image.filter_clip = true
            # SpriteFrames duration is relative to 10 frames per second.
            clips.add_frame(anim, image, float(frame[1]) / 100.0)
    actor.name = "Hero"
    actor.sprite_frames = clips
    actor.texture_filter = CanvasItem.TEXTURE_FILTER_NEAREST
    # Each logical 16px sprite pixel occupies a whole number of display pixels,
    # including when the source atlas was exported at 2x, 3x or 4x.
    var frame_size := clips.get_frame_texture("idle", 0).get_width()
    actor.scale = Vector2.ONE * (TILE_PIXELS * floorf(unit / TILE_PIXELS) / frame_size)
    add_child(actor)

func center(cell: int) -> Vector2:
    return (origin + (Vector2(cell % columns, floori(float(cell) / columns)) + Vector2.ONE * 0.5) * unit).round()

func release_controls() -> void:
    held = 0
    holding = ""
    stick = Vector2.ZERO

func rest() -> void:
    walking = 0.0
    release_controls()
    exit_index = 0
    actor.position = center(state.pos)
    actor.play("idle")
    queue_redraw()

func begin(number: int, score: int) -> void:
    stage = number
    level = campaign.chapters[number]
    bank = score
    state = {"pos": int(level.route[0]), "fuel": int(level.fuel), "points": bank,
        "light": false, "loot": [], "end": ""}
    steps.clear()
    trail = false
    rest()

func choose(n: int) -> void:
    if state.end == "next" and n >= 0 and n < level.exits.size():
        begin(int(level.exits[n]), state.points)

func undo() -> void:
    if not steps.is_empty():
        state = steps.pop_back()
        rest()

func move(delta: int) -> void:
    if state.end == "next":
        exit_index = posmod(exit_index + signi(delta), level.exits.size())
        queue_redraw()
        return
    if state.end != "" or (absi(delta) != 1 and absi(delta) != columns):
        return
    var dest: int = state.pos + delta
    if dest < 0 or dest >= columns * rows or absi(dest % columns - state.pos % columns) > 1:
        return
    if level.tiles[dest] == 2:
        return
    steps.append(state.duplicate(true))
    actor.play("west" if delta == -1 else "east" if delta == 1 else "north" if delta < 0 else "south")
    walk_from = center(state.pos)
    actor.position = walk_from
    walking = WALK_TIME
    state.pos = dest
    state.fuel = maxi(0, state.fuel - (3 if level.storms.has(float(dest)) else 1))
    if dest == level.signal and not state.light:
        state.light = true
        state.points += 100
    if level.coins.has(float(dest)) and not state.loot.has(dest):
        state.loot.append(dest)
        state.points += 50
    if dest == level.route[-1] and state.light:
        state.points += 200 + state.fuel
        state.end = "won" if level.exits.is_empty() else "next"
    elif state.fuel == 0:
        state.end = "lost"
    if state.end != "":
        release_controls()
    queue_redraw()

func _process(delta: float) -> void:
    if held != 0:
        repeat_time -= delta
        if repeat_time <= 0.0:
            repeat_time = WALK_TIME
            move(held)
    if walking > 0.0:
        walking = maxf(0.0, walking - delta)
        var t := 1.0 - walking / WALK_TIME
        actor.position = walk_from.lerp(center(state.pos), t).round()
        if walking == 0.0:
            actor.play("idle")

func press(direction: int, source: String) -> void:
    held = direction
    holding = source
    repeat_time = 0.35
    move(direction)

func _input(event: InputEvent) -> void:
    if event is InputEventKey:
        if event.echo:
            return
        var keys := {KEY_LEFT: -1, KEY_A: -1, KEY_RIGHT: 1, KEY_D: 1,
            KEY_UP: -columns, KEY_W: -columns, KEY_DOWN: columns, KEY_S: columns}
        if keys.has(event.keycode):
            if event.pressed:
                press(keys[event.keycode], "key")
            elif holding == "key" and held == keys[event.keycode]:
                release_controls()
            return
        if not event.pressed:
            return
        match event.keycode:
            KEY_U: undo()
            KEY_H: trail = not trail
            KEY_R: begin(stage, bank)
            KEY_N: begin(int(campaign.start), 0)
            KEY_1, KEY_2, KEY_3: choose(event.keycode - KEY_1)
            KEY_SPACE, KEY_ENTER: choose(exit_index)
    elif event is InputEventJoypadButton:
        var dpad := {JOY_BUTTON_DPAD_LEFT: -1, JOY_BUTTON_DPAD_RIGHT: 1,
            JOY_BUTTON_DPAD_UP: -columns, JOY_BUTTON_DPAD_DOWN: columns}
        if dpad.has(event.button_index):
            var direction: int = dpad[event.button_index]
            if event.pressed:
                press(direction, "dpad")
            elif holding == "dpad" and held == direction:
                release_controls()
        elif event.pressed:
            match event.button_index:
                JOY_BUTTON_A: choose(exit_index)
                JOY_BUTTON_B: undo()
                JOY_BUTTON_Y: trail = not trail
                JOY_BUTTON_X: begin(stage, bank)
                JOY_BUTTON_START: begin(int(campaign.start), 0)
    elif event is InputEventJoypadMotion:
        match event.axis:
            JOY_AXIS_LEFT_X: stick.x = event.axis_value
            JOY_AXIS_LEFT_Y: stick.y = event.axis_value
            _: return
        var strength := maxf(absf(stick.x), absf(stick.y))
        if strength < 0.42 and holding == "stick":
            release_controls()
        elif strength >= 0.62:
            var dir := signi(roundi(stick.x)) if absf(stick.x) > absf(stick.y) else signi(roundi(stick.y)) * columns
            if holding != "stick" or held != dir:
                press(dir, "stick")
        return
    else:
        return
    queue_redraw()

func block(at: Vector2, x: int, y: int, width: int, height: int, color: Color):
    draw_rect(Rect2(at + Vector2(x, y) * unit / 32.0, Vector2(width, height) * unit / 32.0), color)

func label(text: String, x: int, y: int, size: int, color: Color, width := 904, align := HORIZONTAL_ALIGNMENT_LEFT) -> void:
    var font := ThemeDB.fallback_font
    while size > 13 and font.get_string_size(text, align, -1, size).x > width:
        size -= 1
    draw_string(font, Vector2(x, y), text, align, width, size, color)

func _draw() -> void:
    draw_rect(Rect2(0, 0, 960, 720), Color("0a1822"))
    label(campaign.title, 27, 37, 26, WHITE, 545)
    label("Chart %d    /    %s" % [stage + 1, level.objective], 27, 70, 18, MINT)
    label("%d fuel     %d/%d gems     %d pts" % [state.fuel, state.loot.size(), level.coins.size(), state.points],
        583, 37, 19, GOLD, 350, HORIZONTAL_ALIGNMENT_RIGHT)
    for i in range(rows * columns):
        var at := origin + Vector2(i % columns, floori(float(i) / columns)) * unit
        block(at, 0, 0, 33, 33, palette[0])
        if level.tiles[i] == 2:
            block(at, 4 + i % 6, 14, 9, 2, palette[1])
            block(at, 13 + i % 6, 12, 7, 2, palette[1])
            continue
        block(at, 1, 1, 31, 31, palette[1])
        block(at, 1, 1, 31, 28, palette[2])
        block(at, 1, 1, 31, 2, palette[3])
        if trail and level.route.has(float(i)):
            block(at, 13, 13, 6, 6, GOLD)
        if level.storms.has(float(i)):
            for x in [4, 13, 22]:
                block(at, x, 11, 6, 11, Color("bb2e44"))
                block(at, x+2, 7, 2, 11, Color("ff9284"))
        if level.coins.has(float(i)) and not state.loot.has(i):
            var diamond := PackedVector2Array()
            for point in [Vector2(16, 6), Vector2(25, 15), Vector2(16, 24), Vector2(7, 15)]:
                diamond.append(at + point * unit / 32.0)
            draw_colored_polygon(diamond, Color("ffb6eb"))
        if i == level.signal and not state.light:
            block(at, 7, 21, 18, 4, Color("794a23"))
            block(at, 14, 8, 4, 14, GOLD)
            block(at, 8, 5, 16, 11, Color("f0af31"))
            block(at, 11, 7, 10, 7, GOLD)
        if i == level.route[-1]:
            block(at, 6, 4, 20, 22, MINT)
            block(at, 10, 9, 12, 18, palette[0])
            if not state.light:
                block(at, 6, 14, 20, 3, MINT)
    var hint := "Gate open. Reach the mint arch." if state.light else "Collect the gold beacon, then reach the mint gate."
    if state.end == "won":
        hint = "Campaign complete! Press N or Start for a new run."
    elif state.end == "lost":
        hint = "Out of fuel. Undo your last turn or retry this chart."
    elif state.end == "next":
        hint = "Choose a route with arrows or D-pad. Press Enter or A to travel."
        for i in range(level.exits.size()):
            var chapter: Dictionary = campaign.chapters[int(level.exits[i])]
            var selected := i == exit_index
            if selected:
                draw_rect(Rect2(26, 578 + 23*i, 908, 23), Color("234651"))
            label("%d    %s" % [i + 1, chapter.objective], 33, 596 + 23*i, 17, GOLD if selected else MINT, 890)
    else:
        label("Diamonds +50 pts    /    Red storms cost 3 fuel    /    Beacon +100 pts", 28, 598, 16, WHITE)
    label(hint, 28, 570, 19, GOLD, 652)
    label(hero_name, 690, 570, 18, MINT, 243, HORIZONTAL_ALIGNMENT_RIGHT)
    label("Move   Arrows, WASD, D-pad or left stick          Select   Enter, Space, A or route number", 28, 672, 17, WHITE)
    label("Trail   H or Y          Undo   U or B          Retry chart   R or X          New run   N or Start", 28, 700, 16, MINT)
