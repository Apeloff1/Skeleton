"""Audited operator controls for the existing guarded Mongo deployment.

Runtime source principals can read migration authority, never write it. A
trusted operator establishes authority after inspecting real namespaces and
retiring old credentials/sessions/processes. Request booleans are not evidence.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import secrets
import selectors
import signal
import stat
import subprocess
import sys
import time
from typing import Any
from urllib.parse import quote

from skeleton.persistence.mongo_source_epoch import MongoCanonicalSourceEpoch
from skeleton.persistence.source_writer_custody import COLLECTIONS, SourceDeploymentBinding

SCHEMA = "skeleton.guarded-source-migration.v2"
_HEX = re.compile(r"^[0-9a-f]{64}$")
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_MAX_RECORD_BYTES = 128 * 1024


class GuardedMigrationError(RuntimeError):
    """A required deployment/migration observation was absent or unsafe."""


def _canonical(value: Any) -> bytes:
    try:
        encoded = json.dumps(value, sort_keys=True, ensure_ascii=True,
                             separators=(",", ":"), allow_nan=False).encode("ascii")
    except (TypeError, ValueError, RecursionError):
        raise GuardedMigrationError("migration record is not canonical") from None
    if len(encoded) > _MAX_RECORD_BYTES:
        raise GuardedMigrationError("migration record exceeds bound")
    return encoded


def migration_record_digest(record: dict[str, Any]) -> str:
    return sha256(_canonical({key: value for key, value in record.items()
                              if key != "authorization_sha256"})).hexdigest()


def scope_record_id(binding: SourceDeploymentBinding, tenant_id: str, actor_id: str) -> str:
    MongoCanonicalSourceEpoch._key(tenant_id, actor_id)
    return sha256((binding.digest + "\0" + tenant_id + "\0" + actor_id).encode()).hexdigest()


def _read_private_json(path: Path) -> dict[str, Any]:
    requested = Path(path).expanduser().absolute()
    if any(part.is_symlink() for part in (requested, *requested.parents)):
        raise GuardedMigrationError("linked operator custody is forbidden")
    descriptor = os.open(requested, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                         | getattr(os, "O_NONBLOCK", 0))
    try:
        before = os.fstat(descriptor)
        if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
                or before.st_mode & 0o077 or before.st_size > 65536
                or hasattr(os, "getuid") and before.st_uid != os.getuid()):
            raise GuardedMigrationError("private operator custody required")
        raw = os.read(descriptor, 65537)
        after = os.fstat(descriptor)
        current = requested.lstat()
        if (len(raw) > 65536 or (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
                != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
                or (current.st_dev, current.st_ino) != (before.st_dev, before.st_ino)):
            raise GuardedMigrationError("operator custody changed during inspection")
    finally:
        os.close(descriptor)
    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result = {}
        for key, value in pairs:
            if key in result:
                raise GuardedMigrationError("duplicate operator custody field")
            result[key] = value
        return result
    try:
        result = json.loads(raw, object_pairs_hook=unique)
    except (UnicodeError, ValueError):
        raise GuardedMigrationError("operator custody is invalid") from None
    if type(result) is not dict:
        raise GuardedMigrationError("operator custody object required")
    return result


def _write_private_new(path: Path, value: dict[str, Any]) -> None:
    requested = Path(path).expanduser().absolute()
    parent = requested.parent
    if (parent.resolve() != parent or parent.is_symlink() or not parent.is_dir()
            or parent.stat().st_mode & 0o077):
        raise GuardedMigrationError("existing private operator directory required")
    descriptor = os.open(requested, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                         | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        raw = _canonical(value) + b"\n"
        while raw:
            written = os.write(descriptor, raw)
            if written <= 0:
                raise GuardedMigrationError("private operator publication failed")
            raw = raw[written:]
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _collection(database: Any, name: str) -> Any:
    from pymongo.read_concern import ReadConcern
    from pymongo.read_preferences import ReadPreference
    from pymongo.write_concern import WriteConcern
    return database.get_collection(name, read_concern=ReadConcern("majority"),
                                   read_preference=ReadPreference.PRIMARY,
                                   write_concern=WriteConcern(w="majority", j=True, wtimeout=5000))


def _matches_binding(record: Any, binding: SourceDeploymentBinding) -> bool:
    return (type(record) is dict and record.get("schema") == SCHEMA
            and record.get("binding_sha256") == binding.digest
            and record.get("deployment_id") == binding.deployment_id
            and type(record.get("generation")) is int and record["generation"] == binding.generation
            and record.get("release_sha256") == binding.release_sha256
            and record.get("protocol_version") == binding.protocol_version
            and type(record.get("authorization_sha256")) is str
            and _HEX.fullmatch(record["authorization_sha256"]) is not None
            and migration_record_digest(record) == record["authorization_sha256"])


class GuardedMigrationAuthority:
    """Read operator-protected migration authority and actual account/source state."""

    def __init__(self, epoch_database: Any, binding: SourceDeploymentBinding) -> None:
        if type(binding) is not SourceDeploymentBinding or epoch_database.name != binding.epoch_database:
            raise GuardedMigrationError("explicit migration deployment binding required")
        self.database, self.binding = epoch_database, binding
        self.migrations = _collection(epoch_database, "canonical_source_migrations")

    async def __call__(self, *, tenant_id: str, actor_id: str,
                       database_name: str, purpose: str) -> bool:
        try:
            MongoCanonicalSourceEpoch._key(tenant_id, actor_id)
            if database_name != self.binding.epoch_database:
                return False
            async with asyncio.timeout(5):
                migration = await self.migrations.find_one({"_id": self.binding.digest})
                if (not _matches_binding(migration, self.binding)
                        or migration.get("kind") != "deployment"
                        or migration.get("phase") != "active"
                        or not _HEX.fullmatch(str(migration.get("source_scope_inventory_sha256", "")))):
                    return False
                if purpose == "quiescent-initial-epoch-v2":
                    scope = await self.migrations.find_one({
                        "_id": scope_record_id(self.binding, tenant_id, actor_id),
                    })
                    return (type(scope) is dict and scope.get("schema") == SCHEMA
                            and scope.get("kind") == "actor-scope" and scope.get("phase") == "admitted"
                            and scope.get("binding_sha256") == self.binding.digest
                            and scope.get("tenant_id") == tenant_id and scope.get("actor_id") == actor_id
                            and scope.get("migration_authorization_sha256") == migration["authorization_sha256"]
                            and type(scope.get("source_inventory_sha256")) is str
                            and _HEX.fullmatch(scope["source_inventory_sha256"]) is not None
                            and all(type(scope.get(key)) is int and scope[key] >= 0
                                    for key in ("conversation_source_count", "memory_source_count")))
                if purpose != "authenticated-new-actor-v2":
                    return False
                return await self._new_actor_is_empty(tenant_id, actor_id)
        except (Exception, asyncio.TimeoutError):
            return False

    async def _new_actor_is_empty(self, tenant_id: str, actor_id: str) -> bool:
        client = self.database.client
        application = client[self.binding.conversation_database]
        memory = client[self.binding.memory_database]
        account = await _collection(application, "gameforge_users").find_one(
            {"email": actor_id, "tenant_id": tenant_id, "disabled": False},
            {"email": 1, "tenant_id": 1, "disabled": 1, "created_at": 1, "role": 1},
        )
        if (type(account) is not dict or account.get("email") != actor_id
                or account.get("tenant_id") != tenant_id or account.get("disabled") is not False
                or type(account.get("created_at")) is not datetime
                or account.get("role") not in {"viewer", "editor", "admin"}):
            return False
        for name in COLLECTIONS["conversation"]:
            if await _collection(application, name).find_one(
                    {"tenant_id": tenant_id, "owner_id": actor_id}, {"_id": 1}):
                return False
        owner = {"tenant_id": tenant_id, "$or": [
            {"subject_id": actor_id}, {"record.subject_id": actor_id}, {"result.subject_id": actor_id},
        ]}
        for name in COLLECTIONS["memory"]:
            if await _collection(memory, name).find_one(owner, {"_id": 1}):
                return False
        # Pending reservations do not yet carry a provable actor. Their
        # absence cannot be inferred from a subject_id-only query.
        if await _collection(memory, "canonical_memory_idempotency").find_one({
            "tenant_id": tenant_id, "status": "pending", "subject_id": {"$exists": False},
            "record.subject_id": {"$exists": False}, "result.subject_id": {"$exists": False},
        }, {"_id": 1}):
            return False
        if await _collection(self.database, "canonical_source_epochs").find_one({
                "_id": MongoCanonicalSourceEpoch._key(tenant_id, actor_id)}, {"_id": 1}):
            return False
        return True


def source_role_specifications(binding: SourceDeploymentBinding) -> dict[str, dict[str, Any]]:
    """Backend owns source mutations; engine consumes signed/read-only source."""
    if type(binding) is not SourceDeploymentBinding:
        raise GuardedMigrationError("explicit source deployment required")
    if binding.epoch_database in {binding.conversation_database, binding.memory_database}:
        raise GuardedMigrationError("operator-only migration authority requires a separate epoch database")
    privileges: dict[str, list[dict[str, Any]]] = {"backend": [], "engine": []}
    actions = {
        "backend": {
            "canonical_source_epochs": ["find", "insert", "update"],
            "canonical_source_writer_sessions": ["find", "insert", "update"],
            "canonical_source_custody_challenges": ["find", "update"],
            "canonical_source_custody_responses": ["insert"],
            "canonical_source_migrations": ["find"],
        },
        "engine": {
            "canonical_source_epochs": ["find"],
            "canonical_source_writer_sessions": ["find"],
            "canonical_source_custody_challenges": ["find", "insert", "update"],
            "canonical_source_custody_responses": ["find"],
            "canonical_source_migrations": ["find"],
        },
    }
    for kind, collections in actions.items():
        for name, permitted in collections.items():
            privileges[kind].append({"resource": {"db": binding.epoch_database, "collection": name},
                                     "actions": permitted})
    for name in COLLECTIONS["conversation"]:
        privileges["engine"].append({"resource": {"db": binding.conversation_database, "collection": name},
                                     "actions": ["find"]})
    for name in COLLECTIONS["memory"]:
        privileges["engine"].append({"resource": {"db": binding.memory_database, "collection": name},
                                     "actions": ["find"]})
    inherited = {
        "backend": [{"role": "readWrite", "db": binding.conversation_database},
                    {"role": "readWrite", "db": binding.memory_database}],
        "engine": [],
    }
    return {kind: {"privileges": privileges[kind], "roles": inherited[kind]}
            for kind in ("backend", "engine")}


def create_scoped_source_principals(operator_client: Any, binding: SourceDeploymentBinding,
                                    *, seed_hosts: str, private_manifest: Path) -> dict[str, str]:
    """Create generation-specific service users; never grant migration writes."""
    if not seed_hosts or any(
            ch not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.:,-" for ch in seed_hosts):
        raise GuardedMigrationError("explicit local replica-set seeds required")
    specifications = source_role_specifications(binding)
    suffix = secrets.token_hex(8)
    role_names = {kind: "guarded_" + kind + "_" + suffix for kind in ("backend", "engine")}
    result: dict[str, str] = {}
    passwords: dict[str, str] = {}
    for kind in ("backend", "engine"):
        role = role_names[kind]
        user, password = role, secrets.token_urlsafe(48)
        passwords[kind] = password
        result[kind + "_uri"] = (
            "mongodb://" + quote(user, safe="") + ":" + quote(password, safe="") + "@" + seed_hosts
            + "/?authSource=admin&replicaSet=" + binding.replica_set
            + "&retryWrites=false&w=majority&journal=true"
        )
        result[kind + "_user"] = user
        result[kind + "_role"] = role
    # Persist candidates BEFORE any uncertain server mutation. A timeout
    # leaves private reconciliation material, never lost live credentials.
    prepared = {"schema": "skeleton.guarded-source-principals.v2", "phase": "prepared",
                "binding": binding.to_wire(), "credentials": result}
    _write_private_new(private_manifest.with_suffix(private_manifest.suffix + ".prepared"), prepared)
    from pymongo import MongoClient
    from pymongo.errors import OperationFailure
    for kind in ("backend", "engine"):
        role = role_names[kind]
        operator_client.admin.command("createRole", role, **specifications[kind],
                                      writeConcern={"w": "majority", "j": True, "wtimeout": 5000})
        operator_client.admin.command("createUser", result[kind + "_user"], pwd=passwords[kind],
                                      roles=[{"role": role, "db": "admin"}],
                                      writeConcern={"w": "majority", "j": True, "wtimeout": 5000})
        with MongoClient(result[kind + "_uri"], serverSelectionTimeoutMS=2000, socketTimeoutMS=3000) as service:
            if not service.admin.command("connectionStatus")["authInfo"]["authenticatedUsers"]:
                raise GuardedMigrationError("source service principal did not authenticate")
            try:
                _collection(service[binding.epoch_database], "canonical_source_migrations").update_one(
                    {"_id": "permission-denial-probe-does-not-exist"}, {"$set": {"forbidden": True}}, upsert=False)
            except OperationFailure as error:
                if error.code != 13:
                    raise GuardedMigrationError("source role fence was not observed") from None
            else:
                raise GuardedMigrationError("source service can modify operator migration authority")
    _write_private_new(private_manifest, dict(prepared, phase="active"))
    return result


def inspect_source_namespaces(operator_client: Any, binding: SourceDeploymentBinding) -> dict[str, Any]:
    """Read complete bounded source collection inventories, not a caller flag."""
    from bson.json_util import CANONICAL_JSON_OPTIONS, dumps
    result: dict[str, Any] = {}
    total = 0
    for group, database_name in (("conversation", binding.conversation_database),
                                 ("memory", binding.memory_database)):
        for name in COLLECTIONS[group]:
            digest, count = sha256(), 0
            for document in _collection(operator_client[database_name], name).find({}).sort("_id", 1):
                raw = dumps(document, json_options=CANONICAL_JSON_OPTIONS, sort_keys=True).encode()
                total += len(raw)
                if total > 256 * 1024 * 1024 or count >= 100000:
                    raise GuardedMigrationError("source migration inventory exceeds bound")
                digest.update(len(raw).to_bytes(8, "big")); digest.update(raw); count += 1
            result[database_name + "." + name] = {"count": count, "sha256": digest.hexdigest()}
    return {"collections": result, "sha256": sha256(_canonical(result)).hexdigest()}


def publish_fresh_migration(operator_client: Any, binding: SourceDeploymentBinding,
                            *, custody_path: Path) -> dict[str, Any]:
    """Admit only real empty source namespaces on a verified new local set."""
    # Use the existing private configuration custody reader; never accept a
    # symlink, broad permissions or an HTTP-supplied fresh/quiescent flag.
    custody = _read_private_json(custody_path)
    if (custody.get("schema") != "skeleton.guarded-local-mongo-operator.v2"
            or custody.get("deployment_id") != binding.deployment_id
            or custody.get("generation") != binding.generation
            or custody.get("replica_set") != binding.replica_set
            or any(custody.get(key) != getattr(binding, key) for key in (
                "conversation_database", "memory_database", "epoch_database"))):
        raise GuardedMigrationError("bootstrap custody binding mismatch")
    configuration = operator_client.admin.command("replSetGetConfig")["config"]
    if (str(configuration.get("settings", {}).get("replicaSetId")) != custody.get("replica_set_id")
            or configuration.get("_id") != binding.replica_set or len(configuration.get("members", [])) != 3):
        raise GuardedMigrationError("bootstrap physical replica-set identity mismatch")
    existing = set(operator_client.list_database_names())
    if any(name in existing for name in (binding.conversation_database, binding.memory_database, binding.epoch_database)):
        raise GuardedMigrationError("fresh source namespaces already exist; require audited upgrade")
    inventory = inspect_source_namespaces(operator_client, binding)
    if any(value["count"] for value in inventory["collections"].values()):
        raise GuardedMigrationError("fresh source namespace is not empty")
    record = {
        "_id": binding.digest, "schema": SCHEMA, "kind": "deployment", "phase": "active",
        "binding_sha256": binding.digest, "deployment_id": binding.deployment_id,
        "generation": binding.generation, "release_sha256": binding.release_sha256,
        "protocol_version": binding.protocol_version,
        "qualification_scope": "source-protocol-only",
        "source_scope_inventory_sha256": inventory["sha256"],
        "retirement_evidence": {"mode": "new-isolated-local-replica-set", "replica_set_id": custody["replica_set_id"],
                                "prior_source_databases_present": False},
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    record["authorization_sha256"] = migration_record_digest(record)
    _collection(operator_client[binding.epoch_database], "canonical_source_migrations").insert_one(record)
    return record


def retire_empty_attachment_ttl(operator_client: Any, binding: SourceDeploymentBinding,
                                 *, migration_authorization_sha256: str) -> dict[str, Any]:
    """Explicit operator repair for an empty, already audited fresh namespace.

    Nonempty upgrades require their own backup and retired-writer evidence;
    this narrow operation never fabricates that authority or rewrites data.
    Runtime installation only denies TTL and never calls this mutator.
    """
    if (type(binding) is not SourceDeploymentBinding
            or type(migration_authorization_sha256) is not str
            or not _HEX.fullmatch(migration_authorization_sha256)):
        raise GuardedMigrationError("explicit attachment migration authority required")
    record = _collection(operator_client[binding.epoch_database], "canonical_source_migrations").find_one(
        {"_id": binding.digest})
    if (not _matches_binding(record, binding) or record.get("kind") != "deployment"
            or record.get("phase") != "active" or record.get("authorization_sha256") != migration_authorization_sha256
            or record.get("retirement_evidence", {}).get("mode") != "new-isolated-local-replica-set"
            or record["retirement_evidence"].get("prior_source_databases_present") is not False):
        raise GuardedMigrationError("audited fresh attachment migration required")
    collection = _collection(operator_client[binding.conversation_database], "chat_attachments")
    migrations = _collection(operator_client[binding.epoch_database], "canonical_source_migrations")
    receipt_id = sha256((binding.digest + "\0chat_attachments\0ttl-retirement").encode()).hexdigest()
    prior = migrations.find_one({"_id": receipt_id})
    from pymongo.errors import OperationFailure
    try:
        before = list(collection.list_indexes())
    except OperationFailure as exc:
        if exc.code != 26:
            raise GuardedMigrationError("attachment index inventory unavailable") from None
        before = []
    if len(before) > 64:
        raise GuardedMigrationError("attachment index inventory exceeds bounds")
    if prior is not None:
        receipt = {key: value for key, value in prior.items() if key != "_id"}
        material = {key: value for key, value in receipt.items() if key != "retirement_sha256"}
        if (set(receipt) != {"schema", "binding_sha256", "migration_authorization_sha256", "collection",
                "source_count", "retired_indexes", "automatic_ttl", "retirement_sha256"}
                or receipt["schema"] != "skeleton.guarded-attachment-ttl-retirement.v1"
                or receipt["binding_sha256"] != binding.digest
                or receipt["migration_authorization_sha256"] != migration_authorization_sha256
                or receipt["collection"] != "chat_attachments" or receipt["source_count"] != 0
                or receipt["automatic_ttl"] is not False or type(receipt["retired_indexes"]) is not list
                or receipt["retirement_sha256"] != sha256(_canonical(material)).hexdigest()
                or any("expireAfterSeconds" in index for index in before)):
            raise GuardedMigrationError("original attachment TTL retirement differs")
        # Exact original migration replay may observe subsequently admitted
        # data. It grants no new binding or index mutation authority.
        return receipt
    if collection.find_one({}, {"_id": 1}) is not None:
        raise GuardedMigrationError("nonempty attachment source requires audited upgrade preservation")
    retired = []
    for index in before:
        if "expireAfterSeconds" not in index:
            continue
        if list(index.get("key", {}).items()) != [("expires_at", 1)]:
            raise GuardedMigrationError("unknown attachment TTL requires audited upgrade")
        collection.drop_index(index["name"])
        retired.append(index["name"])
    try:
        after = list(collection.list_indexes())
    except OperationFailure as exc:
        if exc.code != 26:
            raise GuardedMigrationError("attachment TTL retirement observation unavailable") from None
        after = []
    if any("expireAfterSeconds" in index for index in after) or collection.find_one({}, {"_id": 1}) is not None:
        raise GuardedMigrationError("attachment storage changed during TTL retirement")
    receipt = {"schema": "skeleton.guarded-attachment-ttl-retirement.v1", "binding_sha256": binding.digest,
        "migration_authorization_sha256": migration_authorization_sha256,
        "collection": "chat_attachments", "source_count": 0, "retired_indexes": retired,
        "automatic_ttl": False}
    receipt["retirement_sha256"] = sha256(_canonical(receipt)).hexdigest()
    migrations.insert_one({"_id": receipt_id, **receipt})
    return receipt


def local_process_identity(pid: int) -> dict[str, Any]:
    """Capture a known deployment process before its owning supervisor drains it."""
    if type(pid) is not int or pid <= 1:
        raise GuardedMigrationError("explicit deployment process identity required")
    proc = Path("/proc") / str(pid)
    try:
        status = (proc / "stat").read_text().split(") ", 1)[1].split()
        executable = (proc / "exe").resolve(strict=True)
        with executable.open("rb") as source:
            digest = sha256()
            for block in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(block)
        return {"pid": pid, "start_ticks": int(status[19]),
                "executable_sha256": digest.hexdigest(), "uid": proc.stat().st_uid}
    except (OSError, ValueError, IndexError):
        raise GuardedMigrationError("deployment process custody unavailable") from None


def require_local_process_retired(identity: dict[str, Any]) -> dict[str, Any]:
    if (type(identity) is not dict or set(identity) != {"pid", "start_ticks", "executable_sha256", "uid"}
            or type(identity["pid"]) is not int or identity["pid"] <= 1
            or type(identity["start_ticks"]) is not int or identity["start_ticks"] < 1
            or not _HEX.fullmatch(str(identity["executable_sha256"]))):
        raise GuardedMigrationError("prior process custody is invalid")
    proc = Path("/proc") / str(identity["pid"])
    try:
        status = (proc / "stat").read_text().split(") ", 1)[1].split()
        if int(status[19]) == identity["start_ticks"] and status[0] not in {"Z", "X"}:
            raise GuardedMigrationError("prior source process is still live")
    except FileNotFoundError:
        pass
    except (PermissionError, ValueError, IndexError):
        raise GuardedMigrationError("prior process retirement unavailable") from None
    return {"identity_sha256": sha256(_canonical(identity)).hexdigest(), "observed_retired": True}


_RETIREMENT_PROBE = r'''
import hashlib,json,sys
from pymongo import MongoClient
value=json.loads(sys.stdin.readline(16385))
client=MongoClient(value['uri'],retryReads=False,retryWrites=False,serverSelectionTimeoutMS=2000,socketTimeoutMS=3000)
try:
 with client.start_session() as session:
  client[value['database']][value['collection']].find_one({},session=session,max_time_ms=1500)
  auth=client.admin.command('connectionStatus')['authInfo']['authenticatedUsers']
  topology=client.admin.command('hello')
  print(json.dumps({'stage':'authenticated-existing-session','users':auth,'replica_set':topology.get('setName'),'session_sha256':hashlib.sha256(str(session.session_id).encode()).hexdigest()}),flush=True)
  if sys.stdin.readline(64).strip()!='probe-retirement':raise RuntimeError('probe command invalid')
  try:
   client[value['database']][value['collection']].find_one({},session=session,max_time_ms=1500)
  except Exception as error:
   print(json.dumps({'stage':'retirement-result','code':getattr(error,'code',None),'error_type':type(error).__name__}),flush=True)
  else:print(json.dumps({'stage':'retirement-result','still_authorized':True}),flush=True)
finally:client.close()
'''


def _probe_reply(process: subprocess.Popen[str]) -> dict[str, Any]:
    with selectors.DefaultSelector() as selector:
        selector.register(process.stdout, selectors.EVENT_READ)
        if not selector.select(8):
            raise GuardedMigrationError("independent session probe deadline exceeded")
        line = process.stdout.readline(16385)
    if not line or len(line) > 16384:
        raise GuardedMigrationError("independent session probe unavailable")
    try:
        response = json.loads(line)
    except ValueError:
        raise GuardedMigrationError("independent session observation invalid") from None
    if type(response) is not dict:
        raise GuardedMigrationError("independent session observation invalid")
    return response


def retire_source_principal(operator_client: Any, binding: SourceDeploymentBinding,
                            *, username: str, authentication_database: str, old_uri: str,
                            source_database: str, source_collection: str,
                            prior_processes: tuple[dict[str, Any], ...] = ()) -> dict[str, Any]:
    """Retire a real credential and observe a pre-existing OS-client session.

    The operator separately drains actual prior deployment processes using
    their owning supervisor. A network failure or a claimed quiescent flag is
    never substituted for explicit authentication/authorization denial.
    """
    from pymongo import MongoClient
    from pymongo.errors import OperationFailure
    from pymongo.uri_parser import parse_uri
    if (any(type(value) is not str or not _NAME.fullmatch(value)
            for value in (username, authentication_database, source_database, source_collection))
            or source_database not in {binding.conversation_database, binding.memory_database, binding.epoch_database}
            or type(old_uri) is not str or not 1 <= len(old_uri) <= 8192):
        raise GuardedMigrationError("explicit prior source principal required")
    try:
        if not old_uri.startswith("mongodb://"):
            raise ValueError("explicit local replica-set seeds required")
        nodes = parse_uri(old_uri)["nodelist"]
        configured = operator_client.admin.command("replSetGetConfig")["config"]
        def endpoint(host: str, port: int) -> tuple[str, int]:
            return ("127.0.0.1" if host.lower() == "localhost" else host.lower(), port)
        allowed = set()
        for member in configured["members"]:
            host, port = member["host"].rsplit(":", 1)
            allowed.add(endpoint(host.strip("[]"), int(port)))
        if configured["_id"] != binding.replica_set or not nodes or any(endpoint(*node) not in allowed for node in nodes):
            raise ValueError("prior principal targets a different deployment")
    except Exception:
        raise GuardedMigrationError("prior credential deployment does not match") from None
    current = operator_client.admin.command("connectionStatus")["authInfo"]["authenticatedUsers"]
    if any(item.get("user") == username and item.get("db") == authentication_database for item in current):
        raise GuardedMigrationError("cannot retire the active migration operator")
    process = subprocess.Popen([sys.executable, "-u", "-c", _RETIREMENT_PROBE], stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    identity = local_process_identity(process.pid)
    try:
        process.stdin.write(json.dumps({"uri": old_uri, "database": source_database,
                                       "collection": source_collection}) + "\n")
        process.stdin.flush()
        before = _probe_reply(process)
        if (before.get("stage") != "authenticated-existing-session"
                or before.get("replica_set") != binding.replica_set
                or before.get("users") != [{"user": username, "db": authentication_database}]):
            raise GuardedMigrationError("prior live authenticated session was not observed")
        # Kill sessions while the principal still resolves, then revoke its
        # credential and invalidate cached authorization. Do not clear epochs.
        operator_client.admin.command("killAllSessions", [{"user": username, "db": authentication_database}])
        operator_client[authentication_database].command(
            "dropUser", username, writeConcern={"w": "majority", "j": True, "wtimeout": 5000})
        operator_client.admin.command("invalidateUserCache")
        process.stdin.write("probe-retirement\n"); process.stdin.flush()
        after = _probe_reply(process)
        if after.get("stage") != "retirement-result" or after.get("code") not in {13, 18}:
            raise GuardedMigrationError("prior established session remains usable or unverified")
        try:
            with MongoClient(old_uri, retryReads=False, retryWrites=False,
                             serverSelectionTimeoutMS=2000, socketTimeoutMS=3000) as fresh:
                fresh.admin.command("ping")
        except OperationFailure as error:
            if error.code != 18:
                raise GuardedMigrationError("prior credential retirement was not observed") from None
        else:
            raise GuardedMigrationError("prior credential still authenticates")
        if operator_client.admin.command("ping").get("ok") != 1:
            raise GuardedMigrationError("current deployment availability is unverified")
        process.wait(timeout=5)
        if process.returncode != 0:
            raise GuardedMigrationError("session probe did not drain cleanly")
        process_evidence = [require_local_process_retired(item) for item in prior_processes]
        process_evidence.append(require_local_process_retired(identity))
        return {"schema": "skeleton.source-principal-retirement.v2",
                "principal_sha256": sha256((authentication_database + "\0" + username).encode()).hexdigest(),
                "session_sha256": before["session_sha256"], "sessions_kill_acknowledged": True,
                "prior_live_session_denial_code": after["code"], "fresh_authentication_denial_code": 18,
                "retired_processes": process_evidence, "current_operator_still_authenticated": True}
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill(); process.wait(timeout=3)
