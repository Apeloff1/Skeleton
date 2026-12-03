"""Bounded, credential-free Mongo operator protocols and mutation ordering."""
from __future__ import annotations

import json
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace

import pytest

from scripts.guarded_operator.mongo import (
    MEMBERS, MONGOSH_COMMAND, MongoOperatorError, ReplicaObservation,
    build_migration_job, initialize_replica, wait_authenticated_members,
)
from skeleton.persistence.source_writer_custody import SourceDeploymentBinding


IDENTITY = "a" * 24


def _observation(index=0, *, state=None, primary=MEMBERS[0], identity=IDENTITY, created=False):
    return "SKL_GUARDED_MONGO_V2 " + json.dumps({
        "replica_set": "guarded-local", "replica_set_id": identity,
        "members": sorted(MEMBERS), "self": MEMBERS[index], "primary": primary,
        "state": state or ("PRIMARY" if index == 0 else "SECONDARY"), "created": created,
    })


def _binding():
    return SourceDeploymentBinding("local-test", 1, "guarded-local", "guarded_app", "guarded_memory",
                                   "guarded_epochs", "b" * 64).to_wire()


def test_replica_initialization_persists_identity_before_member_inspection():
    calls, events = [], []

    def execute(service, source, timeout):
        calls.append((service, source, timeout))
        events.append(service)
        return _observation(int(service[-1]), created=len(calls) == 1)

    result = initialize_replica(execute, observe_created=lambda identity: events.append(identity))
    assert result == ReplicaObservation(IDENTITY, MEMBERS[0], (MEMBERS[1], MEMBERS[2]))
    assert events == ["mongo-0", IDENTITY, "mongo-0", "mongo-1", "mongo-2"]
    assert all(0 < item[2] <= 10 for item in calls)
    assert '"initialize":true,"expected":null' in calls[0][1]
    assert all('"expected":"' + IDENTITY + '"' in item[1] for item in calls[1:])
    assert MONGOSH_COMMAND[-2:] == ("--file", "/dev/stdin")
    assert "readFileSync" in calls[0][1] and "password" in calls[0][1]


def test_resume_uses_only_exact_observed_identity_and_rejects_foreign_member():
    calls = []

    def execute(service, source, timeout):
        calls.append(source)
        return _observation(int(service[-1]), identity="c" * 24 if service == "mongo-2" else IDENTITY)

    with pytest.raises(MongoOperatorError, match="physical identity"):
        initialize_replica(execute, expected_replica_set_id=IDENTITY)
    assert all('"expected":"' + IDENTITY + '"' in source for source in calls)


@pytest.mark.parametrize("reply", [
    "SKL_GUARDED_MONGO_V2 {}",
    'SKL_GUARDED_MONGO_V2 {"error_code":74001}',
    'SKL_GUARDED_MONGO_V2 {"replica_set":"guarded-local","replica_set":"foreign"}',
    _observation() + "\n" + _observation(),
])
def test_replica_protocol_rejects_missing_ambiguous_or_unknown_observations(reply):
    with pytest.raises(MongoOperatorError):
        initialize_replica(lambda *_: reply, expected_replica_set_id=IDENTITY)


def test_replica_wait_has_one_bounded_deadline_and_no_error_secret_echo():
    now = [0.0]
    with pytest.raises(MongoOperatorError, match="SECONDARY"):
        initialize_replica(lambda service, *_: _observation(int(service[-1]), state="STARTING"),
                           expected_replica_set_id=IDENTITY, timeout_seconds=2,
                           clock=lambda: now[0], pause=lambda delay: now.__setitem__(0, now[0] + delay))
    assert now[0] == 2

    def failed(*_):
        raise RuntimeError("mongodb://private:do-not-print@localhost")

    with pytest.raises(MongoOperatorError) as error:
        initialize_replica(failed, expected_replica_set_id=IDENTITY)
    assert "do-not-print" not in str(error.value)


def test_authentication_wait_requires_all_three_final_replication_processes():
    now, calls = [0.0], []

    def execute(service, source, timeout):
        calls.append((service, source))
        if len(calls) <= 3:
            raise RuntimeError("private root password")
        return "SKL_GUARDED_MONGO_AUTH_V2\n"

    wait_authenticated_members(execute, timeout_seconds=2, clock=lambda: now[0],
                               pause=lambda delay: now.__setitem__(0, now[0] + delay))
    assert len(calls) == 6
    assert all("getCmdLineOpts" in source and "replSetName" in source for _, source in calls)


def test_migration_job_validates_closed_binding_and_has_no_credentials_in_source():
    replica = ReplicaObservation(IDENTITY, MEMBERS[0], (MEMBERS[1], MEMBERS[2]))
    source = build_migration_job(_binding(), replica, install_nonce="c" * 32)
    compile(source, "operator-job", "exec")
    assert 'Path("/run/operator")' in source
    assert 'Path("/run/mongo-secrets")' in source
    assert "traceback" not in source
    with pytest.raises(MongoOperatorError):
        build_migration_job(dict(_binding(), unsupported=True), replica, install_nonce="c" * 32)
    with pytest.raises(MongoOperatorError):
        build_migration_job(_binding(), replica, install_nonce="c" * 64)


def test_migration_job_orders_canonical_publication_principals_and_ttl_and_holds_uncertain_resume(tmp_path, monkeypatch, capsys):
    """Execute the real generated job against bounded fake Mongo observations.

    Canonical private-file custody and source binding parsers remain real. The
    fake Mongo server records each mutation, so a namespace index or principal
    preceding canonical migration publication fails this regression.
    """
    import skeleton.app.guarded_migration as canonical
    from pymongo.errors import OperationFailure

    tmp_path.chmod(0o700)
    events, stored, indexes = [], {}, {}
    binding = SourceDeploymentBinding.from_wire(_binding())
    credentials = {kind + suffix: ("mongodb://" + kind if suffix == "_uri" else kind)
                   for kind in ("backend", "engine") for suffix in ("_uri", "_user", "_role")}
    specs = canonical.source_role_specifications(binding)

    class Collection:
        def __init__(self, name):
            self.name = name

        def find_one(self, query):
            return stored.get("migration")

        def update_one(self, *args, **kwargs):
            raise OperationFailure("denied", code=13)

        def create_index(self, keys, **kwargs):
            assert "migration" in stored and "principals" in stored
            events.append("ttl:" + self.name)
            indexes[self.name] = [{"key": dict(keys), **kwargs}]
            return kwargs["name"]

        def list_indexes(self):
            return indexes[self.name]

    class Database:
        def __getitem__(self, name):
            return Collection(name)

        def get_collection(self, name, **kwargs):
            return Collection(name)

    class Client:
        def __init__(self, uri, **kwargs):
            self.uri = uri
            self.admin = self

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def __getitem__(self, name):
            return Database()

        def command(self, name, target=None):
            if name == "replSetGetConfig":
                return {"config": {"_id": "guarded-local", "settings": {"replicaSetId": IDENTITY},
                                   "members": [{"host": host} for host in MEMBERS]}}
            if name == "usersInfo":
                return {"users": [{"roles": [{"role": target, "db": "admin"}]}]}
            if name == "rolesInfo":
                return {"roles": [specs[target]]}
            if name == "connectionStatus":
                return {"authInfo": {"authenticatedUsers": [{"user": self.uri.split("//")[1], "db": "admin"}]}}
            raise AssertionError(name)

    def publish(client, binding, *, custody_path):
        assert not events
        events.append("publish")
        record = {"schema": canonical.SCHEMA, "kind": "deployment", "phase": "active",
                  "binding_sha256": binding.digest,
                  "retirement_evidence": {"replica_set_id": IDENTITY}}
        record["authorization_sha256"] = canonical.migration_record_digest(record)
        stored["migration"] = record
        return record

    def principals(client, binding, *, seed_hosts, private_manifest):
        assert events == ["publish", "attachment-ttl"]
        events.append("principals")
        stored["principals"] = True
        canonical._write_private_new(private_manifest, {"schema": "skeleton.guarded-source-principals.v2",
            "phase": "active", "binding": binding.to_wire(), "credentials": credentials})
        return credentials

    def attachment_ttl(client, binding, *, migration_authorization_sha256):
        assert migration_authorization_sha256 == stored['migration']['authorization_sha256']
        if not stored.get('attachment_ttl'):
            assert events == ['publish']
            events.append('attachment-ttl')
            stored['attachment_ttl'] = True
        return {'automatic_ttl': False}

    monkeypatch.setattr(canonical, "publish_fresh_migration", publish)
    monkeypatch.setattr(canonical, "create_scoped_source_principals", principals)
    monkeypatch.setattr(canonical, "retire_empty_attachment_ttl", attachment_ttl)
    import pymongo
    monkeypatch.setattr(pymongo, "MongoClient", Client)
    secret_dir = tmp_path / "mongo-secret-test"
    secret_dir.mkdir()
    (secret_dir / "username").write_text("operator")
    (secret_dir / "password").write_text("never-print-this-password")
    replica = ReplicaObservation(IDENTITY, MEMBERS[0], (MEMBERS[1], MEMBERS[2]))
    source = build_migration_job(_binding(), replica, install_nonce="c" * 32)
    source = source.replace('Path("/run/operator")', "Path(" + repr(str(tmp_path)) + ")")
    source = source.replace('Path("/run/mongo-secrets")', "Path(" + repr(str(secret_dir)) + ")")
    exec(compile(source, "operator-job", "exec"), {})
    assert events == ["publish", "attachment-ttl", "principals", "ttl:canonical_source_custody_challenges", "ttl:canonical_source_custody_responses"]
    assert (tmp_path / "source-principals.json").stat().st_mode & 0o777 == 0o600
    assert "never-print-this-password" not in capsys.readouterr().out
    events.clear()
    exec(compile(source, "operator-resume-job", "exec"), {})
    assert events == ["ttl:canonical_source_custody_challenges", "ttl:canonical_source_custody_responses"]
    (tmp_path / "source-principals.json").unlink()
    (tmp_path / "source-principals.json.prepared").write_text("uncertain")
    events.clear()
    with pytest.raises(SystemExit) as error:
        exec(compile(source, "operator-uncertain-job", "exec"), {})
    assert error.value.code == 1 and not events
    assert "private custody retained" in capsys.readouterr().err


def test_initial_replica_config_propagation_retries_readonly_under_fixed_identity():
    now, calls = [0.0], []
    def execute(service, source, timeout):
        calls.append((service, source))
        if len(calls) == 3:
            raise RuntimeError("member has not received its config yet")
        return _observation(int(service[-1]), created=len(calls) == 1)
    result = initialize_replica(execute, observe_created=lambda _: None, timeout_seconds=3,
        clock=lambda: now[0], pause=lambda delay: now.__setitem__(0, now[0] + delay))
    assert result.replica_set_id == IDENTITY
    assert now[0] == 1
    assert all('"initialize":false' in source for _, source in calls[1:])
