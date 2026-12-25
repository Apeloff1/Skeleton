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
    role_observations = []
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

        def command(self, name, target=None, **options):
            if name == "replSetGetConfig":
                return {"config": {"_id": "guarded-local", "settings": {"replicaSetId": IDENTITY},
                                   "members": [{"host": host} for host in MEMBERS]}}
            if name == "usersInfo":
                return {"users": [{"roles": [{"role": target, "db": "admin"}]}]}
            if name == "rolesInfo":
                role_observations.append(options)
                # Actual Mongo rolesInfo omits privileges by default. Merely
                # authenticating root or naming a role does not observe them.
                observed = {"role": target, "db": "admin", "roles": specs[target]["roles"]}
                if options.get("showPrivileges") is True:
                    observed["privileges"] = specs[target]["privileges"]
                return {"roles": [observed]}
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
    assert role_observations == [{"showPrivileges": True}, {"showPrivileges": True}]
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


_AUTH_NODE_HARNESS = r'''
const vm = require('node:vm');
const input = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
const messages = [];
let status = 0;
let optionCalls = 0;
const admin = {
  auth(username, password) { return input.auth !== false; },
  runCommand(command) {
    if (command.getCmdLineOpts === 1) { optionCalls++; return input.options; }
    if (command.ping === 1) return {ok: input.ping_ok === undefined ? 1 : input.ping_ok};
    throw new Error('unknown fake command');
  }
};
function Mongo(uri) {
  if (uri !== 'mongodb://127.0.0.1:27017/?directConnection=true&serverSelectionTimeoutMS=3000') throw new Error('foreign URI');
  this.getDB = name => { if (name !== 'admin') throw new Error('foreign auth DB'); return admin; };
}
const sandbox = {Mongo, print: value => messages.push(value), quit: code => {throw {fixtureQuit: code};},
  require: name => {
    if (name !== 'fs') throw new Error('unknown fake module');
    return {readFileSync: path => {
      if (!['/run/mongo-secrets/username', '/run/mongo-secrets/password'].includes(path)) throw new Error('foreign secret path');
      return 'explicit-fake-credential\n';
    }};
  }};
try { vm.runInNewContext(input.source, sandbox, {timeout: 1000}); }
catch (error) { status = error.fixtureQuit === undefined ? 99 : error.fixtureQuit; }
process.stdout.write(JSON.stringify({status, messages, optionCalls}));
'''


def _execute_exact_auth_js(options, *, auth=True, ping_ok=1):
    """Run the actual mongosh source in Node against explicit fake commands."""
    import shutil
    import subprocess
    from scripts.guarded_operator.mongo import _AUTH_SOURCE
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is required to execute the exact Mongo JavaScript observer fixtures")
    result = subprocess.run([node, "-e", _AUTH_NODE_HARNESS],
        input=json.dumps({"source": _AUTH_SOURCE, "options": options, "auth": auth, "ping_ok": ping_ok}).encode(),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=5, check=True)
    assert len(result.stdout) <= 4096
    return json.loads(result.stdout)


def _actual_cli_options(replication=None, security=None):
    return {"ok": 1, "parsed": {"net": {"bindIp": "*"},
        "replication": {"replSet": "guarded-local"} if replication is None else replication,
        "security": {"authorization": "enabled", "keyFile": "/run/mongo-secrets/replica-key"} if security is None else security,
        "storage": {"wiredTiger": {"engineConfig": {"cacheSizeGB": 0.25}}}}}


@pytest.mark.parametrize("replication", [
    {"replSet": "guarded-local"},
    {"replSetName": "guarded-local"},
    {"replSet": "guarded-local", "replSetName": "guarded-local"},
])
def test_exact_mongo_auth_js_accepts_observed_cli_and_consistent_config_names(replication):
    observation = _execute_exact_auth_js(_actual_cli_options(replication))
    assert observation == {"status": 0, "messages": ["SKL_GUARDED_MONGO_AUTH_V2"], "optionCalls": 1}


@pytest.mark.parametrize("replication", [
    {}, [], "guarded-local", {"replSet": "foreign"}, {"replSetName": "foreign"},
    {"replSet": 1}, {"replSet": True}, {"replSetName": None}, {"replSet": ["guarded-local"]},
    {"replSet": "guarded-local", "replSetName": "foreign"},
    {"replSet": "guarded-local", "replSetName": 1},
    {"replSetName": "guarded-local", "replSet": None},
    {"replicaSet": "guarded-local"}, {"replSet": "guarded-local", "unexpected": "guarded-local"},
])
def test_exact_mongo_auth_js_denies_missing_conflicting_nonstring_or_unknown_names(replication):
    observation = _execute_exact_auth_js(_actual_cli_options(replication))
    assert observation["status"] == 1 and observation["messages"] == []


@pytest.mark.parametrize("security", [
    {}, [], "enabled", {"authorization": "disabled", "keyFile": "/run/mongo-secrets/replica-key"},
    {"authorization": True, "keyFile": "/run/mongo-secrets/replica-key"},
    {"authorization": "enabled"}, {"authorization": "enabled", "keyFile": "/foreign/replica-key"},
    {"authorization": "enabled", "keyFile": None},
])
def test_exact_mongo_auth_js_requires_enabled_auth_and_exact_role_keyfile(security):
    observation = _execute_exact_auth_js(_actual_cli_options(security=security))
    assert observation["status"] == 1 and observation["messages"] == []


@pytest.mark.parametrize("case", ["auth", "options", "missing-replication", "missing-security", "ping"])
def test_exact_mongo_auth_js_never_certifies_unauthenticated_standalone_or_failed_probe(case):
    options = _actual_cli_options()
    auth, ping_ok = True, 1
    if case == "auth":
        auth = False
    elif case == "options":
        options["ok"] = 0
    elif case == "missing-replication":
        del options["parsed"]["replication"]
    elif case == "missing-security":
        del options["parsed"]["security"]
    else:
        ping_ok = 0
    observation = _execute_exact_auth_js(options, auth=auth, ping_ok=ping_ok)
    assert observation["status"] == 1 and observation["messages"] == []


_REPLICA_NODE_HARNESS = r'''
const vm = require('node:vm');
const input = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
const messages = [];
let status = 0, configCalls = 0, initCalls = 0;
const configuration = {_id: 'guarded-local', members: ['mongo-0:27017','mongo-1:27017','mongo-2:27017'].map((host,_id) => ({_id,host})),
  settings: {replicaSetId: input.replicaId}};
const admin = {
  auth() { return true; },
  runCommand(command) {
    if (command.replSetGetConfig === 1) {
      configCalls++;
      if (configCalls === 1 && Object.hasOwn(input, 'initialError')) throw input.initialError;
      if (configCalls > 1 && Object.hasOwn(input, 'afterInitError')) throw input.afterInitError;
      return {ok:1, config:configuration};
    }
    if (command.replSetInitiate) {
      initCalls++;
      if (JSON.stringify(command.replSetInitiate) !== JSON.stringify({_id:configuration._id,members:configuration.members})) throw {code:1};
      if (Object.hasOwn(input, 'initError')) throw input.initError;
      return {ok:1};
    }
    if (command.hello === 1) return {ok:1,setName:'guarded-local',me:'mongo-0:27017',primary:'mongo-0:27017',isWritablePrimary:true};
    throw {code:1};
  }
};
function Mongo(uri) {
  if (uri !== 'mongodb://127.0.0.1:27017/?directConnection=true&serverSelectionTimeoutMS=4000') throw {code:1};
  this.getDB = name => {if(name!=='admin') throw {code:1}; return admin;};
}
const sandbox = {Mongo, print:value=>messages.push(value), quit:code=>{throw {fixtureQuit:code};},
  require:name=>{if(name!=='fs') throw {code:1}; return {readFileSync:path=>{
    if(!['/run/mongo-secrets/username','/run/mongo-secrets/password'].includes(path)) throw {code:1};
    return 'explicit-fake-credential\n';
  }};}};
try {vm.runInNewContext(input.source,sandbox,{timeout:1000});}
catch(error) {status=error && error.fixtureQuit !== undefined ? error.fixtureQuit : 99;}
process.stdout.write(JSON.stringify({status,messages,configCalls,initCalls}));
'''


def _execute_exact_replica_js(*, initialize=True, expected=None, **scenario):
    import shutil
    import subprocess
    from scripts.guarded_operator.mongo import _mongo_source
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is required to execute exact replica JavaScript observer fixtures")
    value = {"source": _mongo_source(initialize=initialize, expected_replica_set_id=expected), "replicaId": IDENTITY, **scenario}
    result = subprocess.run([node, "-e", _REPLICA_NODE_HARNESS], input=json.dumps(value).encode(),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=5, check=True)
    assert len(result.stdout) <= 4096
    return json.loads(result.stdout)


def test_exact_replica_js_translates_initial_mongosh_94_into_one_fresh_init_and_observed_identity():
    from scripts.guarded_operator.mongo import _reply
    observation = _execute_exact_replica_js(initialError={"code": 94})
    assert observation["status"] == 0
    assert observation["initCalls"] == 1 and observation["configCalls"] == 2
    physical = _reply(observation["messages"][0])
    assert physical["created"] is True and physical["replica_set_id"] == IDENTITY
    assert physical["members"] == sorted(MEMBERS)
    assert physical["state"] == "PRIMARY"


@pytest.mark.parametrize("error", [{"code": 13}, {"code": 50}, {"code": "94"}, {"code": None}, {"code": True}, {"code": 94.5}, {}])
def test_exact_replica_js_denies_other_initial_errors_without_any_init(error):
    observation = _execute_exact_replica_js(initialError=error)
    assert observation["status"] == 1
    assert observation["initCalls"] == 0 and observation["configCalls"] == 1
    assert len(observation["messages"]) == 1


@pytest.mark.parametrize("initialize,expected", [(False, None), (False, IDENTITY), (True, IDENTITY)])
def test_exact_replica_js_never_initializes_readonly_or_previously_bound_missing_set(initialize, expected):
    observation = _execute_exact_replica_js(initialize=initialize, expected=expected, initialError={"code": 94})
    assert observation["status"] == 1 and observation["initCalls"] == 0


def test_exact_replica_js_does_not_adopt_already_initialized_unknown_set():
    observation = _execute_exact_replica_js()
    assert observation["status"] == 1 and observation["initCalls"] == 0
    assert json.loads(observation["messages"][0].split(" ", 1)[1])["error_code"] == 74001


@pytest.mark.parametrize("scenario", [{"initError": {"code": 94}}, {"afterInitError": {"code": 94}}, {"afterInitError": {"code": 13}}])
def test_exact_replica_js_does_not_retry_uncertain_init_or_post_init_error(scenario):
    observation = _execute_exact_replica_js(initialError={"code": 94}, **scenario)
    assert observation["status"] == 1 and observation["initCalls"] == 1
    assert observation["configCalls"] == (1 if "initError" in scenario else 2)
