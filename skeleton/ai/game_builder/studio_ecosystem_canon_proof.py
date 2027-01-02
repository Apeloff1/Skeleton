"""Deterministic source-bound canon contradiction and closure proof for authors.

Checks the original authored blueprint before playable handoff. Unproven
ending predicates are surfaced as explicit obligations, not fabricated wins.
"""
from __future__ import annotations

from hashlib import sha256
import json
from typing import Any, Mapping

from .studio_ecosystem_quest import StudioQuestError, compile_quest_program
from .studio_ecosystem_story_html import story_source

MAX_CANON_SOURCE_BYTES = 128 * 1024
MAX_CANON_ISSUES = 128


def _canonical(value: object) -> bytes:
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"),
                          ensure_ascii=True, allow_nan=False).encode("ascii")
    except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
        raise StudioQuestError("noncanonical canon proof source") from exc


def _text(value: object) -> str:
    if type(value) is not str or not value or value.strip() != value:
        raise StudioQuestError("invalid canon source identifier")
    if len(value.encode("utf-8", "strict")) > 512 or any(ord(c) < 32 for c in value):
        raise StudioQuestError("unbounded canon source identifier")
    return value


def canon_scene_view(documents: Mapping[str, Any]) -> tuple[dict, dict, bool]:
    """Bind the two original three-act templates without rewriting quest sources.

    The guide or witness frames discovery and restoration. The opposing NPC
    owns the dispute. These are staging roles only, never evidence of speech.
    Require the full original ordering before assigning any positional IDs.
    """
    narrative, scene = documents["narrative"], documents["scene"]
    canon = narrative.get("canon")
    if type(canon) is not dict or not ({"causal_order", "no_unresolved_plot_threads"} & canon.keys()):
        return narrative, scene, False

    cast, quest = documents["cast"], documents["quest"]
    project = narrative.get("project_id")
    if (project != f"studio_{narrative.get('genre')}_{narrative.get('biome')}"
            or any(part.get("project_id") != project
                   or part.get("genre") != narrative.get("genre")
                   or part.get("biome") != narrative.get("biome")
                   or part.get("release_certified") is not False
                   or part.get("schema") != f"skeleton.game_builder.studio_ecosystem.{key}.v1"
                   for key, part in (("cast", cast), ("scene", scene),
                                     ("quest", quest), ("narrative", narrative)))):
        raise StudioQuestError("inconsistent legacy canon ownership")

    if "causal_order" in canon:
        order = ["arrival", "dispute", "repair"]
        stages = order
        actors = ["guide", "antagonist"]
        stage_key, site_key = "quest", "location"
        episode_keys = {"id", "location", "quest", "trigger", "objects"}
        continuity = scene.get("continuity")
        if (set(canon) != {"landmark", "critical_resource", "causal_order", "continuity_review_required"}
                or canon["causal_order"] != order or type(continuity) is not dict
                or set(continuity) != {"state_keys", "carry_forward"}
                or "cross_scene_state" in scene or "stages" in quest):
            raise StudioQuestError("ambiguous legacy causal order")
    else:
        order = ["arrival", "negotiation", "restoration"]
        stages = ["survey", "mediate", "deliver"]
        actors = ["witness", "rival"]
        stage_key, site_key = "quest_stage", "setting"
        episode_keys = {"id", "setting", "quest_stage", "environmental_trigger", "interactive_objects"}
        continuity = {"state_keys": scene.get("cross_scene_state")}
        if (set(canon) != {"immutable_location", "critical_resource", "no_unresolved_plot_threads"}
                or "continuity" in scene or "stage_graph" in quest):
            raise StudioQuestError("ambiguous legacy continuity")

    beats, episodes = narrative.get("plot_beats"), scene.get("episode_plan")
    hero, support = cast.get("protagonist"), cast.get("support")
    states = continuity["state_keys"]
    if (type(hero) is not dict or hero.get("id") != "hero"
            or type(support) is not list or any(type(npc) is not dict for npc in support)
            or [npc.get("id") for npc in support] != actors
            or type(states) is not list or not states or any(type(k) is not str or not k for k in states)
            or len(set(states)) != len(states)
            or type(episodes) is not list or type(beats) is not list
            or len(episodes) != 3 or len(beats) != 3):
        raise StudioQuestError("invalid legacy cast, state or acts")
    linked = []
    speakers = (actors[0], actors[1], actors[0])
    for index, (episode, beat) in enumerate(zip(episodes, beats, strict=True)):
        if (type(episode) is not dict or set(episode) != episode_keys
                or episode["id"] != order[index] or episode[stage_key] != stages[index]
                or type(beat) is not dict or set(beat) != {"act", "name", "cause", "effect"}
                or type(beat["act"]) is not int or beat["act"] != index + 1):
            raise StudioQuestError("ambiguous legacy scene or beat order")
        linked.append({**episode, "quest_stage": stages[index], "site": _text(episode[site_key]),
                       "dialogue_hook": speakers[index]})

    return (
        {**narrative, "canon": {**canon, "era_order": order, "critical_characters": ["hero", *actors]},
         "plot_beats": [{**beat, "id": sid} for beat, sid in zip(beats, order, strict=True)]},
        {**scene, "episode_plan": linked, "continuity": {**continuity, "canonical_order": order}},
        True,
    )


def audit_canon_source(documents: Mapping[str, Any], *, authorized: bool) -> dict[str, object]:
    """Check era/scene/quest/cast consistency and explicit ending obligations."""
    if authorized is not True:
        raise PermissionError("canon proof requires operator authorization")
    if not isinstance(documents, Mapping):
        raise StudioQuestError("canon proof requires original source documents")
    sections = {name: documents.get(name)
                for name in ("narrative", "cast", "scene", "quest")}
    if any(type(part) is not dict for part in sections.values()):
        raise StudioQuestError("canon proof requires four authored source sections")
    raw = _canonical(sections)
    if len(raw) > MAX_CANON_SOURCE_BYTES:
        raise StudioQuestError("canon proof source exceeds byte budget")
    source_digest = sha256(raw).hexdigest()
    program = compile_quest_program(documents)
    story = story_source(documents)
    narrative, scene, _ = canon_scene_view(sections)
    cast = sections["cast"]
    episodes = scene.get("episode_plan")
    beats = narrative.get("plot_beats")
    canon = narrative.get("canon")
    continuity = scene.get("continuity")
    if (type(episodes) is not list or type(beats) is not list
            or type(canon) is not dict or type(continuity) is not dict
            or len(episodes) != len(program.stages)
            or len(beats) != len(episodes)):
        raise StudioQuestError("canon proof requires bounded aligned authored acts")
    if len(episodes) > 64 or len(program.endings) > 16:
        raise StudioQuestError("canon proof exceeds authored graph budget")
    issues: list[dict[str, object]] = []

    def issue(kind: str, index: int | None, expected: object, actual: object) -> None:
        if len(issues) >= MAX_CANON_ISSUES:
            raise StudioQuestError("canon contradiction budget exhausted")
        issues.append({"kind": kind, "index": index,
                       "expected": expected, "actual": actual})

    scene_ids = []
    actors = cast.get("support")
    protagonist = cast.get("protagonist")
    if type(actors) is not list or type(protagonist) is not dict:
        raise StudioQuestError("canon proof requires typed cast")
    cast_ids = {_text(protagonist.get("id"))}
    for actor in actors:
        if type(actor) is not dict:
            raise StudioQuestError("invalid authored cast member")
        ident = _text(actor.get("id"))
        if ident in cast_ids:
            issue("duplicate_cast_id", None, "unique", ident)
        cast_ids.add(ident)
    for index, (stage, episode, beat) in enumerate(
        zip(program.stages, episodes, beats, strict=True)
    ):
        if type(episode) is not dict or type(beat) is not dict:
            raise StudioQuestError("invalid authored act record")
        scene_id = _text(episode.get("id"))
        scene_ids.append(scene_id)
        if _text(episode.get("quest_stage")) != stage.key:
            issue("scene_quest_mismatch", index, stage.key, episode["quest_stage"])
        if _text(beat.get("id")) != scene_id:
            issue("plot_beat_mismatch", index, scene_id, beat["id"])
        hook = _text(episode.get("dialogue_hook"))
        if hook not in cast_ids:
            issue("unbound_dialogue_hook", index, "known_cast_id", hook)
        if story["stages"][index]["scene_id"] != scene_id:
            issue("compiled_scene_mismatch", index, scene_id,
                  story["stages"][index]["scene_id"])
    if len(set(scene_ids)) != len(scene_ids):
        issue("duplicate_scene_id", None, "unique", scene_ids)
    for kind, source in (
        ("era_order", canon.get("era_order")),
        ("scene_canonical_order", continuity.get("canonical_order")),
    ):
        if type(source) is not list or any(type(item) is not str for item in source):
            raise StudioQuestError("invalid authored canon order")
        if source != scene_ids:
            issue(kind, None, scene_ids, source)
    critical = canon.get("critical_characters")
    if type(critical) is not list:
        raise StudioQuestError("invalid authored critical cast")
    for ident in critical:
        if _text(ident) not in cast_ids:
            issue("missing_critical_cast", None, "known_cast_id", ident)
    earned = {stage.key for stage in program.stages}
    earned.update(stage.reward for stage in program.stages)
    earned.update(token for stage in program.stages
                  for _, tokens in stage.choice_effects for token in tokens)
    ending_obligations = [
        {"ending_id": ending_id,
         "authored_predicates": list(requirements),
         "unproven_predicates": [predicate for predicate in requirements
                                 if predicate not in earned],
         "external_evidence_required": any(predicate not in earned
                                            for predicate in requirements)}
        for ending_id, requirements in program.endings
    ]
    if sha256(_canonical({name: documents.get(name) for name in sections})).hexdigest() != source_digest:
        raise StudioQuestError("canon source changed during proof")
    payload: dict[str, object] = {
        "schema": "skeleton.game_builder.studio_canon_proof.v1",
        "project_id": program.project_id,
        "source_digest": source_digest,
        "quest_source_digest": program.source_digest,
        "checked_scene_count": len(episodes),
        "checked_cast_count": len(cast_ids),
        "canon_consistent": not issues,
        "issues": issues,
        "ending_obligations": ending_obligations,
        "all_endings_proven": not issues and all(
            not ending["unproven_predicates"] for ending in ending_obligations
        ),
        "originality_rights_verified": False,
        "native_genre_runtime_verified": False,
        "release_certified": False,
    }
    payload["proof_digest"] = sha256(_canonical(payload)).hexdigest()
    return payload
