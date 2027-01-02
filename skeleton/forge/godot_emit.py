"""Godot materialiser — turn a compiled era pack + blueprint into project files.

Produces a dict of relative path → text. No Godot binary required; the
godot_engine pipeline can later import/check these files.
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional



def _required(container: Any, key: str, label: str, *, positive: bool = True) -> float:
    if not isinstance(container, dict) or key not in container:
        raise ValueError(f"{label} is required")
    value = container[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a number")
    number = float(value)
    if number != number or number in (float("inf"), float("-inf")):
        raise ValueError(f"{label} must be finite")
    if positive and not number > 0:
        raise ValueError(f"{label} must be positive")
    if number < 0:
        raise ValueError(f"{label} must be non-negative")
    return number


def _flag(plan: Dict[str, Any], pack: Dict[str, Any], key: str) -> bool:
    value = plan.get(key) if key in plan else pack.get(key)
    if value is None:
        value = pack.get(key)
    if value is None:
        return False
    if not isinstance(value, bool):
        raise ValueError(f"{key} must be boolean")
    return value


def _gd_recipes(recipes: List[dict]) -> str:
    lines = []
    for r in recipes:
        parts = ", ".join(f'"{p}"' for p in r.get("parts") or [])
        lines.append(
            '	{"id": "%s", "family": "%s", "parts": [%s], "damage": %s, "heat": %s, "rpm": %s}'
            % (r.get("id"), r.get("family"), parts, r.get("damage"), r.get("heat"), r.get("rpm"))
        )
    return "var known_recipes: Array = [\n" + ",\n".join(lines) + "\n]\n"


def emit_godot(
    pack: Dict[str, Any],
    *,
    title: str = "FORGE-RUN",
    build_plan: Optional[Dict[str, Any]] = None,
) -> Dict[str, str]:
    if not isinstance(pack, dict):
        raise ValueError("pack is required")
    if not isinstance(title, str) or not title.strip():
        raise ValueError("title is required")
    era = pack.get("era")
    if not isinstance(era, str) or not era.strip():
        raise ValueError("era is required")
    heat = pack.get("heat") if isinstance(pack.get("heat"), dict) else {}
    player = pack.get("player") if isinstance(pack.get("player"), dict) else {}
    jeeves = pack.get("jeeves") if isinstance(pack.get("jeeves"), dict) else {}
    session = pack.get("session") if isinstance(pack.get("session"), dict) else {}
    mh = _required(heat, "max_heat", "max_heat")
    cool = _required(heat, "passive_cool", "passive_cool", positive=False)
    crit = _required(heat, "critical_ratio", "critical_ratio")
    kin = _required(heat, "kinetic_heat", "kinetic_heat", positive=False)
    ene = _required(heat, "energy_heat", "energy_heat", positive=False)
    sprint = _required(heat, "sprint_heat_per_sec", "sprint_heat_per_sec", positive=False)
    speed = _required(player, "speed", "speed")
    sprint_m = _required(player, "sprint_multiplier", "sprint_multiplier")
    collapse = _required(session, "collapse_max", "collapse_max")
    plan = build_plan or {}
    hw = pack.get("hardware")
    if not isinstance(hw, dict):
        raise ValueError("hardware is required")
    key = hw.get("key")
    if not isinstance(key, str) or not key.strip():
        raise ValueError("hardware key is required")
    viewport = hw.get("viewport")
    if (
        not isinstance(viewport, (list, tuple))
        or len(viewport) != 2
        or isinstance(viewport[0], bool)
        or isinstance(viewport[1], bool)
        or not isinstance(viewport[0], int)
        or not isinstance(viewport[1], int)
        or viewport[0] <= 0
        or viewport[1] <= 0
    ):
        raise ValueError("viewport must be two positive integers")
    vw, vh = viewport
    if not isinstance(hw.get("pixel_snap"), bool):
        raise ValueError("pixel_snap must be boolean")
    armed = _flag(plan, pack, "spawn_weapon")
    late = _flag(plan, pack, "extract_late")
    files: Dict[str, str] = {}
    files["project.godot"] = (
        '; Engine configuration file.\n'
        'config_version=5\n\n'
        '[application]\n'
        f'config/name="{title}"\n'
        'run/main_scene="res://scenes/levels/run_level.tscn"\n'
        'config/features=PackedStringArray("4.3")\n\n'
        '[display]\n'
        f'window/size/viewport_width={int(vw)}\n'
        f'window/size/viewport_height={int(vh)}\n'
        f'window/stretch/mode="{"viewport" if hw.get("pixel_snap") else "canvas_items"}"\n\n'
        '[autoload]\n'
        'EventBus="*res://scripts/autoloads/event_bus.gd"\n'
        'HeatSystem="*res://scripts/autoloads/heat_system.gd"\n'
        'ForgeManager="*res://scripts/autoloads/forge_manager.gd"\n'
        'GameState="*res://scripts/autoloads/game_state.gd"\n'
        'Jeeves="*res://scripts/autoloads/jeeves.gd"\n'
        'InputBind="*res://scripts/autoloads/input_bind.gd"\n'
        f'\n; era={era} generation={key}\n'
    )
    files["scripts/autoloads/event_bus.gd"] = (
        "extends Node\n"
        "## EventBus — typed run signals + thin emit helpers\n"
        "signal heat_changed(current: float, max_heat: float)\n"
        "signal heat_critical()\n"
        "signal advice_issued(text: String, priority: int)\n"
        "signal run_ended(success: bool)\n"
        "signal data_core_picked(core: Dictionary)\n"
        "signal room_entered(room_id: String)\n\n"
        "func emit_heat_changed(current: float, max_heat: float) -> void:\n"
        "\theat_changed.emit(current, max_heat)\n\n"
        "func emit_heat_critical() -> void:\n"
        "\theat_critical.emit()\n\n"
        "func emit_advice(text: String, priority: int) -> void:\n"
        "\tadvice_issued.emit(text, priority)\n\n"
        "func emit_run_ended(success: bool) -> void:\n"
        "\trun_ended.emit(success)\n\n"
        "func emit_data_core_picked(core: Dictionary) -> void:\n"
        "\tdata_core_picked.emit(core)\n\n"
        "func emit_room_entered(room_id: String) -> void:\n"
        "\troom_entered.emit(room_id)\n"
    )
    files["scripts/autoloads/heat_system.gd"] = (
        "extends Node\n"
        "## HeatSystem — thermal budget (era-compiled)\n"
        "var current_heat: float = 0.0\n"
        f"var max_heat: float = {mh}\n"
        f"var passive_cool: float = {cool}\n\n"
        "func _process(delta: float) -> void:\n"
        "	advance_thermal(delta)\n\n"
        "func advance_thermal(delta: float) -> void:\n"
        "	if current_heat > 0.0:\n"
        "		current_heat = max(0.0, current_heat - passive_cool * delta)\n"
        "		EventBus.heat_changed.emit(current_heat, max_heat)\n"
        f"		if current_heat / max(max_heat, 0.001) >= {crit}:\n"
        "			EventBus.heat_critical.emit()\n\n"
        "func add_weapon_heat(family: String) -> void:\n"
        f"	var amt := {kin}\n"
        "	if family == \"energy\":\n"
        f"		amt = {ene}\n"
        "	current_heat = min(max_heat * 1.15, current_heat + amt)\n\n"
        "func add_sprint_heat(delta: float) -> void:\n"
        f"	current_heat = min(max_heat * 1.15, current_heat + {sprint} * delta)\n\n"
        "func reset() -> void:\n"
        "	current_heat = 0.0\n"
    )
    files["scripts/autoloads/forge_manager.gd"] = (
        "extends Node\n"
        "## ForgeManager — modular weapon assembly\n"
        "var inventory: Array = []\n"
        "var current_weapon: Dictionary = {}\n"
        + _gd_recipes(pack.get("recipes") or [])
        + "\nfunc scavenge(comp: Dictionary) -> void:\n"
        "	inventory.append(comp)\n\n"
        "func can_assemble(recipe_id: String) -> bool:\n"
        "	for r in known_recipes:\n"
        "		if r.id == recipe_id:\n"
        "			return true\n"
        "	return false\n"
    )
    files["scripts/autoloads/game_state.gd"] = (
        "extends Node\n"
        "enum RunPhase { IDLE, RUNNING, EXTRACTING, FAILED, SUCCESS }\n"
        "var phase: RunPhase = RunPhase.IDLE\n"
        "var player_alive: bool = true\n"
        f"var collapse_max: float = {collapse}\n"
        "var collapse_timer: float = collapse_max\n"
        "var data_cores_held: Array = []\n"
        f"var spawn_weapon: bool = {str(armed).lower()}\n"
        f"var current_room: String = \"r00\"\n"
        f"var generation: String = \"{key}\"\n"
        f"var extract_late: bool = {str(late).lower()}\n"
        f"var extract_room: String = \"r00\"\n\n"
        "func start_run() -> void:\n"
        "	phase = RunPhase.RUNNING\n"
        "	player_alive = true\n"
        "	collapse_timer = collapse_max\n"
        "	data_cores_held.clear()\n\n"
        "func add_core(id: String) -> void:\n"
        "	if id not in data_cores_held:\n"
        "		data_cores_held.append(id)\n\n"
        "func can_enter(rid: String) -> bool:\n"
        "	if extract_late and rid == extract_room and data_cores_held.size() < 1:\n"
        "		return false\n"
        "	return true\n\n"
        "func enter_room(rid: String) -> void:\n"
        "	current_room = rid\n"
        "	EventBus.room_entered.emit(rid)\n\n"
        "func _process(delta: float) -> void:\n"
        "	if phase != RunPhase.RUNNING:\n"
        "		return\n"
        "	collapse_timer -= delta\n"
        "	if collapse_timer <= 0.0:\n"
        "		phase = RunPhase.FAILED\n"
        "		player_alive = false\n"
        "		EventBus.run_ended.emit(false)\n"
    )
    briefing = (plan.get("briefing") or "Jeeves online.").replace('"', "'")
    files["scripts/autoloads/jeeves.gd"] = (
        "extends Node\n"
        "## Jeeves — tactical AI (era-weighted) + builder briefing\n"
        f"const W_HEAT_RISING := {float(jeeves.get('heat_rising', 0.65))}\n"
        f"const W_HEAT_CRITICAL := {float(jeeves.get('heat_critical', 0.92))}\n"
        f"const W_CD_NORMAL := {float(jeeves.get('advice_cooldown_normal', 4.5))}\n"
        f'const BRIEFING := "{briefing}"\n'
        "var _cd: float = 0.0\n"
        "var _briefed: bool = false\n\n"
        "func _process(delta: float) -> void:\n"
        "	advance_advice(delta)\n\n"
        "func reset_advice(skip_briefing: bool = false) -> void:\n"
        "	_briefed = skip_briefing\n"
        "	_cd = 0.0\n\n"
        "func advance_advice(delta: float) -> void:\n"
        "	if not _briefed:\n"
        "		EventBus.advice_issued.emit(BRIEFING, 1)\n"
        "		_briefed = true\n"
        "		_cd = W_CD_NORMAL\n"
        "		return\n"
        "	_cd = max(0.0, _cd - delta)\n"
        "	if _cd > 0.0:\n"
        "		return\n"
        "	var ratio := 0.0\n"
        "	if HeatSystem.max_heat > 0.0:\n"
        "		ratio = HeatSystem.current_heat / HeatSystem.max_heat\n"
        "	if ratio >= W_HEAT_CRITICAL:\n"
        "		EventBus.advice_issued.emit(\"Heat critical — vent or swap to kinetic.\", 3)\n"
        "		_cd = W_CD_NORMAL * 0.4\n"
        "	elif ratio >= W_HEAT_RISING:\n"
        "		EventBus.advice_issued.emit(\"Heat rising. Watch the sprint tax.\", 2)\n"
        "		_cd = W_CD_NORMAL\n"
    )
    files["scripts/autoloads/input_bind.gd"] = (
        "extends Node\n"
        "## Binds WASD/arrows/shift/space so empty project.godot events still play.\n"
        "func _ready() -> void:\n"
        "	_add(\"move_left\", KEY_A)\n"
        "	_add(\"move_left\", KEY_LEFT)\n"
        "	_add(\"move_right\", KEY_D)\n"
        "	_add(\"move_right\", KEY_RIGHT)\n"
        "	_add(\"move_up\", KEY_W)\n"
        "	_add(\"move_up\", KEY_UP)\n"
        "	_add(\"move_down\", KEY_S)\n"
        "	_add(\"move_down\", KEY_DOWN)\n"
        "	_add(\"sprint\", KEY_SHIFT)\n"
        "	_add(\"fire\", KEY_SPACE)\n\n"
        "func _add(action: String, keycode: int) -> void:\n"
        "	if not InputMap.has_action(action):\n"
        "		InputMap.add_action(action)\n"
        "	var ev := InputEventKey.new()\n"
        "	ev.keycode = keycode\n"
        "	InputMap.action_add_event(action, ev)\n"
    )
    files["scripts/player/player_controller.gd"] = (
        "extends CharacterBody2D\n"
        f"@export var speed: float = {speed}\n"
        f"@export var sprint_multiplier: float = {sprint_m}\n"
        "@export var acceleration: float = 1200.0\n"
        "@export var friction: float = 900.0\n"
        "@export var fire_family: String = \"kinetic\"\n\n"
        "func _ready() -> void:\n"
        "	add_to_group(\"player\")\n"
        "	GameState.start_run()\n\n"
        "func _physics_process(delta: float) -> void:\n"
        "	var dir := Input.get_vector(\"move_left\", \"move_right\", \"move_up\", \"move_down\")\n"
        "	var sprinting := Input.is_action_pressed(\"sprint\")\n"
        "	var v := speed * (sprint_multiplier if sprinting else 1.0)\n"
        "	if dir != Vector2.ZERO:\n"
        "		velocity = velocity.move_toward(dir * v, acceleration * delta)\n"
        "	else:\n"
        "		velocity = velocity.move_toward(Vector2.ZERO, friction * delta)\n"
        "	if sprinting:\n"
        "		HeatSystem.add_sprint_heat(delta)\n"
        "	if Input.is_action_just_pressed(\"fire\"):\n"
        "		HeatSystem.add_weapon_heat(fire_family)\n"
        "		_try_hit()\n"
        "	move_and_slide()\n\n"
        "func _try_hit() -> void:\n"
        "	for n in get_tree().get_nodes_in_group(\"enemy\"):\n"
        "		if n.global_position.distance_to(global_position) < 96.0 and n.has_method(\"take_damage\"):\n"
        "			n.take_damage(18.0)\n"
        "			break\n"
    )
    enemies = pack.get("enemies") or []
    def _hp(eid, default):
        for e in enemies:
            if e.get("id") == eid:
                return float(e.get("hp") or default)
        return float(default)
    trash_hp, elite_hp, boss_hp = _hp("trash", 100), _hp("elite", 400), _hp("boss", 5000)
    files["scripts/combat/enemy.gd"] = (
        "extends CharacterBody2D\n"
        "class_name ForgeEnemy\n"
        "@export_enum(\"trash\", \"elite\", \"boss\") var tier: String = \"trash\"\n"
        f"var hp_table := {{\"trash\": {trash_hp}, \"elite\": {elite_hp}, \"boss\": {boss_hp}}}\n"
        "var hp: float = 0.0\n\n"
        "func _ready() -> void:\n"
        "	add_to_group(\"enemy\")\n"
        "	hp = hp_table.get(tier, hp_table[\"trash\"])\n\n"
        "func take_damage(amount: float) -> void:\n"
        "	hp -= amount\n"
        "	if hp <= 0.0:\n"
        "		queue_free()\n"
    )
    files["scripts/ui/hud.gd"] = (
        "extends CanvasLayer\n"
        "func _process(_delta: float) -> void:\n"
        "	$Heat.text = \"HEAT %.0f / %.0f\" % [HeatSystem.current_heat, HeatSystem.max_heat]\n"
        "	$Collapse.text = \"COLLAPSE %.0f\" % GameState.collapse_timer\n"
        "	$Room.text = \"ROOM %s\" % GameState.current_room\n"
        "	$Gen.text = GameState.generation\n"
    )
    files["export_presets.cfg"] = _export_presets()
    files["scripts/extract/extract_zone.gd"] = (
        "extends Area2D\n"
        "func _ready() -> void:\n"
        "	body_entered.connect(_on_body_entered)\n\n"
        "func _on_body_entered(body: Node) -> void:\n"
        "	if body.is_in_group(\"player\"):\n"
        "		GameState.phase = GameState.RunPhase.SUCCESS\n"
        "		EventBus.run_ended.emit(true)\n"
    )
    files["scripts/world/heat_zone.gd"] = (
        "extends Area2D\n"
        "func _ready() -> void:\n"
        "	add_to_group(\"heat_zone\")\n\n"
        "func _process(delta: float) -> void:\n"
        "	for b in get_overlapping_bodies():\n"
        "		if b.is_in_group(\"player\"):\n"
        "			HeatSystem.add_sprint_heat(delta)\n"
    )
    files["scenes/player.tscn"] = (
        "[gd_scene load_steps=3 format=3]\n"
        "[ext_resource type=\"Script\" path=\"res://scripts/player/player_controller.gd\" id=\"1\"]\n"
        "[sub_resource type=\"RectangleShape2D\" id=\"body\"]\n"
        "size = Vector2(24, 32)\n"
        "[node name=\"Player\" type=\"CharacterBody2D\"]\n"
        "script = ExtResource(\"1\")\n"
        "[node name=\"Body\" type=\"CollisionShape2D\" parent=\".\"]\n"
        "shape = SubResource(\"body\")\n"
        "[node name=\"Cam\" type=\"Camera2D\" parent=\".\"]\n"
        "position_smoothing_enabled = true\n"
    )
    files["scenes/enemy.tscn"] = (
        "[gd_scene load_steps=3 format=3]\n"
        "[ext_resource type=\"Script\" path=\"res://scripts/combat/enemy.gd\" id=\"1\"]\n"
        "[sub_resource type=\"RectangleShape2D\" id=\"body\"]\n"
        "size = Vector2(28, 28)\n"
        "[node name=\"Enemy\" type=\"CharacterBody2D\" groups=[\"enemy\"]]\n"
        "script = ExtResource(\"1\")\n"
        "[node name=\"Body\" type=\"CollisionShape2D\" parent=\".\"]\n"
        "shape = SubResource(\"body\")\n"
    )
    files["scenes/extract.tscn"] = (
        "[gd_scene load_steps=3 format=3]\n"
        "[ext_resource type=\"Script\" path=\"res://scripts/extract/extract_zone.gd\" id=\"1\"]\n"
        "[sub_resource type=\"RectangleShape2D\" id=\"zone\"]\n"
        "size = Vector2(80, 80)\n"
        "[node name=\"Extract\" type=\"Area2D\"]\n"
        "script = ExtResource(\"1\")\n"
        "[node name=\"Body\" type=\"CollisionShape2D\" parent=\".\"]\n"
        "shape = SubResource(\"zone\")\n"
    )
    files["scenes/heat_zone.tscn"] = (
        "[gd_scene load_steps=3 format=3]\n"
        "[ext_resource type=\"Script\" path=\"res://scripts/world/heat_zone.gd\" id=\"1\"]\n"
        "[sub_resource type=\"RectangleShape2D\" id=\"zone\"]\n"
        "size = Vector2(200, 200)\n"
        "[node name=\"HeatZone\" type=\"Area2D\"]\n"
        "script = ExtResource(\"1\")\n"
        "[node name=\"Body\" type=\"CollisionShape2D\" parent=\".\"]\n"
        "shape = SubResource(\"zone\")\n"
    )
    files["scripts/world/door.gd"] = (
        "extends Area2D\n"
        "@export var dest_room: String = \"\"\n"
        "@export var dest_x: float = 0.0\n"
        "@export var dest_y: float = 0.0\n"
        "var _lock: float = 0.0\n\n"
        "func _ready() -> void:\n"
        "	body_entered.connect(_on)\n\n"
        "func _process(delta: float) -> void:\n"
        "	_lock = max(0.0, _lock - delta)\n\n"
        "func _on(body: Node) -> void:\n"
        "	if _lock > 0.0:\n"
        "		return\n"
        "	if body.is_in_group(\"player\") and dest_room != \"\":\n"
        "		if not GameState.can_enter(dest_room):\n"
        "			return\n"
        "		var root := get_tree().current_scene\n"
        "		var room := root.get_node_or_null(\"Room_\" + dest_room)\n"
        "		if room:\n"
        "			_lock = 0.45\n"
        "			body.global_position = room.global_position + Vector2(dest_x, dest_y)\n"
        "			GameState.enter_room(dest_room)\n"
    )
    files["scenes/door.tscn"] = (
        "[gd_scene load_steps=3 format=3]\n"
        "[ext_resource type=\"Script\" path=\"res://scripts/world/door.gd\" id=\"1\"]\n"
        "[sub_resource type=\"RectangleShape2D\" id=\"zone\"]\n"
        "size = Vector2(48, 48)\n"
        "[node name=\"Door\" type=\"Area2D\"]\n"
        "script = ExtResource(\"1\")\n"
        "[node name=\"Body\" type=\"CollisionShape2D\" parent=\".\"]\n"
        "shape = SubResource(\"zone\")\n"
    )
    files["project.godot"] += (
        "\n[input]\n"
        "move_left={\"deadzone\": 0.5, \"events\": []}\n"
        "move_right={\"deadzone\": 0.5, \"events\": []}\n"
        "move_up={\"deadzone\": 0.5, \"events\": []}\n"
        "move_down={\"deadzone\": 0.5, \"events\": []}\n"
        "sprint={\"deadzone\": 0.5, \"events\": []}\n"
        "fire={\"deadzone\": 0.5, \"events\": []}\n"
    )
    from skeleton.forge.world import generate_rooms, assert_connected, assert_occupancy
    world_plan = dict(plan)
    world_plan["spawn_weapon"] = armed
    world_plan["extract_late"] = late
    if "room_bias" not in world_plan and "room_bias" in pack:
        world_plan["room_bias"] = pack["room_bias"]
    seed = plan.get("seed")
    graph = generate_rooms(pack, seed=seed if isinstance(seed, str) and seed.strip() else None, plan=world_plan)
    assert_connected(graph)
    assert_occupancy(graph)
    files["data/rooms.json"] = json.dumps(graph, indent=2)
    files["data/build_plan.json"] = json.dumps(world_plan, indent=2)
    files["data/hardware.json"] = json.dumps(hw, indent=2)
    files["scenes/levels/run_level.tscn"] = _level_tscn(graph, hw)
    files["scripts/world/world_map.gd"] = _world_map_gd(world_plan, graph, era=era)
    return files


def _world_map_gd(plan: Dict[str, Any], graph: Optional[Dict[str, Any]] = None, *, era: str) -> str:
    if not isinstance(era, str) or not era.strip():
        raise ValueError("era is required")
    plan_era = plan.get("era")
    if plan_era is not None and plan_era != era:
        raise ValueError("plan era does not match the pack")
    graph_era = (graph or {}).get("era") if isinstance(graph, dict) else None
    if graph_era is not None and graph_era != era:
        raise ValueError("graph era does not match the pack")
    seed = plan.get("seed") if isinstance(plan.get("seed"), str) and plan.get("seed").strip() else None
    if seed is None and isinstance(graph, dict) and isinstance(graph.get("seed"), str) and graph.get("seed").strip():
        seed = graph["seed"]
    if seed is None:
        raise ValueError("seed is required")
    if not isinstance(graph, dict):
        raise ValueError("graph is required")
    rooms = graph.get("rooms")
    edges = graph.get("edges")
    if not isinstance(rooms, list) or not isinstance(edges, list):
        raise ValueError("graph rooms and edges are required")
    count = graph.get("count")
    if isinstance(count, bool) or not isinstance(count, int) or count != len(rooms):
        raise ValueError("room count does not match the graph")
    n = count
    room_lits = []
    for room in rooms:
        if not isinstance(room, dict) or "x" not in room or "y" not in room:
            raise ValueError("room coordinates are required")
        x, y = room["x"], room["y"]
        if isinstance(x, bool) or isinstance(y, bool) or not isinstance(x, (int, float)) or not isinstance(y, (int, float)):
            raise ValueError("room coordinates must be numbers")
        room_lits.append(
            '{"id": "%s", "kind": "%s", "x": %s, "y": %s}'
            % (room["id"], room["kind"], x, y)
        )
    edge_lits = ['{"from": "%s", "to": "%s"}' % (e["from"], e["to"]) for e in edges]
    rooms_s = ", ".join(room_lits) or ""
    edges_s = ", ".join(edge_lits) or ""
    return (
        "extends Node2D\n"
        "## WorldMap — instanced room graph (Jeeves BuildPlan)\n"
        f'const ERA := "{era}"\n'
        f'const SEED := "{seed}"\n'
        f"const ROOM_COUNT := {n}\n"
        f"var rooms: Array = [{rooms_s}]\n"
        f"var edges: Array = [{edges_s}]\n\n"
        "func _ready() -> void:\n"
        "	if rooms.size() > 0:\n"
        "		GameState.current_room = rooms[0].id\n"
        "		for r in rooms:\n"
        "			if r.kind == \"extract\":\n"
        "				GameState.extract_room = r.id\n"
        "		EventBus.room_entered.emit(rooms[0].id)\n"
        "	if EventBus.room_entered.is_connected(_on_room) == false:\n"
        "		EventBus.room_entered.connect(_on_room)\n\n"
        "func _on_room(rid: String) -> void:\n"
        "	for r in rooms:\n"
        "		if r.id == rid and (r.kind == \"loot\" or r.kind == \"combat\"):\n"
        "			GameState.add_core(rid)\n"
    )


def _level_tscn(graph: Dict[str, Any], hardware: Optional[Dict[str, Any]] = None) -> str:
    """Instance every room + occupant + live doors. Floors tinted by generation palette."""
    from skeleton.forge.hardware import hex_to_color
    pal = (hardware or {}).get("palette") or ["#1a1a2e", "#16213e", "#0f3460", "#533483"]
    lines = [
        "[gd_scene load_steps=8 format=3]",
        '[ext_resource type="Script" path="res://scripts/world/world_map.gd" id="1"]',
        '[ext_resource type="Script" path="res://scripts/ui/hud.gd" id="2"]',
        '[ext_resource type="PackedScene" path="res://scenes/player.tscn" id="3"]',
        '[ext_resource type="PackedScene" path="res://scenes/enemy.tscn" id="4"]',
        '[ext_resource type="PackedScene" path="res://scenes/extract.tscn" id="5"]',
        '[ext_resource type="PackedScene" path="res://scenes/heat_zone.tscn" id="6"]',
        '[ext_resource type="PackedScene" path="res://scenes/door.tscn" id="7"]',
        '[node name="RunLevel" type="Node2D"]',
        'script = ExtResource("1")',
    ]
    enemy_i = 0
    for i, room in enumerate(graph["rooms"]):
        rid = room["id"]
        hx = pal[i % len(pal)]
        r, g, b = hex_to_color(hx)
        lines.append(f'[node name="Room_{rid}" type="Node2D" parent="."]')
        lines.append(f'position = Vector2({int(room.get("x", 0))}, {int(room.get("y", 0))})')
        lines.append(f'[node name="Floor" type="ColorRect" parent="Room_{rid}"]')
        lines.append("offset_left = -320.0")
        lines.append("offset_top = -180.0")
        lines.append("offset_right = 320.0")
        lines.append("offset_bottom = 180.0")
        lines.append(f"color = Color({r:.4f}, {g:.4f}, {b:.4f}, 1)")
        ox = 0
        for occ in room.get("occupants") or []:
            kind = occ.get("kind")
            if kind == "player":
                lines.append(f'[node name="Player" parent="Room_{rid}" instance=ExtResource("3")]')
                lines.append("position = Vector2(0, 0)")
            elif kind == "enemy":
                enemy_i += 1
                tier = occ.get("tier") or "trash"
                name = f"Enemy_{rid}_{enemy_i}"
                lines.append(f'[node name="{name}" parent="Room_{rid}" instance=ExtResource("4")]')
                lines.append(f"position = Vector2({ox}, 0)")
                lines.append(f'tier = "{tier}"')
                ox += 36
            elif kind == "extract":
                lines.append(f'[node name="Extract" parent="Room_{rid}" instance=ExtResource("5")]')
                lines.append("position = Vector2(0, 0)")
            elif kind == "heat":
                lines.append(f'[node name="HeatZone" parent="Room_{rid}" instance=ExtResource("6")]')
                lines.append("position = Vector2(0, 0)")
            elif kind == "loot":
                lines.append(f'[node name="Loot" type="Marker2D" parent="Room_{rid}"]')
                lines.append("position = Vector2(0, 0)")
    for d in graph.get("doors") or []:
        a, b = d["from"], d["to"]
        lines.append(f'[node name="Door_{a}_{b}" parent="Room_{a}" instance=ExtResource("7")]')
        lines.append(f'position = Vector2({int(d.get("x", 0))}, {int(d.get("y", 0))})')
        lines.append(f'dest_room = "{b}"')
        lines.append(f'dest_x = {float(d.get("dest_x", 0))}')
        lines.append(f'dest_y = {float(d.get("dest_y", 0))}')
    lines.extend([
        '[node name="HUD" type="CanvasLayer" parent="."]',
        'script = ExtResource("2")',
        '[node name="Heat" type="Label" parent="HUD"]',
        "offset_right = 400.0",
        "offset_bottom = 24.0",
        '[node name="Collapse" type="Label" parent="HUD"]',
        "offset_top = 28.0",
        "offset_right = 400.0",
        "offset_bottom = 52.0",
        '[node name="Room" type="Label" parent="HUD"]',
        "offset_top = 56.0",
        "offset_right = 400.0",
        "offset_bottom = 80.0",
        '[node name="Gen" type="Label" parent="HUD"]',
        "offset_top = 84.0",
        "offset_right = 400.0",
        "offset_bottom = 108.0",
    ])
    return "\n".join(lines) + "\n"


# Godot 4.3 export presets. Every preset carries the keys the editor's
# ConfigFile loader requires (export_filter/include_filter/exclude_filter and
# a ``preset.N.options`` section); without them ``--import`` logs errors and
# ``--export-*`` cannot resolve the preset.
_EXPORT_PRESETS = (
    ("Linux", "Linux", True, "builds/linux/game.x86_64", ('binary_format/architecture="x86_64"', "binary_format/embed_pck=false")),
    ("Windows Desktop", "Windows Desktop", True, "builds/windows/game.exe", ('binary_format/architecture="x86_64"', "binary_format/embed_pck=false")),
    ("Web", "Web", False, "builds/web/index.html", ("variant/thread_support=false", "variant/extensions_support=false", "vram_texture_compression/for_desktop=true")),
)


def _export_presets() -> str:
    blocks = []
    for index, (name, platform, runnable, path, options) in enumerate(_EXPORT_PRESETS):
        blocks.append(
            f"[preset.{index}]\n"
            f'name="{name}"\n'
            f'platform="{platform}"\n'
            f"runnable={'true' if runnable else 'false'}\n"
            "dedicated_server=false\n"
            'custom_features=""\n'
            'export_filter="all_resources"\n'
            'include_filter="data/*.json"\n'
            'exclude_filter=""\n'
            f'export_path="{path}"\n'
            'encryption_include_filters=""\n'
            'encryption_exclude_filters=""\n'
            "encrypt_pck=false\n"
            "encrypt_directory=false\n"
            "\n"
            f"[preset.{index}.options]\n"
            'custom_template/debug=""\n'
            'custom_template/release=""\n'
            + "".join(f"{opt}\n" for opt in options)
        )
    return "\n".join(blocks)

