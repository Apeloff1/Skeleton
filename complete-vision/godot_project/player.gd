extends CharacterBody3D

const SPEED = 5.0
const JUMP_VELOCITY = 4.5
const PICKUP_RADIUS = 0.85

@onready var start := position
@onready var lanterns := $"../Lanterns"
@onready var score: Label = $"../HUD/Score"
var collected := 0


func _ready() -> void:
    update_score()


func update_score() -> void:
    if collected == lanterns.get_child_count():
        score.text = "Crossing lit!    Press Enter to play again"
    else:
        score.text = "Lantern Crossing    %d / %d" % [collected, lanterns.get_child_count()]


func _physics_process(delta: float) -> void:
    if collected == lanterns.get_child_count():
        if Input.is_action_just_pressed("ui_accept"):
            get_tree().reload_current_scene()
        return

    if not is_on_floor():
        velocity += get_gravity() * delta
    elif Input.is_action_just_pressed("ui_accept"):
        velocity.y = JUMP_VELOCITY
    var input_dir := Input.get_vector("ui_left", "ui_right", "ui_up", "ui_down")
    velocity.x = input_dir.x * SPEED
    velocity.z = input_dir.y * SPEED
    move_and_slide()

    if position.y < -3.0:
        position = start
        velocity = Vector3.ZERO

    for lantern: MeshInstance3D in lanterns.get_children():
        if not lantern.visible:
            continue
        lantern.rotate_y(delta * 1.6)
        if global_position.distance_to(lantern.global_position) <= PICKUP_RADIUS:
            lantern.hide()
            collected += 1
            update_score()
