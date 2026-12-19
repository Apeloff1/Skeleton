"""Playtest and evidence protocol — Pareto validation for design claims.

Structured notes only. No native execution in this layer.
"""

from __future__ import annotations

from typing import Any


def playtest_session(
    title: str,
    focus: str = "critical path",
    build_id: str = "vertical-slice",
) -> dict[str, Any]:
    return {
        "title": title,
        "build_id": build_id,
        "focus": focus,
        "observer_notes": [
            "Where did the player hesitate?",
            "Was the clue found before the gate?",
            "Was failure readable?",
            "Did any soft-lock occur?",
            "Which verb felt unclear?",
        ],
        "evidence_to_capture": [
            "timestamped notes",
            "flag/inventory state at stuck points",
            "screenshot or description of fail feedback",
        ],
        "decision": "approve slice | revise clue/feedback | cut scope",
    }


def evidence_bar() -> list[str]:
    return [
        "Claim of fairness supported by at least one observed play",
        "Critical path completed without external guide",
        "Era constraints not violated in the tested segment",
        "Operator signs the session note before phase advance",
    ]


def playtest_catalog() -> dict[str, Any]:
    """Pair Jeeves design checks with their review guidance. No game is run here.

    Checklist text identifies the check across revisions. Bind by a unique prefix
    instead of an array position so a reorder cannot associate the wrong advice.
    """
    from . import (
        actionable_checklists, boss_arena, boss_battle_checklist, boss_intro,
        boss_openings, boss_phases, boss_retry, boss_reward, boss_tells,
        camera_scroll, cutscene_audio, cutscene_camera, cutscene_checklist,
        cutscene_handoff, cutscene_length, cutscene_pacing, cutscene_readability,
        cutscene_skip, depth_sorting, difficulty_curve, enemy_behavior,
        enemy_checklist, enemy_economy, enemy_fairness, enemy_placement,
        enemy_readability, enemy_telegraph, hud_minimal, landmark_navigation,
        layer_composition, lighting_readability, menu_accessibility, menu_checklist,
        menu_feedback, menu_hierarchy, menu_input, menu_pause, menu_readability,
        menu_settings, motion_comfort, onboarding_flow, optional_branch,
        parallax_checklist, parallax_layers, provenance_gate, rest_area, set_piece,
        sprite_animation, sprite_budget, sprite_checklist, sprite_export,
        sprite_palette, sprite_reuse, sprite_silhouette, sprite_states,
        stage_checklist, stage_flow, stage_pacing, stage_transition, ui_checklist,
        ui_dialog, ui_focus, ui_inventory, ui_notification, ui_prompt, ui_safe_area,
        vertical_slice_template, vfx_budget,
    )

    def track(key: str, title: str, checklist: list[str], guides: dict[str, list[str]]) -> dict[str, Any]:
        checks = []
        remaining = dict(guides)
        for criterion in checklist:
            match = [prefix for prefix in remaining if criterion.startswith(prefix)]
            if len(match) != 1:
                raise ValueError(f"Unmatched review guidance in {key}")
            checks.append({"criterion": criterion, "guidance": remaining.pop(match[0])})
        if remaining:
            raise ValueError(f"Unused review guidance in {key}")
        return {"key": key, "title": title, "checks": checks}

    session = playtest_session("")
    design = actionable_checklists.all_checklists()
    onboarding = onboarding_flow.onboarding("")
    flow = stage_flow.stage_flow("")
    provenance = provenance_gate.catalog_policy()
    credits = ["Record " + ", ".join(provenance["required"]), "Exclude " + ", ".join(provenance["forbidden"])]
    depth = layer_composition.composition_stack()
    camera = camera_scroll.camera_spec()
    light = lighting_readability.lighting_rules()
    motion = motion_comfort.motion_rules()
    budget = vfx_budget.vfx_budget()
    cue = enemy_telegraph.telegraph("")
    tells = boss_tells.tells([])
    return {
        "schema_version": "skeleton.jeeves.manual_playtest.v1",
        "observer_notes": session["observer_notes"],
        "evidence_to_capture": session["evidence_to_capture"],
        "tracks": [
            track("slice", "First playable", vertical_slice_template.vertical_slice("")["acceptance"], {
                "Player can": [*onboarding["steps"], onboarding["done_when"]],
                "No soft-lock": [flow["connectivity"], *difficulty_curve.spike_check()],
                "Clue visible": flow["rules"],
                "Era constraints": sprite_budget.sprite_budget()["rules"],
                "Operator": evidence_bar(),
            }),
            track("stage", "Level design", stage_checklist.stage_checklist(), {
                "Entry": onboarding["steps"],
                "Critical path": [flow["connectivity"], *onboarding["rules"]],
                "Every gate": flow["rules"],
                "Intensity": stage_pacing.pacing_map()["rules"],
                "At least": landmark_navigation.landmark_plan("")["rules"],
                "Set piece": set_piece.set_piece("")["requirements"],
                "Rest area": rest_area.rest_area("")["properties"],
                "Optional": optional_branch.optional_branch("")["rules"],
                "Transition": stage_transition.transition("", "")["includes"],
                "Era": credits,
            }),
            track("enemy", "Enemies", enemy_checklist.enemy_checklist(), {
                "Unique": enemy_readability.readability()["rules"],
                "States": enemy_behavior.behavior_machine("")["states"],
                "Dangerous": cue["requirements"],
                "Reactable": [cue["test"], *difficulty_curve.spike_check()],
                "Behavior": enemy_behavior.behavior_machine("")["rules"],
                "First": enemy_placement.placement_rules()["rules"],
                "Damage": enemy_fairness.fairness_rules()["rules"],
                "Placement": enemy_economy.pressure_model()["rules"],
                "Bosses": boss_retry.retry()["rules"],
                "Era": sprite_budget.sprite_budget()["rules"],
            }),
            track("boss", "Boss fights", boss_battle_checklist.boss_battle_checklist(), {
                "Intro": boss_intro.intro("")["rules"],
                "Each attack": tells["rules"],
                "Tells": cue["requirements"],
                "Phases": boss_phases.phases("")["rules"],
                "Arena": boss_arena.arena("")["rules"],
                "Punish": boss_openings.openings()["rules"],
                "Retry": boss_retry.retry()["rules"],
                "Victory": boss_reward.reward()["rules"],
                "No soft-lock": enemy_economy.pressure_model()["rules"],
                "Era": sprite_budget.sprite_budget()["rules"],
            }),
            track("menu", "Menus and controls", menu_checklist.menu_checklist(), {
                "Depth": menu_hierarchy.hierarchy()["rules"],
                "Current": menu_hierarchy.hierarchy()["rules"],
                "Text": menu_readability.readability()["rules"],
                "Focus": ui_focus.focus_rules()["indicators"],
                "Confirm": menu_input.input_map()["rules"],
                "Every": menu_feedback.feedback()["rules"],
                "Settings": menu_settings.settings_set()["rules"],
                "Pause": menu_pause.pause_spec()["rules"],
                "Quit": menu_pause.pause_spec()["includes"],
                "No menu": menu_accessibility.accessibility()["minimum"],
            }),
            track("ui", "Gameplay interface", ui_checklist.ui_checklist(), {
                "HUD": hud_minimal.hud_spec()["rules"],
                "Nothing": ui_focus.focus_rules()["indicators"],
                "Focus": ui_focus.focus_rules()["rules"],
                "Prompts": ui_prompt.prompt_spec()["rules"],
                "Inventory": ui_inventory.inventory_ui()["rules"],
                "Dialogue": ui_dialog.dialogue_ui()["rules"],
                "Notifications": ui_notification.notification()["rules"],
                "Essential": ui_safe_area.safe_area()["rules"],
                "Playfield": parallax_layers.readability_check(),
                "Era": sprite_palette.palette_budget()["rules"],
            }),
            track("sprite", "Sprite animation", sprite_checklist.sprite_checklist(), {
                "Silhouette": sprite_silhouette.silhouette_rules()["rules"],
                "Black-only": sprite_silhouette.silhouette_rules()["rules"],
                "Palette": sprite_budget.sprite_budget()["track"],
                "Bright": sprite_palette.palette_budget()["rules"],
                "Required": sprite_states.state_set()["rules"],
                "Act/contact": sprite_animation.animation_set("use")["rules"],
                "Frame count": sprite_budget.sprite_budget()["rules"],
                "Export": sprite_export.export_spec("", "")["required_meta"],
                "Reuse": sprite_reuse.reuse_policy()["prefer"],
                "Provenance": credits,
            }),
            track("camera", "Camera and depth", parallax_checklist.parallax_checklist(), {
                "Layer count": depth["bottom_to_top"],
                "Speeds": [camera["parallax_link"], motion["max_relative_speed"]],
                "Playfield": [light["contrast"], light["palette"]],
                "Interactive": [depth["rule"]],
                "Depth": depth_sorting.depth_rules()["rules"],
                "Camera": [camera["bounds"], camera["dead_zone"], camera["look_ahead"]],
                "VFX": [budget["rule"], "Prioritize " + ", then ".join(budget["priority"])],
                "Reduced-motion": [motion["reduced_motion"]],
                "Provenance": [depth["export"], *credits],
                "Squint": [light["check"], motion["test"]],
            }),
            track("scene", "Cutscenes", cutscene_checklist.cutscene_checklist(), {
                "Skippable": cutscene_skip.skip_rules()["rules"],
                "Required": cutscene_handoff.handoff()["rules"],
                "Length": cutscene_length.length_budget()["rules"],
                "Speaker": cutscene_readability.readability()["rules"],
                "Pacing": cutscene_pacing.pacing()["rules"],
                "Camera": cutscene_camera.camera()["rules"],
                "Audio": cutscene_audio.audio()["rules"],
                "Handoff": cutscene_handoff.handoff()["rules"],
                "No soft-lock": cutscene_skip.skip_rules()["rules"],
                "Era": [budget["rule"], *credits],
            }),
            track("release", "Production review", design["production_gate"], {
                "Vertical": vertical_slice_template.vertical_slice("")["acceptance"],
                "Design": design["design_review"],
                "Asset": credits,
                "QA": design["ux_pass"],
                "Content-lock": vertical_slice_template.content_lock_criteria(),
                "Rollback": [
                    "Keep the previous working package and its build identifier",
                    "Rehearse restoring it with a copy of a saved game",
                    "Record compatibility issues and a recovery owner",
                ],
            }),
        ],
    }
