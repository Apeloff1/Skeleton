"""Exercise identity parsing and envelope metadata through the real event adapters."""

import json

import pytest

from skeleton.kernel.assurance import AssuranceEnvelope
from skeleton.kernel.assurance_event_bridge import bind_assurance
from skeleton.kernel.errors import InvalidIdentifierError
from skeleton.kernel.event_assurance_adapter import EventAssuranceAdapter
from skeleton.kernel.ids import AgentId, BlueprintId, MemoryId, PipelineRunId, SessionId, UserId, parse_any
from skeleton.kernel.primitives import DomainEvent


@pytest.mark.parametrize("kind", [AgentId, SessionId, MemoryId, PipelineRunId])
def test_generated_ids_survive_json_and_reject_other_namespaces(kind):
    wire = json.loads(json.dumps(kind.new()))
    assert kind.parse(wire) == wire
    assert isinstance(parse_any(wire), kind)
    for other in (AgentId, SessionId, MemoryId, PipelineRunId):
        if kind is not other:
            with pytest.raises(InvalidIdentifierError):
                other.parse(wire)
    for malformed in (wire[:-1], wire + "0", wire[:-1] + "g", wire + "\n", None):
        with pytest.raises(InvalidIdentifierError):
            kind.parse(malformed)
        with pytest.raises(InvalidIdentifierError):
            parse_any(malformed)


def test_explicit_names_are_available_only_by_choice():
    assert AgentId("ada") == "ada"
    with pytest.raises(InvalidIdentifierError):
        parse_any("ada")
    for kind in (UserId, BlueprintId):
        value = kind.new()
        assert parse_any(value) == value


@pytest.mark.parametrize("bad", ["", " ", " leading", "trailing ", "two\nlines", "a\x00b", None, 4])
def test_reject_invalid_identifiers_even_for_direct_construction(bad):
    with pytest.raises(InvalidIdentifierError):
        AgentId(bad)
    with pytest.raises(ValueError, match="source"):
        AssuranceEnvelope.create("task-1", bad, {})
    with pytest.raises(ValueError, match="task_id"):
        AssuranceEnvelope(bad, "worker-a", AssuranceEnvelope.digest({}))


def test_digest_is_payload_dependent_and_serializes_in_both_adapters():
    payload = {"b": 2, "a": 1}
    envelope = AssuranceEnvelope.create("task-1", "worker-a", payload)
    expected = AssuranceEnvelope.digest({"a": 1, "b": 2})
    assert expected != AssuranceEnvelope.digest({"a": 1, "b": 3})
    for current in (envelope, envelope.accept(), envelope.reject()):
        assert current.digest == current.payload_digest == expected
        event = bind_assurance(DomainEvent(topic="kernel.test", payload=payload), current)
        attached = EventAssuranceAdapter().attach_metadata(payload, current)
        for result in (event.payload, attached):
            metadata = json.loads(json.dumps(result))["assurance"]
            assert metadata["digest"] == expected
            assert metadata["state"] == current.state.value
    assert "assurance" not in payload
