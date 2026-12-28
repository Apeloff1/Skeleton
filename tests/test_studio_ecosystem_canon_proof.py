"""Original source canon proof and contradiction detection."""
from copy import deepcopy

import pytest

from skeleton.ai.game_builder.studio_ecosystem_catalog import read_blueprint
from skeleton.ai.game_builder.studio_ecosystem_canon_proof import audit_canon_source
from skeleton.ai.game_builder.studio_ecosystem_quest import StudioQuestError

PROJECT = "studio_arena_fighting_glacial_fjord"


def test_canon_proof_is_deterministic_and_does_not_mint_ending_evidence():
    docs = read_blueprint(PROJECT)
    proof = audit_canon_source(docs, authorized=True)
    assert proof == audit_canon_source(docs, authorized=True)
    assert proof["checked_scene_count"] == 3
    assert proof["canon_consistent"] is True
    assert proof["all_endings_proven"] is False
    assert any(e["external_evidence_required"] for e in proof["ending_obligations"])
    assert proof["release_certified"] is False


def test_canon_proof_reports_contradictory_era_and_unbound_dialogue():
    docs = deepcopy(read_blueprint(PROJECT))
    docs["narrative"]["canon"]["era_order"].reverse()
    docs["scene"]["episode_plan"][0]["dialogue_hook"] = "unlisted_person"
    proof = audit_canon_source(docs, authorized=True)
    kinds = {issue["kind"] for issue in proof["issues"]}
    assert "era_order" in kinds
    assert "unbound_dialogue_hook" in kinds
    assert proof["canon_consistent"] is False


def test_canon_proof_rejects_unauthorized_and_missing_sections():
    docs = read_blueprint(PROJECT)
    with pytest.raises(PermissionError):
        audit_canon_source(docs, authorized=False)
    broken = deepcopy(docs)
    del broken["cast"]
    with pytest.raises(StudioQuestError):
        audit_canon_source(broken, authorized=True)


def test_every_catalog_world_supports_source_bound_staging_and_factions():
    from skeleton.ai.game_builder.studio_ecosystem_catalog import catalog_index
    from skeleton.ai.game_builder.studio_ecosystem_dialogue_staging import compile_dialogue_staging
    from skeleton.ai.game_builder.studio_ecosystem_faction_reputation import simulate_faction_reputation
    from skeleton.ai.game_builder.studio_ecosystem_quest import compile_quest_program
    from skeleton.ai.game_builder.studio_ecosystem_social import compile_factions

    for row in catalog_index():
        docs = read_blueprint(row["id"])
        original = deepcopy(docs)
        quest = compile_quest_program(docs)
        proof = audit_canon_source(docs, authorized=True)
        assert proof["canon_consistent"], (row["id"], proof["issues"])
        assert proof["quest_source_digest"] == quest.source_digest
        assert proof["release_certified"] is False
        staging = compile_dialogue_staging(
            docs, [], authorized=True, expected_source_digest=proof["source_digest"])
        assert [card["quest_stage"] for card in staging["cards"]] == list(quest.stage_ids)
        assert staging["quest_source_digest"] == quest.source_digest
        assert all(card["dialogue_spoken_verified"] is False for card in staging["cards"])
        choice, deltas = compile_factions(docs).decisions[0]
        reputation = simulate_faction_reputation(
            docs, [choice], authorized=True, expected_source_digest=proof["source_digest"])
        assert reputation["steps"][0]["delta"] == dict(deltas)
        assert docs == original


@pytest.mark.parametrize("project", [
    "studio_puzzle_expedition_copper_mesa",
    "studio_aerial_traversal_amber_highlands",
])
def test_legacy_bindings_reject_mixed_or_ambiguous_sources(project):
    docs = read_blueprint(project)
    for record, key, value in (
        (docs["scene"]["episode_plan"][0], "dialogue_hook", "forged"),
        (docs["narrative"]["plot_beats"][0], "act", True),
        (docs["narrative"]["plot_beats"][1], "id", "arrival"),
        (docs["narrative"]["canon"], "era_order", ["arrival"]),
        (docs["cast"]["support"][1], "id", "unknown"),
        (docs["scene"], "project_id", PROJECT),
    ):
        old = record.get(key)
        record[key] = value
        with pytest.raises(StudioQuestError):
            audit_canon_source(docs, authorized=True)
        if old is None:
            del record[key]
        else:
            record[key] = old


def test_legacy_factions_reject_ambiguous_rules_and_unknown_deltas():
    from skeleton.ai.game_builder.studio_ecosystem_faction_reputation import simulate_faction_reputation

    docs = read_blueprint("studio_puzzle_expedition_copper_mesa")
    docs["cast"]["social_rules"] = []
    with pytest.raises(StudioQuestError, match="ambiguous"):
        simulate_faction_reputation(docs, [], authorized=True)
    del docs["cast"]["social_rules"]
    docs["cast"]["social_effects"][0]["unknown"] = 5
    with pytest.raises(StudioQuestError, match="ambiguous"):
        simulate_faction_reputation(docs, [], authorized=True)
