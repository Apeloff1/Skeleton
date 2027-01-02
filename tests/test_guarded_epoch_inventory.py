"""The guarded inventory must never write or identify a conversation owner."""
from __future__ import annotations

from collections import defaultdict
from contextlib import contextmanager
from dataclasses import replace
import json
from types import SimpleNamespace

from bson import Int64, ObjectId
from pymongo import ReadPreference
import pytest

from skeleton.app import guarded_epoch_inventory as inventory
from skeleton.app.guarded_migration import GuardedMigrationError
from skeleton.persistence.mongo_source_epoch import MongoCanonicalSourceEpoch
from skeleton.persistence.source_writer_custody import COLLECTIONS, SourceDeploymentBinding


BINDING = SourceDeploymentBinding("local", 3, "guarded-local", "dialog", "memory", "epochs", "a" * 64)
TENANT = "tenant-private"
ACTOR = "private-subject"
RECORD = dict(tenant_id=TENANT, subject_id=ACTOR)
THREAD = dict(_id="private-thread", tenant_id=TENANT, owner_id=ACTOR)


def epoch(tenant=TENANT, actor=ACTOR):
    return dict(
        _id=MongoCanonicalSourceEpoch._key(tenant, actor), tenant_id=tenant, actor_id=actor,
        source_binding_sha256=BINDING.digest, source_writer_protocol=BINDING.protocol_version,
        phase="stable", epoch=Int64(2**42), writer_token=None,
    )


class Client:
    """Only exposes the commands and projected reads granted to this check."""

    def __init__(self):
        self.options = SimpleNamespace(retry_reads=False, retry_writes=False)
        self.admin = self
        hosts = [f"mongo-{n}:27017" for n in range(3)]
        self.hello = dict(
            ok=1, isWritablePrimary=True, setName=BINDING.replica_set,
            hosts=hosts, me=hosts[0], primary=hosts[0], electionId=ObjectId(), setVersion=1,
            topologyVersion={"processId": ObjectId(), "counter": Int64(11)},
        )
        self.auth = dict(ok=1.0, authInfo={
            "authenticatedUsers": [dict(user="engine-private", db="admin")],
            "authenticatedUserRoles": [dict(role="source-consumer", db="admin")],
        })
        self.rows = defaultdict(list)
        self.epochs = {}
        self.events = []
        self.closed = []
        self.probes = []

    def command(self, name, *, read_preference):
        assert read_preference == ReadPreference.PRIMARY
        self.events.append(name)
        return {"hello": self.hello, "connectionStatus": self.auth}[name]

    def __getitem__(self, database):
        def get_collection(name, *, read_concern, read_preference, **kw):
            assert read_preference == ReadPreference.PRIMARY
            if name == "canonical_source_epochs":
                assert database == BINDING.epoch_database
                assert read_concern.level == "linearizable"
                return SimpleNamespace(find_one=self.probe)
            assert read_concern.level == "majority"
            group = "conversation" if name in COLLECTIONS["conversation"] else "memory"
            assert name in COLLECTIONS[group] and database == getattr(BINDING, group + "_database")

            @contextmanager
            def find(query, *, projection, limit, max_time_ms, batch_size):
                assert query == {} and 1 <= limit <= 10001 and 0 < max_time_ms <= 5000
                assert 0 < batch_size <= 64
                assert not {"content", "metadata", "result", "record", "owner_token"} & projection.keys()
                self.events.append(name)
                try:
                    yield iter(self.rows[name][:limit])
                finally:
                    self.closed.append(name)

            return SimpleNamespace(find=find)

        return SimpleNamespace(get_collection=get_collection)

    def probe(self, query, *, projection, max_time_ms):
        assert set(query) == {"_id"} and 0 < max_time_ms <= 2000
        assert "delivery_authorizations" not in projection
        self.probes.append(query["_id"])
        return self.epochs.get(query["_id"])


def test_scopes_are_deduplicated_per_tenant_across_all_canonical_sources():
    client = Client()
    client.rows.update({
        "conversation_threads": [THREAD],
        "conversation_messages": [{"thread_id": THREAD["_id"]}],
        "chat_attachments": [dict(tenant_id=TENANT, owner_id="attendee")],
        "conversation_memento_frames": [dict(tenant_id=TENANT, owner_id=ACTOR)],
        "canonical_memory_records": [RECORD],
        "canonical_memory_idempotency": [dict(tenant_id=TENANT, result=RECORD)],
        "canonical_memory_revisions": [dict(tenant_id="second", record=dict(RECORD, tenant_id="second"))],
        "canonical_memory_projection_outbox": [
            dict(tenant_id=TENANT, record=dict(RECORD, subject_id="old-owner")),
        ],
    })
    for row in [epoch(), dict(epoch("second"), phase="writing", writer_token="token", epoch=3),
                dict(epoch(actor="old-owner"), phase="revoked", epoch=5)]:
        client.epochs[row["_id"]] = row
    report = inventory.inspect_actor_epochs(client, BINDING, limit=8)
    assert report["complete"] and not report["truncated"] and report["scanned"] == 8
    assert report["actors"] == len(client.probes) == 4
    assert (report["stable"], report["unstable"], report["missing"], report["invalid_epochs"]) == (1, 2, 1, 0)
    assert sorted(client.closed) == sorted(report["source_rows"]) == sorted(client.rows)
    assert client.events[:2] == client.events[-2:][::-1] == ["hello", "connectionStatus"]
    assert not any(report[k] for k in (
        "guarded_local_ai_ready", "writes_performed", "migration_authorized", "writer_quiescence_verified"
    ))
    for private in (ACTOR, TENANT, "engine-private", "attendee", "old-owner", "private-thread", BINDING.digest):
        assert private not in json.dumps(report)


@pytest.mark.parametrize("change", [
    {"source_binding_sha256": "b" * 64}, {"source_writer_protocol": "legacy"},
    {"tenant_id": "foreign"}, {"actor_id": "foreign"}, {"_id": "wrong"},
    {"epoch": True}, {"epoch": 0}, {"epoch": 3}, {"epoch": 2**63},
    {"epoch": 2.0}, {"epoch": type("Spoof", (int,), {})(2)}, {"writer_token": "unreleased"},
    {"phase": "writing"}, {"phase": "odd"}, {"phase": None},
])
def test_malformed_or_foreign_epoch_never_counts_as_stable_or_absent(change):
    client = Client()
    client.rows["canonical_memory_records"].append(RECORD)
    doc = epoch()
    client.epochs[doc["_id"]] = dict(doc, **change)
    report = inventory.inspect_actor_epochs(client, BINDING)
    assert report["actors"] == report["invalid_epochs"] == 1
    assert not report["complete"] and report["stable"] == report["missing"] == 0


@pytest.mark.parametrize("collection,row", [
    ("conversation_messages", {"thread_id": "orphan"}),
    ("conversation_messages", {"thread_id": THREAD["_id"], "owner_id": "different"}),
    ("conversation_threads", THREAD), ("chat_attachments", {"tenant_id": TENANT, "owner_id": " "}),
    ("conversation_memento_frames", dict(tenant_id="foreign", owner_id=ACTOR, thread_id=THREAD["_id"])),
    ("chat_attachments", dict(tenant_id=TENANT, owner_id="foreign", thread_id=THREAD["_id"])),
    ("canonical_memory_idempotency", dict(tenant_id=TENANT, status="pending")),
    ("canonical_memory_idempotency", dict(tenant_id=TENANT, status="pending", result=RECORD)),
    ("canonical_memory_revisions", dict(tenant_id="other", record=RECORD)),
    ("canonical_memory_revisions", dict(tenant_id=TENANT, record=RECORD, subject_id="spoof")),
    ("canonical_memory_projection_outbox", dict(tenant_id=TENANT, record=[RECORD])),
    ("canonical_memory_records", dict(RECORD, subject_id="ü" * 257)),
    ("canonical_memory_records", dict(RECORD, tenant_id="\x01")),
    ("canonical_memory_records", None),
])
def test_unresolved_scope_withholds_counts(collection, row):
    client = Client()
    client.rows["conversation_threads"].append(THREAD)
    client.rows[collection].append(row)
    report = inventory.inspect_actor_epochs(client, BINDING)
    assert not report["complete"] and report["invalid_source_rows"] == 1
    assert not client.probes
    assert all(report[k] is None for k in ("missing", "stable", "unstable", "actors", "invalid_epochs"))


@pytest.mark.parametrize("tail", ["conversation_threads", "canonical_memory_records"])
def test_global_budget_observes_overflow_even_in_later_collections(tail):
    client = Client()
    client.rows["conversation_threads"].append(THREAD)
    client.rows[tail].append(RECORD)
    report = inventory.inspect_actor_epochs(client, BINDING, limit=1)
    assert report["truncated"] and not report["complete"]
    assert report["scanned"] == 1 and report["actors"] is None and report["missing"] is None
    assert not client.probes and client.closed[-1] == tail


@pytest.mark.parametrize("limit", [0, True, -1, 1.5, "2", 10001])
def test_invalid_input_refused_before_reads(limit):
    client = Client()
    with pytest.raises(GuardedMigrationError):
        inventory.inspect_actor_epochs(client, BINDING, limit=limit)
    with pytest.raises(GuardedMigrationError):
        inventory.inspect_actor_epochs(client, replace(BINDING, epoch_database="memory"))
    assert client.events == []


@pytest.mark.parametrize("mutation", ["topology", "identity", "driver", "timeout", "retry"])
def test_changes_or_database_failures_withhold_inventory_and_redact_errors(monkeypatch, mutation):
    client = Client()
    client.rows["conversation_threads"].append(THREAD)
    original = client.probe

    def probe(*args, **kwargs):
        if mutation == "driver":
            raise RuntimeError(ACTOR)
        if mutation == "identity":
            client.auth["authInfo"]["authenticatedUsers"][0]["user"] = "changed"
        if mutation == "topology":
            client.hello["topologyVersion"]["processId"] = ObjectId()
        return original(*args, **kwargs)

    client.probe = probe
    if mutation == "timeout":
        ticks = iter([0, 31])
        monkeypatch.setattr(inventory, "monotonic", lambda: next(ticks))
    if mutation == "retry":
        client.options.retry_reads = True
    with pytest.raises(GuardedMigrationError) as err:
        inventory.inspect_actor_epochs(client, BINDING)
    assert ACTOR not in str(err.value) and err.value.__context__ is None


def test_empty_sources_and_recovery_after_explicit_operator_correction():
    client = Client()
    empty = inventory.inspect_actor_epochs(client, BINDING, limit=1)
    assert empty["complete"] and empty["actors"] == empty["scanned"] == 0
    assert not empty["guarded_local_ai_ready"] and not client.probes
    client.rows["canonical_memory_records"].append(RECORD)
    missing = inventory.inspect_actor_epochs(client, BINDING, limit=1)
    assert missing["missing"] == 1 and not client.epochs
    doc = epoch()
    client.epochs[doc["_id"]] = dict(doc, epoch=2)
    stable = inventory.inspect_actor_epochs(client, BINDING, limit=1)
    assert stable["stable"] == 1 and stable["complete"] and not stable["guarded_local_ai_ready"]
