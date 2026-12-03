"""Operator-only creation of the canonical guarded Mongo deployment.

The host needs only Python and the native Docker CLI.  JavaScript runs in the
known Mongo container and Python migration code runs in a known operator job;
neither passwords nor Mongo URIs are arguments or public observations.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import re
import textwrap
import time
from typing import Any, Callable, Mapping

REPLICA_SET = "guarded-local"
MEMBERS = ("mongo-0:27017", "mongo-1:27017", "mongo-2:27017")
MONGOSH_COMMAND = ("mongosh", "--quiet", "--nodb", "--file", "/dev/stdin")
_PREFIX = "SKL_GUARDED_MONGO_V2 "
_HEX = re.compile(r"^[0-9a-f]{24}$")
_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_NONCE = re.compile(r"^[0-9a-f]{32}$")
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_DATABASE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,62}$")


class MongoOperatorError(RuntimeError):
    """A physical observation is missing or requires audited recovery."""


@dataclass(frozen=True)
class ReplicaObservation:
    replica_set_id: str
    primary: str
    secondaries: tuple[str, str]

    def __post_init__(self) -> None:
        if (type(self.replica_set_id) is not str or not _HEX.fullmatch(self.replica_set_id)
                or self.primary not in MEMBERS or type(self.secondaries) is not tuple
                or len(self.secondaries) != 2 or len(set(self.secondaries)) != 2
                or set(self.secondaries) != set(MEMBERS) - {self.primary}):
            raise MongoOperatorError("actual PRIMARY and two SECONDARY observations required")

    def to_wire(self) -> dict[str, Any]:
        return {"schema": "skeleton.guarded-mongo-observation.v2",
                "replica_set": REPLICA_SET, "replica_set_id": self.replica_set_id,
                "primary": self.primary, "secondaries": list(self.secondaries),
                "members": list(MEMBERS)}


_AUTH_SOURCE = r'''(function () {
try {
  const fs = require("fs");
  const conn = new Mongo("mongodb://127.0.0.1:27017/?directConnection=true&serverSelectionTimeoutMS=3000");
  const admin = conn.getDB("admin");
  if (!admin.auth(fs.readFileSync("/run/mongo-secrets/username", "utf8").trim(),
                  fs.readFileSync("/run/mongo-secrets/password", "utf8").trim())) throw {code: 18};
  const options = admin.runCommand({getCmdLineOpts: 1});
  const record = value => value !== null && typeof value === "object" && !Array.isArray(value);
  if (options.ok !== 1 || !record(options.parsed) || !record(options.parsed.replication)) throw {code: 74004};
  const replication = options.parsed.replication;
  // Mongo reports --replSet as replSet and configuration-file form as
  // replSetName. Both are admitted only when every supplied name agrees.
  const names = Object.keys(replication);
  if (names.length < 1 || names.length > 2 || names.some(name =>
      !["replSet", "replSetName"].includes(name) ||
      typeof replication[name] !== "string" || replication[name] !== "guarded-local")) throw {code: 74004};
  const security = options.parsed.security;
  if (!record(security) || security.authorization !== "enabled" ||
      security.keyFile !== "/run/mongo-secrets/replica-key") throw {code: 74006};
  const ping = admin.runCommand({ping: 1});
  if (ping.ok !== 1) throw {code: 74005};
  print("SKL_GUARDED_MONGO_AUTH_V2");
} catch (error) { quit(1); }
})();
'''


def wait_authenticated_members(
    execute: Callable[[str, str, float], str], *, timeout_seconds: float = 120,
    clock: Callable[[], float] = time.monotonic, pause: Callable[[float], None] = time.sleep,
) -> None:
    """Wait for actual authenticated final mongod processes, without mutation.

    The image's temporary standalone initialization process is deliberately
    excluded by observing its command-line replication configuration.
    """
    if type(timeout_seconds) not in (int, float) or not 1 <= timeout_seconds <= 300:
        raise MongoOperatorError("bounded Mongo authentication deadline required")
    deadline = clock() + timeout_seconds
    while clock() < deadline:
        ready = True
        for service in ("mongo-0", "mongo-1", "mongo-2"):
            remaining = deadline - clock()
            if remaining <= 0:
                ready = False
                break
            try:
                raw = execute(service, _AUTH_SOURCE, min(5, remaining))
                if (type(raw) is not str or len(raw.encode("utf-8")) > 32768
                        or raw.splitlines().count("SKL_GUARDED_MONGO_AUTH_V2") != 1):
                    ready = False
            except Exception:
                ready = False
        if ready:
            return
        pause(min(1, max(0, deadline - clock())))
    raise MongoOperatorError("authenticated final Mongo members were not observed before deadline")


def _mongo_source(*, initialize: bool, expected_replica_set_id: str | None) -> str:
    if expected_replica_set_id is not None and (type(expected_replica_set_id) is not str
                                                or not _HEX.fullmatch(expected_replica_set_id)):
        raise MongoOperatorError("explicit observed replica-set identity required")
    # No secret values are expanded into this source.  --file /dev/stdin also
    # avoids interactive mongosh echoing the input while authenticating.
    options = json.dumps({"initialize": initialize, "expected": expected_replica_set_id,
                          "members": list(MEMBERS)}, separators=(",", ":"))
    return r'''(function () {
"use strict";
const options = OPTIONS;
const emit = value => print("SKL_GUARDED_MONGO_V2 " + JSON.stringify(value));
try {
  const fs = require("fs");
  const conn = new Mongo("mongodb://127.0.0.1:27017/?directConnection=true&serverSelectionTimeoutMS=4000");
  const admin = conn.getDB("admin");
  if (!admin.auth(fs.readFileSync("/run/mongo-secrets/username", "utf8").trim(),
                  fs.readFileSync("/run/mongo-secrets/password", "utf8").trim())) {
    throw {code: 18};
  }
  let result;
  try {
    result = admin.runCommand({replSetGetConfig: 1});
  } catch (error) {
    // mongosh throws NotYetInitialized instead of returning an ok:0 result.
    // Only this exact initial read and numeric code may enter fresh bootstrap.
    if (error === null || typeof error !== "object" || error.code !== 94) throw error;
    result = {ok: 0, code: 94};
  }
  let created = false;
  if (result.ok !== 1) {
    if (result.code !== 94 || !options.initialize || options.expected !== null) {
      throw {code: result.code || 1};
    }
    const initialized = admin.runCommand({replSetInitiate: {
      _id: "guarded-local", members: options.members.map((host, index) => ({_id: index, host: host}))
    }});
    if (initialized.ok !== 1) throw {code: initialized.code || 1};
    created = true;
    result = admin.runCommand({replSetGetConfig: 1});
  } else if (options.initialize && options.expected === null) {
    // An existing physical set is never adopted from a configuration string.
    throw {code: 74001};
  }
  if (result.ok !== 1) throw {code: result.code || 1};
  const config = result.config;
  const members = config.members.map(item => item.host).sort();
  const identity = String(config.settings.replicaSetId);
  if (config._id !== "guarded-local" || members.length !== 3 ||
      JSON.stringify(members) !== JSON.stringify(options.members.slice().sort()) ||
      (options.expected !== null && identity !== options.expected)) throw {code: 74002};
  const hello = admin.runCommand({hello: 1});
  if (hello.ok !== 1 || hello.setName !== "guarded-local") throw {code: 74003};
  emit({replica_set: config._id, replica_set_id: identity, members: members,
        self: hello.me, primary: hello.primary || null,
        state: hello.isWritablePrimary === true ? "PRIMARY" : hello.secondary === true ? "SECONDARY" : "STARTING",
        created: created});
} catch (error) {
  emit({error_code: Number.isSafeInteger(error.code) ? error.code : 1});
  quit(1);
}
})();
'''.replace("OPTIONS", options)


def _reply(raw: str) -> dict[str, Any]:
    if type(raw) is not str or len(raw.encode("utf-8")) > 32768:
        raise MongoOperatorError("bounded Mongo observation required")
    lines = [line[len(_PREFIX):] for line in raw.splitlines() if line.startswith(_PREFIX)]
    if len(lines) != 1:
        raise MongoOperatorError("Mongo observation envelope missing")
    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate")
            result[key] = value
        return result
    try:
        value = json.loads(lines[0], object_pairs_hook=unique)
    except (ValueError, RecursionError):
        raise MongoOperatorError("Mongo observation envelope invalid") from None
    fields = {"replica_set", "replica_set_id", "members", "self", "primary", "state", "created"}
    if type(value) is not dict or set(value) != fields:
        raise MongoOperatorError("Mongo observation unavailable or refused")
    if (value["replica_set"] != REPLICA_SET
            or type(value["replica_set_id"]) is not str or not _HEX.fullmatch(value["replica_set_id"])
            or value["members"] != sorted(MEMBERS) or value["self"] not in MEMBERS
            or value["primary"] not in (None, *MEMBERS)
            or value["state"] not in {"PRIMARY", "SECONDARY", "STARTING"}
            or type(value["created"]) is not bool):
        raise MongoOperatorError("Mongo physical topology differs from installation")
    return value


def initialize_replica(
    execute: Callable[[str, str, float], str], *,
    expected_replica_set_id: str | None = None, timeout_seconds: float = 120,
    observe_created: Callable[[str], None] | None = None,
    clock: Callable[[], float] = time.monotonic,
    pause: Callable[[float], None] = time.sleep,
) -> ReplicaObservation:
    """Initialize once, then authenticate each actual member under one deadline.

    ``execute(service, source, timeout)`` must run ``MONGOSH_COMMAND`` with
    ``source`` on stdin using the install's full Compose invocation.  Persist
    ``observe_created`` synchronously in private install custody: resuming an
    already initialized set requires that exact observed identity.  Errors
    deliberately omit child output, which might contain unexpected secrets.
    """
    if type(timeout_seconds) not in (int, float) or not 1 <= timeout_seconds <= 300:
        raise MongoOperatorError("bounded replica initialization deadline required")
    if expected_replica_set_id is not None and (type(expected_replica_set_id) is not str
                                                or not _HEX.fullmatch(expected_replica_set_id)):
        raise MongoOperatorError("explicit observed replica-set identity required")
    deadline = clock() + timeout_seconds

    def run(service: str, source: str) -> dict[str, Any]:
        remaining = deadline - clock()
        if remaining <= 0:
            raise MongoOperatorError("Mongo replica initialization deadline exceeded")
        try:
            return _reply(execute(service, source, min(10, remaining)))
        except MongoOperatorError:
            raise
        except Exception:
            raise MongoOperatorError("authenticated Mongo operation failed; inspect private installation custody") from None

    first = run("mongo-0", _mongo_source(initialize=True,
                                        expected_replica_set_id=expected_replica_set_id))
    identity = first["replica_set_id"]
    if observe_created is not None:
        observe_created(identity)
    elif expected_replica_set_id is None:
        raise MongoOperatorError("replica initialized; persist observed identity before resuming")
    source = _mongo_source(initialize=False, expected_replica_set_id=identity)
    while clock() < deadline:
        try:
            observations = [run("mongo-" + str(index), source) for index in range(3)]
        except MongoOperatorError:
            # Initial config propagation/election can temporarily make a member
            # unavailable. The persisted set identity is already fixed; repeat
            # only readonly observations under this one absolute deadline.
            pause(min(1, max(0, deadline - clock())))
            continue
        if any(item["replica_set_id"] != identity or item["self"] != MEMBERS[index]
               for index, item in enumerate(observations)):
            raise MongoOperatorError("replica member physical identity mismatch")
        primaries = [item["self"] for item in observations if item["state"] == "PRIMARY"]
        secondaries = tuple(item["self"] for item in observations if item["state"] == "SECONDARY")
        if (len(primaries) == 1 and len(secondaries) == 2
                and all(item["primary"] == primaries[0] for item in observations)):
            return ReplicaObservation(identity, primaries[0], secondaries)
        pause(min(1, max(0, deadline - clock())))
    raise MongoOperatorError("Mongo PRIMARY and two SECONDARY members were not observed before deadline")


def build_migration_job(binding_wire: Mapping[str, Any], replica: ReplicaObservation,
                        *, install_nonce: str, operator_directory: str = "/run/operator") -> str:
    """Return known operator Python source; execute via stdin in the engine image.

    Mount the installation's operator volume read/write at ``/run/operator``
    and its Mongo secrets volume read-only at ``/run/mongo-secrets``.  Run on
    the exact private guarded network.  The consumer images never receive
    operator custody or Docker access.  The job emits only a redacted receipt;
    private source URIs remain in ``source-principals.json`` in that volume.
    """
    required = {"deployment_id", "generation", "replica_set", "conversation_database", "memory_database",
                "epoch_database", "release_sha256", "protocol_version", "source_schema", "collections"}
    if (type(binding_wire) is not dict or set(binding_wire) != required
            or type(binding_wire.get("deployment_id")) is not str
            or not _NAME.fullmatch(binding_wire["deployment_id"])
            or type(binding_wire.get("generation")) is not int or not 1 <= binding_wire["generation"] < 2 ** 31
            or binding_wire.get("replica_set") != REPLICA_SET
            or type(binding_wire.get("release_sha256")) is not str
            or not _DIGEST.fullmatch(binding_wire["release_sha256"])
            or any(type(binding_wire.get(key)) is not str or not _DATABASE.fullmatch(binding_wire[key]) for key in (
                "conversation_database", "memory_database", "epoch_database"))
            or len({binding_wire[key] for key in ("conversation_database", "memory_database", "epoch_database")}) != 3
            or binding_wire.get("protocol_version") != "source-writer-v2"
            or binding_wire.get("source_schema") != "skeleton.canonical-source-binding.v2"
            or type(install_nonce) is not str or not _NONCE.fullmatch(install_nonce)
            or operator_directory != "/run/operator" or type(replica) is not ReplicaObservation):
        raise MongoOperatorError("closed installation migration binding required")
    data = {"binding": dict(binding_wire), "replica": replica.to_wire(), "install_nonce": install_nonce}
    # The embedded data has no credentials.  Canonical owners validate all
    # source-binding fields again inside the admitted image before mutation.
    source = _MIGRATION_JOB.replace("__OPERATOR_INPUT__", repr(json.dumps(data, sort_keys=True, separators=(",", ":"))))
    # An unexpected driver exception must never publish a URI, password, raw
    # database response or credential-bearing local variable in a traceback.
    return ("import sys\ntry:\n" + textwrap.indent(source, "    ")
            + "\nexcept Exception:\n    print('guarded Mongo operator phase held; private custody retained', file=sys.stderr)\n    sys.exit(1)\n")


_MIGRATION_JOB = r'''
import json, os, stat, sys
from pathlib import Path
from urllib.parse import quote
from pymongo import MongoClient
from pymongo.errors import OperationFailure
from skeleton.app.guarded_migration import (publish_fresh_migration, create_scoped_source_principals,
    migration_record_digest, source_role_specifications, retire_empty_attachment_ttl,
    _read_private_json, _write_private_new)
from skeleton.persistence.source_writer_custody import SourceDeploymentBinding

value = json.loads(__OPERATOR_INPUT__)
binding = SourceDeploymentBinding.from_wire(value["binding"])
root = Path("/run/operator")
if root.is_symlink() or not root.is_dir() or root.stat().st_mode & 0o077 or root.stat().st_uid != os.getuid():
    raise RuntimeError("private operator volume custody required")
secrets = Path("/run/mongo-secrets")
username = (secrets / "username").read_text().strip()
password = (secrets / "password").read_text().strip()
hosts = "mongo-0:27017,mongo-1:27017,mongo-2:27017"
uri = "mongodb://" + quote(username, safe="") + ":" + quote(password, safe="") + "@" + hosts + "/?authSource=admin&replicaSet=guarded-local&retryWrites=false&w=majority&journal=true"
custody_path = root / "mongo-custody.json"
manifest = root / "source-principals.json"
intent_path = root / "migration-intent.json"
receipt_path = root / "migration-receipt.json"
expected_custody = {"schema": "skeleton.guarded-local-mongo-operator.v2", "deployment_id": binding.deployment_id,
    "generation": binding.generation, "replica_set": binding.replica_set,
    "replica_set_id": value["replica"]["replica_set_id"], "conversation_database": binding.conversation_database,
    "memory_database": binding.memory_database, "epoch_database": binding.epoch_database,
    "install_nonce": value["install_nonce"]}
if custody_path.exists():
    if _read_private_json(custody_path) != expected_custody:
        raise RuntimeError("operator replica custody differs; audited recovery required")
else:
    _write_private_new(custody_path, expected_custody)
expected_intent = {"schema": "skeleton.guarded-install-migration-intent.v2", "install_nonce": value["install_nonce"],
    "binding_sha256": binding.digest, "replica_set_id": value["replica"]["replica_set_id"]}
had_intent = intent_path.exists()
if had_intent:
    if _read_private_json(intent_path) != expected_intent:
        raise RuntimeError("migration intent differs; audited recovery required")
else:
    _write_private_new(intent_path, expected_intent)
with MongoClient(uri, serverSelectionTimeoutMS=5000, connectTimeoutMS=5000, socketTimeoutMS=10000,
                 retryReads=False, retryWrites=False) as client:
    configuration = client.admin.command("replSetGetConfig")["config"]
    if (configuration.get("_id") != binding.replica_set
            or str(configuration.get("settings", {}).get("replicaSetId")) != expected_custody["replica_set_id"]
            or sorted(member.get("host") for member in configuration["members"]) != sorted(value["replica"]["members"])):
        raise RuntimeError("physical replica-set custody differs")
    existing = client[binding.epoch_database]["canonical_source_migrations"].find_one({"_id": binding.digest})
    if existing is None:
        # This canonical function refuses any pre-existing source namespace.
        # No source collection, principal, TTL index or application starts first.
        record = publish_fresh_migration(client, binding, custody_path=custody_path)
    else:
        # Resume only this pre-persisted intent under the exact observed set.
        # Uncertain credentials below remain a hold rather than reassignment.
        if (not had_intent or existing.get("schema") != "skeleton.guarded-source-migration.v2"
                or existing.get("kind") != "deployment" or existing.get("phase") != "active"
                or existing.get("binding_sha256") != binding.digest
                or existing.get("authorization_sha256") != migration_record_digest(existing)
                or existing.get("retirement_evidence", {}).get("replica_set_id") != expected_custody["replica_set_id"]):
            raise RuntimeError("migration authority differs; audited recovery required")
        record = existing
    # Only the known operator migration owns automatic index retirement.
    # This precedes all source principals and application writer admission;
    # nonempty unbound namespaces hold rather than becoming fresh installs.
    attachment_ttl = retire_empty_attachment_ttl(client, binding,
        migration_authorization_sha256=record["authorization_sha256"])
    if manifest.exists():
        principals = _read_private_json(manifest)
        if (principals.get("schema") != "skeleton.guarded-source-principals.v2"
                or principals.get("phase") != "active" or principals.get("binding") != binding.to_wire()):
            raise RuntimeError("source principal custody differs; audited recovery required")
        credentials = principals["credentials"]
    else:
        if manifest.with_suffix(manifest.suffix + ".prepared").exists():
            raise RuntimeError("uncertain source principal creation; audited recovery required")
        credentials = create_scoped_source_principals(client, binding, seed_hosts=hosts, private_manifest=manifest)
    specifications = source_role_specifications(binding)
    ordered = lambda values: sorted(json.dumps(item, sort_keys=True, separators=(",", ":")) for item in values)
    for kind in ("backend", "engine"):
        user, role = credentials[kind + "_user"], credentials[kind + "_role"]
        users = client.admin.command("usersInfo", user)["users"]
        roles = client.admin.command("rolesInfo", role, showPrivileges=True)["roles"]
        if (len(users) != 1 or users[0].get("roles") != [{"role": role, "db": "admin"}]
                or len(roles) != 1 or ordered(roles[0].get("privileges", [])) != ordered(specifications[kind]["privileges"])
                or ordered(roles[0].get("roles", [])) != ordered(specifications[kind]["roles"])):
            raise RuntimeError("source principal roles differ from canonical specifications")
        with MongoClient(credentials[kind + "_uri"], serverSelectionTimeoutMS=3000, socketTimeoutMS=5000,
                         retryReads=False, retryWrites=False) as service:
            users = service.admin.command("connectionStatus")["authInfo"]["authenticatedUsers"]
            if users != [{"user": user, "db": "admin"}]:
                raise RuntimeError("source principal authentication unavailable")
            try:
                service[binding.epoch_database]["canonical_source_migrations"].update_one(
                    {"_id": "permission-denial-probe-does-not-exist"}, {"$set": {"forbidden": True}}, upsert=False)
            except OperationFailure as error:
                if error.code != 13:
                    raise RuntimeError("source role fence was not observed") from None
            else:
                raise RuntimeError("source service can modify operator migration authority")
    from pymongo.write_concern import WriteConcern
    for name in ("canonical_source_custody_challenges", "canonical_source_custody_responses"):
        collection = client[binding.epoch_database].get_collection(name,
            write_concern=WriteConcern(w="majority", j=True, wtimeout=5000))
        index = collection.create_index([("purge_at", 1)], name="operator_custody_purge_at_v2", expireAfterSeconds=0)
        indexes = list(collection.list_indexes())
        if not any(item.get("name") == index and list(item.get("key", {}).items()) == [("purge_at", 1)]
                   and item.get("expireAfterSeconds") == 0 for item in indexes):
            raise RuntimeError("custody TTL index was not observed")
    receipt = {"schema": "skeleton.guarded-install-migration-receipt.v2", "install_nonce": value["install_nonce"],
        "binding_sha256": binding.digest, "replica_set_id": expected_custody["replica_set_id"],
        "migration_authorization_sha256": record["authorization_sha256"],
        "scoped_principals_authenticated": True, "custody_purge_at_ttl_observed": True}
    if receipt_path.exists():
        if _read_private_json(receipt_path) != receipt:
            raise RuntimeError("migration receipt differs; audited recovery required")
    else:
        _write_private_new(receipt_path, receipt)
    print(json.dumps(receipt, sort_keys=True, separators=(",", ":")), flush=True)
'''
