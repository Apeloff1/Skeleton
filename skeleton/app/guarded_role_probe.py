"""Compare two short-lived, read-only Mongo primary observations.

Each service uses only its own local client. The checksums detect stale or
damaged operator records. They do not authenticate a report, prove privilege
separation or replace signed writer custody. No claim here authorizes startup.
"""
from __future__ import annotations

from hashlib import sha256
import json
import re
import time
from typing import Any

from skeleton.app.compose_guarded_preflight import _authenticated_principals, _trusted_topology
from skeleton.persistence.source_writer_custody import SourceDeploymentBinding


_SCHEMA = "skeleton.guarded-role-primary.v1"
_COMPARISON = "skeleton.guarded-role-comparison.v1"
_MAX_AGE_MS = 300_000
_COMPOSE_HOSTS = frozenset({"mongo-0:27017", "mongo-1:27017", "mongo-2:27017"})
_HEX = re.compile("[0-9a-f]{64}")
_FIELDS = frozenset((
    "schema", "role", "code", "binding_sha256", "primary_sha256", "principal_sha256",
    "observed_at_ms", "observation_sha256", "guarded_local_ai_ready", "writes_performed",
))


def _report(schema: str, code: str) -> dict[str, Any]:
    return dict(schema=schema, code=code, guarded_local_ai_ready=False, writes_performed=False)


def _digest(record: object) -> str:
    raw = json.dumps(record, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(raw.encode("ascii")).hexdigest()


def _command(client: Any, name: str) -> dict:
    from pymongo import ReadPreference

    reply = client.admin.command(name, read_preference=ReadPreference.PRIMARY)
    if (type(reply) is not dict or type(reply.get("ok")) not in (float, int)
            or reply["ok"] != 1):
        raise ValueError("Mongo observation unavailable")
    return reply


def _primary(client: Any, binding: SourceDeploymentBinding) -> tuple:
    """Take an inert snapshot of the primary, including its election and process."""
    from bson.int64 import Int64
    from bson.objectid import ObjectId

    hello = _command(client, "hello")
    version = hello.get("topologyVersion")
    if type(version) is not dict or type(hello.get("electionId")) is not ObjectId:
        raise ValueError("Mongo primary generation unavailable")
    # MongoDB sends the topology counter as a BSON long. Convert only that
    # exact driver type, leaving all other values to the strict validator.
    if type(version.get("counter")) is Int64:
        hello = {**hello, "topologyVersion": {**version, "counter": int(version["counter"])}}
    topology = _trusted_topology(hello)
    if (topology is None or topology[0] != binding.replica_set
            or any(hello.get(name) is None for name in ("me", "primary", "hosts", "setVersion"))):
        raise ValueError("bound primary observation unavailable")
    hosts = hello["hosts"]
    if len(hosts) != 3 or hello.get("passives") or hello.get("arbiters"):
        raise ValueError("three regular replica members required")
    if binding.replica_set == "guarded-local":
        if frozenset(hosts) != _COMPOSE_HOSTS:
            raise ValueError("unexpected guarded replica membership")
    else:
        # The host-local profile uses three distinct loopback ports. Never
        # accept a peer merely because it advertises the right set name.
        ports = set()
        for endpoint in hosts:
            name, _, digits = endpoint.rpartition(":")
            if name not in {"127.0.0.1", "localhost", "[::1]"} or str(int(digits)) != digits:
                raise ValueError("local replica members required")
            ports.add(digits)
        if len(ports) != 3:
            raise ValueError("distinct local replica ports required")
    return topology


def _auth(client: Any) -> tuple:
    """Observe a single authenticated principal and its role set, without publishing them."""
    reply = _command(client, "connectionStatus")
    principals = _authenticated_principals(reply)
    if (principals is None or len(reply["authInfo"]["authenticatedUsers"]) != 1
            or not reply["authInfo"].get("authenticatedUserRoles")):
        raise ValueError("authenticated service identity unavailable")
    return principals


def inspect_role_primary(client: Any, binding: SourceDeploymentBinding, *, role: str) -> dict:
    """Bracket a linearizable epoch read with primary and principal observations."""
    if (type(role) is not str or role not in ("backend", "engine")
            or type(binding) is not SourceDeploymentBinding):
        return _report(_SCHEMA, "role_configuration_required")
    try:
        from pymongo import ReadPreference, timeout
        from pymongo.read_concern import ReadConcern

        if client.options.retry_reads is not False or client.options.retry_writes is not False:
            return _report(_SCHEMA, "nonretrying_client_required")
        with timeout(10):
            first = _primary(client, binding)
            identity = _auth(client)
            collection = client[binding.epoch_database].get_collection(
                "canonical_source_epochs", read_concern=ReadConcern("linearizable"),
                read_preference=ReadPreference.PRIMARY,
            )
            # Canonical epoch keys are SHA-256 strings. This reserved key
            # exercises read permission without retrieving an actor's record.
            row = collection.find_one(
                {"_id": "__skeleton_primary_probe__"}, projection={"_id": 1}, max_time_ms=2000,
            )
            if row is not None:
                return _report(_SCHEMA, "unexpected_probe_record")
            if _primary(client, binding) != first:
                return _report(_SCHEMA, "primary_changed")
            if _auth(client) != identity:
                return _report(_SCHEMA, "principal_changed")
            if _primary(client, binding) != first:
                return _report(_SCHEMA, "primary_changed")
    except Exception:
        # Driver exceptions can contain a URI or the name of an operator.
        return _report(_SCHEMA, "primary_observation_unavailable")

    # Compare users independently of their role grants. A single account
    # cannot count twice merely by changing the declared service label.
    snapshot = [v.hex() if type(v) is bytes else v for v in first]
    report = _report(_SCHEMA, "primary_observed")
    report.update(
        role=role, binding_sha256=binding.digest,
        primary_sha256=_digest([_SCHEMA, "primary", snapshot]),
        principal_sha256=_digest([_SCHEMA, "principal", snapshot, identity[0]]),
        observed_at_ms=time.time_ns() // 1_000_000,
    )
    report["observation_sha256"] = _digest(report)
    return report


def _valid_report(data: object, role: str, now: int) -> bool:
    if (type(data) is not dict or len(data) != len(_FIELDS)
            or any(type(k) is not str or k not in _FIELDS for k in data)):
        return False
    if (data["guarded_local_ai_ready"] is not False or data["writes_performed"] is not False
            or type(data["observed_at_ms"]) is not int
            or not now - _MAX_AGE_MS <= data["observed_at_ms"] <= now):
        return False
    for key, value in (("role", role), ("schema", _SCHEMA), ("code", "primary_observed")):
        if type(data[key]) is not str or data[key] != value:
            return False
    for key in ("primary_sha256", "principal_sha256", "binding_sha256", "observation_sha256"):
        if type(data[key]) is not str or not _HEX.fullmatch(data[key]):
            return False
    return data["observation_sha256"] == _digest({
        k: v for k, v in data.items() if k != "observation_sha256"
    })


def compare_role_primaries(backend: dict, engine: dict) -> dict:
    """Compare only complete observations taken within the past five minutes."""
    now = time.time_ns() // 1_000_000
    if not _valid_report(backend, "backend", now) or not _valid_report(engine, "engine", now):
        code = "fresh_role_observations_required"
    elif backend["binding_sha256"] != engine["binding_sha256"]:
        code = "deployment_mismatch"
    elif backend["primary_sha256"] != engine["primary_sha256"]:
        code = "primary_mismatch"
    elif backend["principal_sha256"] == engine["principal_sha256"]:
        code = "distinct_principals_required"
    else:
        code = "same_primary_observed"
    return _report(_COMPARISON, code)
