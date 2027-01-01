"""Review causal explanations against the original character's authored actions."""

import pytest

from skeleton.ai.game_builder.studio_ecosystem_quest import (
    StudioQuestError, compile_quest_program, start_quest,
)
from skeleton.ai.game_builder.studio_quest_cause_trace import (
    PROMPT, compile_quest_cause_handoff, compile_quest_cause_trace,
    propose_quest_cause_trace, replay_quest_cause_trace,
)
from tests.test_studio_quest_character_locale import fixture


def prepared():
    documents = fixture()[0]
    program = compile_quest_program(documents)
    initial = start_quest(documents, authorized=True)
    plan = propose_quest_cause_trace(
        documents, PROMPT, [["first", "help"]], authorized=True,
        expected_source_digest=program.source_digest, expected_initial_session_digest=initial.digest,
    )
    return documents, program, initial, plan


def test_ending_explanation_tracks_the_actual_quest_reward():
    documents, program, initial, plan = prepared()
    leases = {
        "authorized": True,
        "expected_source_digest": program.source_digest,
        "expected_initial_session_digest": initial.digest,
    }
    assert plan["reviewed"] is False
    with pytest.raises(StudioQuestError, match="unreviewed"):
        compile_quest_cause_trace(documents, plan, **leases)
    plan["reviewed"] = True
    trace = compile_quest_cause_trace(documents, plan, **leases)
    ending, = trace["ending_explanations"]
    assert ending["eligible"] and ending["ending_id"] == "good"
    predicate, = ending["predicates"]
    assert predicate["predicate"] == "earned_token"
    assert predicate["origin"]["alternative"] == "help"
    assert replay_quest_cause_trace(documents, trace, authorized=True) == trace
    predicate["origin"]["alternative"] = "leave"
    with pytest.raises(StudioQuestError, match="replay"):
        replay_quest_cause_trace(documents, trace, authorized=True)


def test_unearned_predicate_cannot_be_promoted_to_a_handoff():
    documents, program, initial, _ = prepared()
    leases = {
        "authorized": True,
        "expected_source_digest": program.source_digest,
        "expected_initial_session_digest": initial.digest,
    }
    plan = propose_quest_cause_trace(documents, PROMPT, [], **leases)
    plan["reviewed"] = True
    trace = compile_quest_cause_trace(documents, plan, **leases)
    assert trace["ending_explanations"][0]["missing_predicates"] == ["earned_token"]
    with pytest.raises(StudioQuestError, match="unearned"):
        compile_quest_cause_handoff(documents, trace, authorized=True)
