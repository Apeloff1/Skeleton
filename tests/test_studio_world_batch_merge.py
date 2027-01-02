"""Source-backed three-way merges for append-only Jeeves world workflows."""
from __future__ import annotations

from copy import deepcopy

import pytest

from skeleton.ai.agents.jeeves.studio_world_tool_router import world_tool_catalog
from skeleton.ai.game_builder.studio_ecosystem_canon_proof import audit_canon_source
from skeleton.ai.game_builder.studio_ecosystem_catalog import read_blueprint
from skeleton.ai.game_builder.studio_ecosystem_quest import StudioQuestError
from skeleton.ai.game_builder.studio_world_batch import compile_world_batch_plan
from skeleton.ai.game_builder.studio_world_batch_merge import (
    PROMPT, merge_world_batch_plans, propose_world_batch_merge,
    render_world_batch_merge_html, replay_world_batch_merge,
)


def _requests():
    catalog = world_tool_catalog()
    schemas = {
        row["name"]: row["descriptor"]["parameters"]["properties"]["schema"]["const"]
        for row in catalog["tools"]
        if row["name"] in {"studio_faction_reputation", "studio_original_quest_hints"}
    }
    base, hints = [], []
    for project in ("studio_arena_fighting_glacial_fjord", "studio_arena_fighting_copper_mesa"):
        digest = audit_canon_source(read_blueprint(project), authorized=True)["source_digest"]
        source = {"project_id": project, "expected_source_digest": digest}
        base.append({
            "tool": "studio_faction_reputation",
            "arguments": {**source, "schema": schemas["studio_faction_reputation"], "decisions": []},
        })
        hints.append({
            "tool": "studio_original_quest_hints",
            "arguments": {**source, "schema": schemas["studio_original_quest_hints"], "actions": []},
        })
    return base, hints, catalog["catalog_digest"]


def _plan(requests, catalog):
    return compile_world_batch_plan(requests, authorized=True, expected_catalog_digest=catalog)


def fork_plans():
    base, (fjord, mesa), catalog = _requests()
    return _plan(base, catalog), _plan([*base, fjord], catalog), _plan([*base, mesa], catalog)


def test_independent_worlds_merge_and_replay_without_authority_escalation():
    plans = fork_plans()
    result = propose_world_batch_merge(PROMPT, *plans, authorized=True)
    receipt = result["receipt"]
    assert receipt["unique_appended_count"] == 2
    assert receipt["merged_step_count"] == 4
    assert receipt["source_replay_verified"] is True
    assert receipt["file_write_performed"] is False
    assert receipt["native_runtime_verified"] is False
    assert receipt["release_certified"] is False
    assert receipt["merged_plan_digest"] == result["plan"]["plan_digest"]
    assert replay_world_batch_merge(result, *plans, authorized=True) == result
    html = render_world_batch_merge_html(result, *plans, authorized=True)
    assert b"Content-Security-Policy" in html
    assert receipt["merged_plan_digest"].encode() in html


def test_shared_step_obeys_both_forks_and_conflicting_order_fails():
    base, (fjord, mesa), catalog = _requests()
    baseline = _plan(base, catalog)
    left = _plan([*base, fjord], catalog)
    right = _plan([*base, mesa, fjord], catalog)
    result = merge_world_batch_plans(baseline, left, right, authorized=True)
    assert result["plan"] == right
    assert result["receipt"]["unique_appended_count"] == 2
    reverse = _plan([*base, fjord, mesa], catalog)
    with pytest.raises(StudioQuestError, match="conflicting concurrent step order"):
        merge_world_batch_plans(baseline, reverse, right, authorized=True)


def test_rewritten_ancestor_repeated_steps_and_conflicting_requests_fail():
    base, (fjord, _), catalog = _requests()
    baseline = _plan(base, catalog)
    left = _plan([*base, fjord], catalog)
    changed = deepcopy(fjord)
    changed["arguments"]["playable_manifest"] = True
    for requests, reason in (
        (base[::-1], "common ancestor"),
        (base[:1], "canonical world sources"),
        ([*base, base[0]], "ambiguous repeated steps"),
        ([*base, fjord, changed], "duplicate semantic slots"),
        ([*base, changed], "conflicting concurrent authoring"),
    ):
        right = _plan(requests, catalog)
        with pytest.raises(StudioQuestError, match=reason):
            merge_world_batch_plans(baseline, left, right, authorized=True)


def test_merge_replay_and_render_reject_forgery_and_missing_authorization():
    plans = fork_plans()
    with pytest.raises(PermissionError):
        merge_world_batch_plans(*plans, authorized=False)
    result = merge_world_batch_plans(*plans, authorized=True)
    for operation in (replay_world_batch_merge, render_world_batch_merge_html):
        with pytest.raises(PermissionError):
            operation(result, *plans, authorized=False)
        for section, key, value in (
            ("receipt", "release_certified", True),
            ("receipt", "source_projects", []),
            ("plan", "plan_digest", "0" * 64),
        ):
            forged = deepcopy(result)
            forged[section][key] = value
            with pytest.raises(StudioQuestError, match="canonical replay"):
                operation(forged, *plans, authorized=True)
