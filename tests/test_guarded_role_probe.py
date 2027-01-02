"""Observation-only Mongo diagnostics. No network, service secrets or activation."""
from copy import deepcopy
from dataclasses import replace
import json
from types import SimpleNamespace

from bson import Int64, ObjectId
import pytest
from pymongo import ReadPreference

from skeleton.app import guarded_role_probe as probe
from skeleton.persistence.source_writer_custody import SourceDeploymentBinding


HOSTS = ["mongo-0:27017", "mongo-1:27017", "mongo-2:27017"]
BINDING = SourceDeploymentBinding(
    "deployment-local", 3, "guarded-local", "game_conversation", "game_memory", "game_epoch", "e"*64,
)
HELLO = {
    "ok": 1.0, "setName": "guarded-local", "isWritablePrimary": True,
    "me": HOSTS[0], "primary": HOSTS[0], "hosts": HOSTS, "setVersion": 1,
    "electionId": ObjectId("a"*24),
    "topologyVersion": {"counter": Int64(7), "processId": ObjectId("b"*24)},
}


class Client:
    def __init__(self, user="writer", **hello):
        auth = {"authenticatedUsers": [{"db": "admin", "user": user}],
                "authenticatedUserRoles": [{"db": "admin", "role": "guarded_" + user}]}
        self.auth = [deepcopy({"ok": 1, "authInfo": auth}) for _ in range(2)]
        self.hellos = [deepcopy({**HELLO, **hello}) for _ in range(3)]
        self.calls = []
        self.admin = self
        self.options = SimpleNamespace(retry_reads=False, retry_writes=False)

    def command(self, name, *, read_preference):
        assert read_preference == ReadPreference.PRIMARY
        self.calls.append(name)
        return {"hello": self.hellos, "connectionStatus": self.auth}[name].pop(0)

    def __getitem__(self, db):
        self.calls.append(db)
        return self

    def get_collection(self, name, *, read_concern, read_preference):
        assert read_preference == ReadPreference.PRIMARY
        assert read_concern.level == "linearizable"
        self.calls.append(name)
        return self

    def find_one(self, query, *, projection, max_time_ms):
        assert query == {"_id": "__skeleton_primary_probe__"}
        assert projection == {"_id": 1} and 0 < max_time_ms <= 2000
        self.calls.append("read")


def observe(client=None, binding=BINDING, role="backend"):
    return probe.inspect_role_primary(client or Client(), binding, role=role)


def test_bound_split_namespaces_and_independent_principals():
    backend = Client()
    writer = observe(backend)
    assert backend.calls == [
        "hello", "connectionStatus", "game_epoch", "canonical_source_epochs",
        "read", "hello", "connectionStatus", "hello",
    ]
    engine = observe(Client("reader", hosts=HOSTS[::-1]), role="engine")
    raw = json.dumps([writer, engine])
    for sensitive in ("writer", "reader", "guarded-local", "mongo-0", "admin", "game_epoch",
                      "a"*24, "b"*24, "deployment-local", "game_memory", "game_conversation"):
        assert sensitive not in raw
    assert writer["primary_sha256"] == engine["primary_sha256"]
    assert writer["code"] == engine["code"] == "primary_observed"
    result = probe.compare_role_primaries(*json.loads(raw))
    assert result["code"] == "same_primary_observed"
    for report in (writer, engine, result):
        assert report["writes_performed"] is False
        assert report["guarded_local_ai_ready"] is False


def test_local_loopback_members_require_three_distinct_endpoints():
    binding = replace(BINDING, replica_set="local-rs")
    hosts = ["127.0.0.1:27131", "127.0.0.1:27132", "127.0.0.1:27133"]
    def check(hosts):
        return observe(Client(hosts=hosts, me=hosts[0], primary=hosts[0], setName="local-rs"), binding)
    assert check(hosts)["code"] == "primary_observed"
    for bad in ("localhost:27131", "[::1]:27132", "remote:27133", "127.0.0.1"):
        assert check([*hosts[:2], bad])["code"] == "primary_observation_unavailable"


@pytest.mark.parametrize("extra", [
    {"ok": False}, {"setName": "other"}, {"isWritablePrimary": 1},
    {"hosts": HOSTS[1:]}, {"hosts": [*HOSTS[:2], "remote:27017"]},
    {"hosts": [*HOSTS[:2], HOSTS[1]]}, {"passives": ["mongo-4:27017"]},
    {"me": "unknown:27017"}, {"primary": HOSTS[2]}, {"secondary": True},
    {"setVersion": False}, {"electionId": "b"*24}, {"topologyVersion": None},
    {"topologyVersion": {"processId": ObjectId(), "counter": Int64(2**63)}},
    {"topologyVersion": {"processId": ObjectId(), "counter": True}},
    {"topologyVersion": {"processId": "a"*24, "counter": 0}},
])
def test_invalid_primary_never_accesses_epochs(extra):
    client = Client(**extra)
    assert observe(client)["code"] == "primary_observation_unavailable"
    assert client.calls == ["hello"]


@pytest.mark.parametrize("mutation", [
    {"authenticatedUsers": []}, {"authenticatedUserRoles": []},
    {"authenticatedUsers": [{"db": "admin", "user": "a"}, {"db": "admin", "user": "b"}]},
    {"authenticatedUserRoles": [{"db": "admin", "role": "bad\x00role"}]},
])
def test_authentication_is_required_before_read(mutation):
    client = Client()
    client.auth[0]["authInfo"].update(mutation)
    assert observe(client)["code"] == "primary_observation_unavailable"
    assert "read" not in client.calls


@pytest.mark.parametrize("stage", [1, 2])
@pytest.mark.parametrize("change", [
    {"electionId": ObjectId()}, {"setVersion": 2},
    {"topologyVersion": {"processId": ObjectId("b"*24), "counter": 8}},
    {"topologyVersion": {"processId": ObjectId(), "counter": 7}},
])
def test_primary_rotation_including_final_authentication(stage, change):
    client = Client()
    client.hellos[stage].update(change)
    assert observe(client)["code"] == "primary_changed"


def test_credential_rotation_and_unavailable_read_are_redacted():
    client = Client()
    client.auth[1] = Client("changed").auth[0]
    assert observe(client)["code"] == "principal_changed"
    client = Client()
    client.auth[1]["authInfo"]["authenticatedUserRoles"][0]["role"] = "rotated"
    assert observe(client)["code"] == "principal_changed"

    def refuse(*args, **kwargs):
        raise RuntimeError("private driver failure")
    client = Client()
    client.find_one = refuse
    result = observe(client)
    assert result["code"] == "primary_observation_unavailable"
    assert "private" not in str(result)
    client.find_one = lambda *a, **kw: {"_id": "unexpected"}
    assert observe(client)["code"] == "unexpected_probe_record"


def test_no_opaque_connection_or_unbound_deployment():
    client = Client()
    assert observe(client, role="operator")["code"] == "role_configuration_required"
    assert observe(client, binding=BINDING.to_wire())["code"] == "role_configuration_required"
    client.options.retry_reads = True
    assert observe(client)["code"] == "nonretrying_client_required"
    client.options = None
    assert observe(client)["code"] == "primary_observation_unavailable"
    assert not client.calls


def test_cross_role_mismatch_and_same_account():
    writer = observe()
    def compare(**kw):
        return probe.compare_role_primaries(writer, observe(role="engine", **kw))["code"]
    assert compare() == "distinct_principals_required"
    assert compare(binding=replace(BINDING, generation=4)) == "deployment_mismatch"
    assert compare(client=Client("reader", electionId=ObjectId())) == "primary_mismatch"
    assert compare(client=Client("reader", topologyVersion={
        "counter": 7, "processId": ObjectId(),
    })) == "primary_mismatch"


def test_comparison_refuses_replay_damage_extra_fields_and_wrong_types(monkeypatch):
    monkeypatch.setattr(probe.time, "time_ns", lambda: 1_000_000_000_000)
    left, right = observe(), observe(Client("reader"), role="engine")
    failed = "fresh_role_observations_required"
    for value in (
        None, True, [], {}, {"role": "engine"}, left, {**right, "extra": "secret"},
        {**right, "primary_sha256": "0"*64}, {**right, "observed_at_ms": True},
        {**right, "writes_performed": 0}, {**right, "guarded_local_ai_ready": True},
        {**right, "principal_sha256": "a"*65536},
    ):
        result = probe.compare_role_primaries(left, value)
        assert result["code"] == failed and "secret" not in str(result)
    for clock in (999_999_000_000, 1_300_001_000_000):
        monkeypatch.setattr(probe.time, "time_ns", lambda: clock)
        assert probe.compare_role_primaries(left, right)["code"] == failed
