"""Native Tides project. Integer simulation units are millimetres at 30 Hz."""

PROJECT = """config_version=5
[application]
config/name="Tides"
run/main_scene="res://main.tscn"
[display]
window/size/viewport_width=1152
window/size/viewport_height=720
window/stretch/mode="canvas_items"
[physics]
common/physics_ticks_per_second=30
[rendering]
renderer/rendering_method="gl_compatibility"
renderer/rendering_method.mobile="gl_compatibility"
"""
SCENE = """[gd_scene load_steps=2 format=3]

[ext_resource path="res://main.gd" type="Script" id="1"]

[node name="Tides" type="Node3D"]
script = ExtResource("1")
"""

GODOT = r'''extends Node3D

var course: Dictionary
var meshes: Dictionary = {}
var boat: MeshInstance3D
var buoys: Array[Node3D] = []
var camera: Camera3D
var water: MeshInstance3D
var world: WorldEnvironment
var hud: Label
var message: Label
var helm: Label
var meter: ColorRect
var needle: ColorRect
var channel: ColorRect
var action: Button
var watch: Button
var guidance: Button
var pressed: Dictionary = {}
var guide := true
var replaying := false
var tape: Array[Vector2i] = []
var phase := "ready"
var x := 0
var z := 0
var vx := 0
var speed := 0
var lives := 0
var score := 0
var ticks := 0
var gate := 0
var seconds := 0.0

func _ready() -> void:
    course = JSON.parse_string(FileAccess.get_file_as_string("res://course.json"))
    var source: Dictionary = JSON.parse_string(FileAccess.get_file_as_string("res://models.json"))
    for key in source:
        meshes[key] = geometry(source[key])
    boat = instance(self, "boat", Vector3.ZERO)
    for item in course.islands:
        instance(self, "land" + str(int(item[2])), Vector3(item[0], 0, -item[1]))
    for p in course.gates:
        var root := Node3D.new()
        add_child(root)
        root.position = Vector3(p.x / 1000.0, 0, -p.z / 1000.0)
        instance(root, "left", Vector3(-p.width / 1000.0, 0, 0))
        instance(root, "right", Vector3(p.width / 1000.0, 0, 0))
        instance(root, "raft", Vector3.ZERO)
        buoys.append(root)
    make_sea()
    make_hud()
    reset()

func geometry(triangles: Array) -> ArrayMesh:
    var positions := PackedVector3Array()
    var colors := PackedColorArray()
    for tri in triangles:
        var c := Color.from_string(tri[0], Color.WHITE)
        for i in [1, 2, 3]:
            var v: Array = tri[i]
            positions.append(Vector3(v[0], v[1], -v[2]))
            colors.append(c)
    var arrays := []
    arrays.resize(Mesh.ARRAY_MAX)
    arrays[Mesh.ARRAY_VERTEX] = positions
    arrays[Mesh.ARRAY_COLOR] = colors
    var model := ArrayMesh.new()
    model.add_surface_from_arrays(Mesh.PRIMITIVE_TRIANGLES, arrays)
    var material := StandardMaterial3D.new()
    material.shading_mode = BaseMaterial3D.SHADING_MODE_UNSHADED
    material.cull_mode = BaseMaterial3D.CULL_DISABLED
    material.vertex_color_use_as_albedo = true
    material.vertex_color_is_srgb = true
    model.surface_set_material(0, material)
    return model

func instance(parent: Node, key: String, pos: Vector3) -> MeshInstance3D:
    var node := MeshInstance3D.new()
    parent.add_child(node)
    node.mesh = meshes[key]
    node.position = pos
    return node

func make_sea() -> void:
    world = WorldEnvironment.new()
    add_child(world)
    var env := Environment.new()
    env.background_mode = Environment.BG_SKY
    var sky := Sky.new()
    var material := ShaderMaterial.new()
    var sky_shader := Shader.new()
    sky_shader.code = """
shader_type sky;
uniform vec3 zenith : source_color;
uniform vec3 horizon : source_color;
uniform vec3 orb : source_color;
uniform bool night;
uniform vec3 direction;
void sky(){
    vec3 d = EYEDIR;
    float elevation = clamp(d.y * 5.8, 0., 1.);
    vec3 color = mix(horizon, zenith, pow(elevation, 0.78));
    float r = distance(d, direction);
    color = mix(color, orb, .42 * exp(-r*8.));
    color = mix(color, orb, 1. - smoothstep(.050,.053,r));
    vec2 uv = vec2(atan(d.x,-d.z),d.y);
    if(night){
        vec2 grid = uv * 31.;
        float star = fract(sin(dot(floor(grid),vec2(85.5,22.7))) * 1324.);
        if(star>.75){
            float size = length(fract(grid)-.5);
            color += vec3(.60) * (1. - smoothstep(.006,.065,size));
        }
    }
    float ridge = .009 + .007*sin(uv.x*44.) + .011*cos(uv.x*57.);
    color = mix(mix(zenith,horizon,.33),color,smoothstep(ridge,ridge+.002,d.y));
    COLOR = color;
}
"""
    material.shader = sky_shader
    var rim := Color.from_string(course.horizon, Color.WHITE)
    var sea := Color.from_string(course.water, Color.NAVY_BLUE)
    material.set_shader_parameter("zenith",Color.from_string(course.top, Color.SKY_BLUE))
    material.set_shader_parameter("horizon",rim)
    material.set_shader_parameter("orb",Color.from_string(course.sun, Color.WHITE))
    material.set_shader_parameter("night", course.settings.sky == "midnight")
    material.set_shader_parameter("direction",Vector3(.116,.09,-1).normalized())
    sky.sky_material = material
    env.sky = sky
    env.fog_enabled = true
    env.fog_light_color = rim.lerp(sea, .30)
    env.fog_sky_affect = 0
    env.fog_density = 0.61 / course.visibility
    world.environment = env
    water = MeshInstance3D.new()
    var plane := PlaneMesh.new()
    plane.size = Vector2(360, 480)
    plane.subdivide_depth = 150
    plane.subdivide_width = 96
    water.mesh = plane
    add_child(water)
    var shader := Shader.new()
    shader.code = """
shader_type spatial;
render_mode unshaded;
uniform vec3 sea : source_color;
uniform vec3 light : source_color;
uniform float t;
uniform float amp;
uniform float shine;
uniform vec2 stern;
varying float wave;
varying vec2 sea_pos;
void vertex(){
    vec3 p = (MODEL_MATRIX * vec4(VERTEX, 1.0)).xyz;
    sea_pos = p.xz;
    wave = sin(p.z * 1.57 + p.x * .38 + t * 2.2) + .5 * cos(p.x * 1.4 - p.z * .77 + 1.8 * t);
    VERTEX.y += amp * wave * .65;
}
void fragment(){
    float glint = smoothstep(.80, 1.49, wave) * clamp(shine * .02, .08, .35);
    vec2 dx = sea_pos-stern;
    float span = abs(dx.x)-.64-dx.y*.31;
    float foam = (1.-smoothstep(.06,.48,abs(span))) * smoothstep(.14,1.5,dx.y) * (1.-smoothstep(1.5,7.,dx.y));
    vec3 water = mix(sea * (.85 + .13 * wave), light, glint);
    ALBEDO = mix(water, vec3(.74, .98, .98), foam*.9);
}
"""
    var surface := ShaderMaterial.new()
    surface.shader = shader
    surface.set_shader_parameter("sea", sea)
    surface.set_shader_parameter("light", rim)
    surface.set_shader_parameter("amp", course.waves)
    surface.set_shader_parameter("shine", course.shine)
    water.material_override = surface
    camera = Camera3D.new()
    camera.fov = 58
    camera.rotation_degrees.x = -14.8
    add_child(camera)
    camera.current = true

func rect(layer: Node, color: Color, box: Rect2) -> ColorRect:
    var panel := ColorRect.new()
    layer.add_child(panel)
    panel.color = color
    panel.position = box.position
    panel.size = box.size
    return panel

func label(layer: Node, y: float, size_px: int) -> Label:
    var text := Label.new()
    layer.add_child(text)
    text.position = Vector2(26, y)
    text.add_theme_font_size_override("font_size", size_px)
    return text

func control(layer: Node, title: String, left: float) -> Button:
    var button := Button.new()
    button.text = title
    button.size = Vector2(130, 48)
    button.position = Vector2(left, 658)
    button.focus_mode = Control.FOCUS_NONE
    layer.add_child(button)
    return button

func make_hud() -> void:
    var layer := CanvasLayer.new()
    add_child(layer)
    var ink := Color("071727e8")
    rect(layer, ink, Rect2(0,0,1152,88))
    rect(layer, ink, Rect2(0,600,1152,120))
    hud = label(layer, 8, 24)
    message = label(layer, 48, 18)
    message.modulate = Color("85f7d3")
    helm = label(layer, 610, 20)
    meter = rect(layer,ink,Rect2(126,566,900,9))
    channel = rect(meter,Color("53eec6"),Rect2(0,0,70,9))
    needle = rect(meter,Color("ffd485"),Rect2(0,-8,6,25))
    var controls := ["Port", "Starboard", "Slow", "Full sail"]
    for i in range(4):
        var button := control(layer,controls[i],24+i*139)
        button.button_down.connect(hold.bind(i))
        button.button_up.connect(func(): pressed.erase(i))
    action = control(layer, "Launch", 580)
    action.pressed.connect(toggle)
    guidance = control(layer, "Guide", 719)
    guidance.pressed.connect(toggle_guide)
    control(layer, "Retry", 858).pressed.connect(reset)
    watch = control(layer, "Replay", 997)
    watch.pressed.connect(reset.bind(true))

func hold(index: int) -> void:
    if phase == "ready":
        toggle()
    pressed[index] = 1

func clear_input() -> void:
    pressed.clear()

func reset(playback: bool = false) -> void:
    clear_input()
    if not playback:
        tape.clear()
    replaying = playback
    phase = "running" if playback else "ready"
    lives = int(course.lives)
    x = 0
    z = 0
    vx = 0
    speed = 0
    ticks = 0
    score = 0
    gate = 0
    for root in buoys:
        root.visible = true
    message.text = "Replaying your route" if playback else "Sail between the buoys. Launch with Space. Steer with A / D and control speed with W / S."
    draw_hud()
    draw_world()

func toggle() -> void:
    if phase in ["won", "lost"]:
        reset()
    phase = "paused" if phase == "running" else "running"
    clear_input()
    message.text = "Paused" if phase == "paused" else "Center the raft for 30 extra points. Cross at full sail for 20 more."
    draw_hud()

func toggle_guide() -> void:
    guide = not guide
    draw_hud()

func _input(e: InputEvent) -> void:
    if not is_node_ready():
        return
    if e is InputEventKey and e.pressed and not e.echo:
        match e.keycode:
            KEY_SPACE: toggle()
            KEY_H: toggle_guide()
            KEY_R: reset()
            KEY_A, KEY_D, KEY_W, KEY_S, KEY_UP, KEY_LEFT, KEY_RIGHT, KEY_DOWN:
                if phase == "ready":
                    toggle()
    elif e is InputEventJoypadButton and e.pressed:
        match e.button_index:
            JOY_BUTTON_A: toggle()
            JOY_BUTTON_X: reset()
            JOY_BUTTON_Y: toggle_guide()

func _notification(what: int) -> void:
    if what == NOTIFICATION_APPLICATION_FOCUS_OUT and is_node_ready():
        clear_input()
        if phase == "running":
            toggle()

func _physics_process(_dt: float) -> void:
    if phase != "running":
        return
    var left := pressed.has(0) or Input.is_action_pressed("ui_left") or Input.is_key_pressed(KEY_A) or Input.get_joy_axis(0,JOY_AXIS_LEFT_X) < -.35
    var right := pressed.has(1) or Input.is_action_pressed("ui_right") or Input.is_key_pressed(KEY_D) or Input.get_joy_axis(0,JOY_AXIS_LEFT_X) > .35
    var slow := pressed.has(2) or Input.is_action_pressed("ui_down") or Input.is_key_pressed(KEY_S) or Input.get_joy_axis(0,JOY_AXIS_LEFT_Y) > .35
    var boost := pressed.has(3) or Input.is_action_pressed("ui_up") or Input.is_key_pressed(KEY_W) or Input.get_joy_axis(0,JOY_AXIS_LEFT_Y) < -.35
    step(int(right)-int(left),int(boost)-int(slow))
    draw_hud()

func step(steer: int, trim: int) -> void:
    if phase != "running":
        return
    if replaying:
        steer = tape[ticks].x
        trim = tape[ticks].y
    else:
        tape.append(Vector2i(steer,trim))
    var p: Dictionary = course.gates[gate]
    vx += clampi(steer * int(course.turn) - vx, -int(course.accel), int(course.accel))
    x = clampi(x + vx + int(p.drift), -16000, 16000)
    speed = int(course.speed) + int(p.drive) + trim*100
    z += speed
    ticks += 1
    if z < p.z:
        return
    var miss := absi(x - int(p.x))
    if miss > p.width:
        lives -= 1
        speed = 0
        vx = 0
        if not lives:
            phase = "lost"
            message.text = "Hull breached. Retry or replay this run."
        else:
            x = int(course.gates[gate-1].x) if gate else 0
            z = int(course.gates[gate-1].z) if gate else 0
            message.text = "Missed raft. One attempt lost. Try the same leg again."
        return
    var reward := 100 + (30 if miss <= 900 else 0) + (20 if trim > 0 else 0)
    score += reward
    buoys[gate].visible = false
    gate += 1
    message.text = "Crew rescued. +%d points" % reward
    if gate == course.gates.size():
        phase = "won"
        speed = 0
        message.text = "All crews safe. %d points in %.1f seconds." % [score,ticks/30.0]

func draw_hud() -> void:
    var p: Dictionary = course.gates[mini(gate,course.gates.size()-1)]
    hud.text = "%s     /     %s     •     Rescued %d/%d     •     Hull %d/%d     •     %d pts     •     %.1f s" % [
        "REPLAY" if replaying else "TIDES",course.title,gate,course.gates.size(),lives,course.lives,score,ticks/30.0]
    var dx := int(p.x) - x
    var direction := "on course" if absi(dx) < p.width else ("left" if dx < 0 else "right")
    helm.text = "%.1f m/s     •     Wind %.1f m/s %s     •     Tide %+.2f m     •     %s" % [
        speed*.03,absf(p.east),"west" if p.east < 0 else "east",course.tide,
        "Safe harbor" if phase == "won" else "Raft %d     •     %d m    %s" % [gate+1,ceili(maxf(0,p.z-z)/1000.0),direction if guide else ""]]
    meter.visible = guide and phase != "won"
    needle.position.x = 447 + x*900.0/32000.0
    channel.position.x = 450+(p.x-p.width)*900.0/32000.0
    channel.size.x = p.width*900.0/16000.0
    action.text = {"ready":"Launch","won":"Again","lost":"Again","paused":"Resume","running":"Pause"}[phase]
    watch.disabled = phase not in ["won","lost"]
    guidance.text = "Guide on" if guide else "Guide off"

func draw_world() -> void:
    boat.position = Vector3(x/1000.0, sin(2*seconds)*course.waves, -z/1000.0)
    boat.rotation.z = .00084*vx - .046*sin(seconds*1.9)
    boat.rotation.y = -.00109*vx
    camera.position = Vector3(x/1000.0, 8, 14-z/1000.0)
    water.position.z = camera.position.z-125
    water.material_override.set_shader_parameter("t",seconds)
    water.material_override.set_shader_parameter("stern", Vector2(boat.position.x,boat.position.z))
    for i in range(gate,buoys.size()):
        buoys[i].position.y = sin(2.7*seconds+i)*course.waves

func _process(dt: float) -> void:
    if phase != "paused":
        seconds += dt
        draw_world()
'''
