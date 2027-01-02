"""Godot player shipped as editable source in a Signal Deep project."""

HELP = """
GODOT 4
Import project.godot and press F5. Use arrows, WASD, the D-pad or click a tile.
H shows a safe route from the entrance. U undoes a move, R retries the room.
Gamepad A toggles the route, B undoes, Y retries. N restarts at the first room.
Y redoes one move. Use [ and ] to jump between visited room entrances.
End jumps to the latest move. Taking a different route replaces later moves.
F2 saves through the current move. F3 opens a run for this exact expedition.
You can exchange run JSON files with the included browser player. Open design
in Skeleton also reads them. Changes to the settings start a new run.
When exporting in Godot, include expedition.json and run.json as non-resources.
The browser player contains its own data. Editing Godot files will not change it.
"""

PROJECT = """config_version=5

[application]
config/name="Signal Deep"
run/main_scene="res://main.tscn"

[display]
window/size/viewport_width=1140
window/size/viewport_height=700
window/size/window_width_override=1026
window/size/window_height_override=630
window/stretch/mode="viewport"
window/stretch/aspect="keep"

[rendering]
renderer/rendering_method="gl_compatibility"
environment/defaults/default_clear_color=Color(0.023,0.05,0.08,1)
"""

SCENE = """[gd_scene load_steps=2 format=3]

[ext_resource path="res://main.gd" type="Script" id="1"]
[node name="SignalDeep" type="Control"]
layout_mode = 3
anchors_preset = 15
anchor_right = 1.0
anchor_bottom = 1.0
grow_horizontal = 2
grow_vertical = 2
script = ExtResource("1")
"""

SCRIPT = r'''extends Control

const GOLD = Color("#ffcb6a")
const INK = Color("#081420")
const FAINT = Color("#a5bace")
const HURT = Color("#ff866e")
const TEXT = Color("#e0f0fd")

var game: Dictionary
var initial: Dictionary
var room: Dictionary
var task: Dictionary
var state: Dictionary
var bank := 0
var index := 0
var entrance := 0
var moves := ""
var message := ""
var trail := false
var recording := ""
var entrances := []
var route := {}
var offsets := {}
var w: int
var h: int
var pitch: float
var origin: Vector2
var glow: Color
var wall: Color
var dialog: FileDialog
var info: Label
var undo_button: Button
var redo_button: Button
var latest_button: Button
var previous_button: Button
var next_button: Button

func matches_project(world, doc, project: String) -> bool:
    # Validate the embedded run independently of itself before using it as
    # the reference for future saves. JSON numbers in Godot are floats.
    if typeof(world) != TYPE_DICTIONARY or typeof(world.get("settings")) != TYPE_DICTIONARY:
        return false
    if typeof(doc) != TYPE_DICTIONARY or doc.size() != 4 or doc.get("project") != project:
        return false
    if doc.get("schema") != "skeleton.expedition.run.v1" or typeof(doc.get("moves")) != TYPE_STRING:
        return false
    var expected := {"contract":"classic"}
    for key in world.settings:
        var value = world.settings[key]
        expected[key] = str(int(value)) if key in ["rooms","seed","signal"] else value
    return typeof(doc.get("settings")) == TYPE_DICTIONARY and doc.settings == expected

func _ready():
    var raw := FileAccess.get_file_as_string("res://expedition.json")
    var world = JSON.parse_string(raw)
    var start = JSON.parse_string(FileAccess.get_file_as_string("res://run.json"))
    if not matches_project(world, start, raw.sha256_text()):
        var error := Label.new()
        error.text = "Missing or changed expedition. Extract the complete project again."
        add_child(error)
        set_process_input(false)
        return
    game = world
    initial = start
    w = int(game.width)
    h = int(game.height)
    offsets = {"U":-w, "D":w, "L":-1, "R":1}
    pitch = floor(min(742.0 / w, 520.0 / h))
    origin = Vector2(400, 356) - Vector2(w, h) * pitch / 2.0
    glow = Color(game.accent)
    wall = Color(game.wall)
    dialog = FileDialog.new()
    dialog.access = FileDialog.ACCESS_FILESYSTEM
    dialog.filters = PackedStringArray(["*.json ; Signal Deep run"])
    dialog.file_selected.connect(file_selected)
    add_child(dialog)
    info = Label.new()
    info.position = Vector2(817, 234)
    info.size = Vector2(276, 164)
    info.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
    info.add_theme_color_override("font_color", TEXT)
    add_child(info)
    button("Trail   H", 0, 0, toggle)
    undo_button = button("Undo   U", 1, 0, undo)
    button("Retry   R", 0, 1, retry)
    button("Restart   N", 1, 1, restart)
    button("Save   F2", 0, 2, choose.bind(true))
    button("Open   F3", 1, 2, choose.bind(false))
    redo_button = button("Redo   Y", 0, 3, redo)
    latest_button = button("Latest   End", 1, 3, latest)
    previous_button = button("Prev room   [", 0, 4, jump_room.bind(-1))
    next_button = button("Next room   ]", 1, 4, jump_room.bind(1))
    restart()
    if not restore(start):
        message = "Invalid checkpoint"
    refresh()

func button(title: String, col: int, row: int, action: Callable) -> Button:
    var b := Button.new()
    b.position = Vector2(817 + col * 143, 448 + row * 41)
    b.size = Vector2(134, 37)
    b.focus_mode = Control.FOCUS_NONE
    b.text = title
    b.pressed.connect(action)
    add_child(b)
    return b

func enter(number: int, points: int):
    index = number
    bank = points
    entrance = moves.length()
    room = game.rooms[number]
    if number == entrances.size():
        entrances.append(entrance)
    task = room.get("contract", {})
    state = {"pos":int(room.start), "left":int(room.turns), "hp":100, "score":bank,
        "key":false, "taken":{}, "end":"", "haul":0, "phase":0, "signal":int(task.get("start_signal",0))}
    var cursor: int = state.pos
    route = {}
    route[cursor] = true
    for direction in room.route:
        cursor += int(offsets[direction])
        route[cursor] = true
    message = "Chamber online"

func objective_met() -> bool:
    match task.get("kind",""):
        "salvage_rush": return state.haul >= task.target
        "high_optical": return state.signal >= task.target
        "boss_only": return state.phase == task.target
    return true

func advance(dir: String) -> bool:
    if not state["end"].is_empty() or not offsets.has(dir):
        return false
    var p: int = state.pos + offsets[dir]
    if p < 0 or p >= w*h or abs(p%w - state.pos%w) > 1 or room.tiles[p] == 1:
        message = "Wall ahead"
        return false
    if p == room.exit and (not state.key or not objective_met()):
        message = "Finish the objective" if state.key else "Rune required"
        return false
    if recording.substr(moves.length(), 1) != dir:
        recording = moves + dir
        entrances.resize(index + 1)
    moves += dir
    state.pos = p
    state.left -= 1
    message = "Scanning"
    if p == room.rune and not state.key:
        state.key = true
        message = "Rune collected"
    var fresh: bool = not state.taken.has(p)
    var hit := 0
    if room.tiles[p] == 2:
        hit = int(room.spikes)
    elif fresh:
        hit = int(room.enemies.get(str(p), 0))
    var kind: String = task.get("kind", "")
    if kind == "boss_only":
        var seal: int = task.cells.find(float(p))
        if seal == state.phase:
            state.phase += 1
            message = "Seal %d broken" % state.phase
        elif seal > state.phase:
            hit = int(task.backlash)
    state.hp = maxi(0, state.hp-hit)
    if hit > 0:
        message = "-%d HP" % hit
    if hit > 0 and kind == "no_damage":
        state["end"] = "Contract failed"
    elif state.hp == 0:
        state["end"] = "Suit offline"
    if not state["end"].is_empty():
        message = "Undo or retry"
        return true
    if fresh:
        state.taken[p] = true
        if kind == "high_optical" and task.cells.has(float(p)):
            state.signal = mini(100, state.signal + int(task.gain))
            message = "Signal boosted"
        if room.loot.has(str(p)):
            var gain := int(room.loot[str(p)])
            state.score += gain
            state.haul += gain
            message = "+%d salvage" % gain
    if p == room.exit:
        state.score += int(room.chest) + int(task.get("bonus", 0))
        if index+1 < game.rooms.size():
            enter(index+1, state.score)
        else:
            state["end"] = "Extracted"
            message = "Final score %d" % state.score
    elif state.left == 0:
        state["end"] = "Out of moves"
        message = "Undo or retry"
    return true

func restart():
    recording = ""
    entrances = []
    moves = ""
    enter(0, 0)
    refresh()

func retry():
    moves = moves.left(entrance)
    enter(index, bank)
    refresh()

func seek_move(target: int, note: String):
    if target < 0 or target > recording.length():
        return
    # Only seek within an accepted move log. Rebuild pickups and room scores.
    if replay(recording.left(target)):
        message = note
        refresh()

func undo():
    seek_move(moves.length() - 1, "Move undone")

func redo():
    if moves.length() < recording.length():
        advance(recording.substr(moves.length(), 1))
        refresh()

func latest():
    seek_move(recording.length(), "Latest move")

func jump_room(delta: int):
    var number := index + delta
    if number >= 0 and number < entrances.size():
        seek_move(entrances[number], "Room entrance")

func toggle():
    trail = not trail
    refresh()

func choose(saving: bool):
    dialog.file_mode = FileDialog.FILE_MODE_SAVE_FILE if saving else FileDialog.FILE_MODE_OPEN_FILE
    dialog.title = "Save a new run" if saving else "Open a run"
    dialog.current_file = "Signal-Deep-%d-%d.json" % [game.settings.seed, moves.length()] if saving else ""
    dialog.popup_centered_ratio(0.72)

func file_selected(path: String):
    if path.get_extension().to_lower() != "json":
        message = "Choose a JSON file"
    elif dialog.file_mode == FileDialog.FILE_MODE_SAVE_FILE:
        if FileAccess.file_exists(path):
            message = "Choose a new name"
        else:
            var file := FileAccess.open(path, FileAccess.WRITE)
            message = "Save failed"
            if file:
                file.store_string(JSON.stringify(snapshot()))
                file.flush()
                if file.get_error() == OK:
                    message = "Run saved"
                file.close()
    else:
        var file := FileAccess.open(path, FileAccess.READ)
        message = "Cannot open this run"
        if file and file.get_length() > 0 and file.get_length() <= 16384:
            if restore(JSON.parse_string(file.get_as_text())):
                message = "Run restored"
            else:
                message = "Different or invalid run"
    refresh()

func snapshot() -> Dictionary:
    var doc := initial.duplicate(true)
    doc.moves = moves
    return doc

func replay(path: String) -> bool:
    moves = ""
    enter(0, 0)
    for dir in path:
        if not advance(dir):
            return false
    return true

func restore(doc) -> bool:
    if typeof(doc) != TYPE_DICTIONARY or doc.size() != 4 or typeof(doc.get("moves")) != TYPE_STRING:
        return false
    if doc.moves.length() > 8192 or doc.get("schema") != initial.schema or doc.get("project") != initial.project:
        return false
    if typeof(doc.get("settings")) != TYPE_DICTIONARY or doc.settings != initial.settings:
        return false
    var old := moves
    var saved := recording
    var marks := entrances
    recording = ""
    entrances = []
    if replay(doc.moves):
        refresh()
        return true
    recording = saved
    entrances = marks
    replay(old)
    refresh()
    return false

func _input(e):
    if game.is_empty() or dialog.visible:
        return
    var action := ""
    if e is InputEventKey and e.pressed and not (e.ctrl_pressed or e.alt_pressed or e.meta_pressed):
        action = {KEY_W:"U",KEY_UP:"U",KEY_A:"L",KEY_LEFT:"L",KEY_S:"D",KEY_DOWN:"D",
            KEY_D:"R",KEY_RIGHT:"R",KEY_H:"trail",KEY_U:"undo",KEY_R:"retry",KEY_N:"restart",
            KEY_Y:"redo",KEY_END:"latest",KEY_BRACKETLEFT:"previous",KEY_BRACKETRIGHT:"next",
            KEY_F2:"save",KEY_F3:"load"}.get(e.keycode,"")
        if e.echo and not offsets.has(action):
            return
    elif e is InputEventJoypadButton and e.pressed:
        action = {JOY_BUTTON_DPAD_UP:"U",JOY_BUTTON_DPAD_LEFT:"L",JOY_BUTTON_DPAD_RIGHT:"R",
            JOY_BUTTON_DPAD_DOWN:"D",JOY_BUTTON_A:"trail",JOY_BUTTON_B:"undo",JOY_BUTTON_Y:"retry"}.get(e.button_index,"")
    elif e is InputEventMouseButton and e.button_index == MOUSE_BUTTON_LEFT and e.pressed:
        var pt := Vector2i(((e.position-origin)/pitch).floor())
        if pt.x >= 0 and pt.x < w and pt.y >= 0 and pt.y < h:
            action = str(offsets.find_key(pt.y*w+pt.x-state.pos))
    match action:
        "trail": toggle()
        "undo": undo()
        "redo": redo()
        "latest": latest()
        "previous": jump_room(-1)
        "next": jump_room(1)
        "retry": retry()
        "restart": restart()
        "save": choose(true)
        "load": choose(false)
        "U","D","L","R":
            advance(action)
            refresh()
        _: return
    get_viewport().set_input_as_handled()

func refresh():
    var progress := ""
    match task.get("kind",""):
        "high_optical": progress = "Signal   %d%%" % state.signal
        "boss_only": progress = "Seals   %d / %d" % [state.phase, task.target]
        "salvage_rush": progress = "Loot   %d / %d" % [state.haul, task.target]
        "no_damage": progress = "Suit intact" if state.hp == 100 else "Suit damaged"
        "speedrun": progress = "%d moves left" % state.left
    info.text = "%s\n%s\n\nSpikes cost %d HP. Exit earns %d pts." % [
        task.get("goal","Find the gold rune, then enter the gate."), progress,
        room.spikes, room.chest + task.get("bonus",0)]
    undo_button.disabled = moves.is_empty()
    redo_button.disabled = moves.length() == recording.length()
    latest_button.disabled = redo_button.disabled
    previous_button.disabled = index == 0
    next_button.disabled = index + 1 >= entrances.size()
    queue_redraw()

func label_at(text: String, x: float, y: float, pixels: int, color: Color):
    draw_string(ThemeDB.fallback_font, Vector2(x,y), text, HORIZONTAL_ALIGNMENT_LEFT,-1,pixels,color)

func jewel(at: Vector2, radius: float, color: Color):
    draw_colored_polygon(PackedVector2Array([at+Vector2.UP*radius,at+Vector2.RIGHT*radius,
        at+Vector2.DOWN*radius,at+Vector2.LEFT*radius]),color)

func _draw():
    if game.is_empty():
        return
    draw_rect(Rect2(0,0,1140,700), INK)
    draw_rect(Rect2(790,0,350,700),Color("#142438"))
    label_at("SIGNAL   /   DEEP", 34, 50, 26, glow)
    label_at("ROOM   %02d / %02d     •     %s" % [index+1,game.rooms.size(),room.name], 318, 50, 20, TEXT)
    for i in range(w*h):
        var cell := origin + Vector2(i%w, floor(float(i)/w))*pitch
        var p := cell+Vector2.ONE*pitch/2
        var rect := Rect2(cell+Vector2.ONE, Vector2.ONE*(pitch-2))
        draw_rect(rect,wall if room.tiles[i]==1 else Color("#182a40"))
        if trail and route.has(i):
            draw_rect(rect,glow,false,1.7)
        if i==state.pos:
            draw_circle(p,pitch*.40,glow)
            draw_rect(Rect2(p-Vector2(pitch*.28,pitch*.12),Vector2(pitch*.56,pitch*.24)),INK)
            for side in [-1,1]:
                draw_circle(p+Vector2(side*pitch*.11,0),pitch*.05,TEXT)
        elif i==room.exit:
            draw_rect(rect.grow(-pitch*.19),glow if state.key and objective_met() else FAINT,false,3)
        elif i==room.rune and not state.key:
            jewel(p,pitch*.34,GOLD)
            jewel(p,pitch*.13,INK)
        elif room.tiles[i]==2:
            draw_colored_polygon(PackedVector2Array([p+Vector2(-.32,.22)*pitch,p+Vector2(.32,.22)*pitch,
                p+Vector2(0,-.33)*pitch]),HURT)
        elif task.get("kind")=="boss_only" and task.cells.find(float(i))>=state.phase:
            var seal: int = task.cells.find(float(i))
            label_at(str(seal+1),p.x-6,p.y+7,21,GOLD if seal==state.phase else Color("#cb95ff"))
        elif not state.taken.has(i):
            if task.get("kind")=="high_optical" and task.cells.has(float(i)):
                jewel(p,pitch*.26,Color("#93e7ff"))
            elif room.enemies.has(str(i)):
                for s in [-1,1]:
                    var d := Vector2(.22,s*.22)*pitch
                    draw_line(p-d,p+d,HURT,4,true)
            elif room.loot.has(str(i)):
                draw_circle(p,pitch*.12,GOLD)
    label_at("Diamond   Rune       Circle   Loot       Triangle   Spikes       X   Guard       Square   Exit",33,659,16,FAINT)
    label_at("SALVAGE",818,50,15,glow)
    label_at("%d pts" % state.score,816,92,36,TEXT)
    label_at("%d HP     /     %d moves" % [state.hp,state.left],818,130,20,FAINT)
    draw_rect(Rect2(818,145,274,6),INK)
    draw_rect(Rect2(818,145,2.74*state.hp,6),glow if state.hp>25 else HURT)
    var goal: String = state["end"]
    if goal.is_empty():
        goal = "Find the rune" if not state.key else ("Reach the gate" if objective_met() else "Finish contract")
    label_at(goal,816,209,24,TEXT)
    label_at(message,817,432,18,glow)
    var position := "Move %d / %d" % [moves.length(), recording.length()]
    label_at(position,817,672,16,glow)
    if redo_button.disabled:
        label_at("Arrows, WASD or D-pad to move",817,694,15,FAINT)
    else:
        label_at("New moves replace later steps",817,694,15,GOLD)
'''
