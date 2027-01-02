#!/usr/bin/env python3
"""Inspect, diagnose, start or stop a guarded local installation.

This deployment tool never creates an installation, changes its trust generation,
renews account tokens, or recovers an uncertain source writer.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import provision_guarded_local as installer
from scripts.guarded_operator import OperatorError, installation_lock, private_path, read_bounded
from scripts.guarded_operator import compose, health, mongo

SCHEMA = "skeleton.guarded-local-lifecycle.v1"
SUPERVISED = {"skeleton", "backend", "local-reviewer"}
# Match docker-compose.guarded.yml even for retained containers created with
# a shorter daemon default. Leave room for the CLI to report the real exit.
SUPERVISED_STOP_SECONDS = 300
SUPPORT_STOP_SECONDS = 120


def _phase_observation(operator, phase):
    try:
        value = installer._read_owned(operator.root / f"phase-{phase}-complete.json")
    except FileNotFoundError:
        raise OperatorError("completed installation phase required; use the installation operator for held phases") from None
    if (type(value) is not dict or set(value) != {"nonce", "phase", "observation"}
            or value["nonce"] != operator.nonce or value["phase"] != phase
            or type(value["observation"]) is not dict):
        raise OperatorError("completed installation phase custody differs")
    return value["observation"]


def _retained_roles(operator):
    roles = _phase_observation(operator, "roles")
    if (roles.get("schema") != "skeleton.guarded-operator-roles.v1"
            or roles.get("qualified") is not False
            or roles.get("ca_private_key_mounted_in_consumer") is not False):
        raise OperatorError("retained consumer role receipt differs")
    return roles


def _completed(operator):
    """Require the observations emitted by the original activation and chat exercise."""
    roles = _retained_roles(operator)
    _retained_binding(operator, _replica_identity(operator))
    activation = _phase_observation(operator, "activate")
    verification = _phase_observation(operator, "verify")
    owner = operator.state["bootstrap_owner"]
    if (roles.get("bootstrap_owner_requested") is not owner
            or activation.get("bootstrap_owner_requested") is not owner
            or activation.get("bootstrap_owner_authenticated") is not owner
            or activation.get("authenticated_role") not in ("viewer", "editor", "admin")
            or (owner and activation["authenticated_role"] != "admin")
            or activation.get("source_first_phase") not in ("source-ready", "ready")
            or activation.get("chosen_account_authenticated_and_onboarded") is not True
            or activation.get("backend_ready_observed") is not True
            or activation.get("engine_ready_observed") is not True
            or activation.get("full_stack_qualified") is not False
            or activation.get("browser_journey_qualified") is not False
            or not _digest(activation.get("frontend_shell_sha256"))):
        raise OperatorError("retained account and activation evidence differs")
    chat = verification.get("authenticated_chat")
    if (type(chat) is not dict or chat.get("phase") != "completed"
            or chat.get("persisted") is not True or chat.get("replay_verified") is not True
            or verification.get("current_full_guarded_ready") is not True
            or verification.get("full_stack_qualified") is not False):
        raise OperatorError("completed persisted chat and replay evidence required")


def _digest(value):
    return type(value) is str and re.fullmatch("[0-9a-f]{64}", value) is not None


def _retained_binding(operator, replica_set_id):
    migration = _phase_observation(operator, "mongo").get("migration")
    if (type(migration) is not dict or migration.get("schema") != "skeleton.guarded-install-migration-receipt.v2"
            or migration.get("install_nonce") != operator.nonce
            or migration.get("replica_set_id") != replica_set_id
            or migration.get("scoped_principals_authenticated") is not True
            or not _digest(migration.get("binding_sha256"))):
        raise OperatorError("retained source deployment differs")
    return migration["binding_sha256"]


def _containers(operator):
    operator.verify_custody()
    ids = compose.run(["docker", "container", "ls", "--all", "--quiet", "--no-trunc",
        "--filter", "label=com.docker.compose.project=" + operator.project]).decode().split()
    result = {}
    for identifier in ids:
        if not re.fullmatch(r"[0-9a-f]{64}", identifier):
            raise OperatorError("exact retained container identity required")
        value = compose.json_run(["docker", "container", "inspect", identifier])[0]
        service = value["Config"]["Labels"]["com.docker.compose.service"]
        if service in result:
            raise OperatorError("ambiguous service container denied")
        result[service] = {"id": identifier, **value["State"]}
    return result


def _replica_identity(operator):
    identity = installer._read_owned(operator.root / "replica-set-identity.json")
    if (set(identity) != {"nonce", "replica_set_id"} or identity["nonce"] != operator.nonce
            or type(identity["replica_set_id"]) is not str
            or not re.fullmatch("[0-9a-f]{24}", identity["replica_set_id"])):
        raise OperatorError("retained replica identity custody differs")
    return identity["replica_set_id"]


def _observe_replica(operator):
    expected = _replica_identity(operator)

    def execute(service, source, timeout):
        return operator.compose("exec", "-T", service, *mongo.MONGOSH_COMMAND,
            data=source, timeout=timeout).decode()
    mongo.wait_authenticated_members(execute)
    # A retained expected ID makes the existing helper observation-only, even
    # if a member responds NotYetInitialized. No initiate callback is supplied.
    return mongo.initialize_replica(execute,
        expected_replica_set_id=expected).to_wire()


_SOURCE_OBSERVATION = '''
import hashlib,json,re
from pymongo import MongoClient
from pymongo.read_concern import ReadConcern
from skeleton.app.guarded_stack import GuardedEngineConfig
from skeleton.persistence.source_writer_custody import SourceDeploymentBinding
value=GuardedEngineConfig.from_manifest('/run/skeleton/engine.json').to_dict()
binding=SourceDeploymentBinding.from_wire(value['source_binding'])
with MongoClient(value['mongo_uri'],retryReads=False,retryWrites=False,serverSelectionTimeoutMS=3000,socketTimeoutMS=5000) as client:
 if client.admin.command('hello').get('setName')!=binding.replica_set: raise RuntimeError('replica differs')
 database=client[binding.epoch_database]
 row=database.get_collection('canonical_source_writer_sessions',read_concern=ReadConcern('linearizable')).find_one({'_id':value['source_authority_id']},max_time_ms=2000)
 if (type(row)!=dict or row.get('schema')!='skeleton.source-writer-session.v2' or row.get('binding_sha256')!=binding.digest or row.get('status') not in {'active','closed'} or not re.fullmatch(r'[0-9a-f]{64}',row.get('session_id',''))): raise RuntimeError('source session unavailable')
 writing=database.get_collection('canonical_source_epochs',read_concern=ReadConcern('linearizable')).find_one({'phase':'writing'},{'_id':1},max_time_ms=2000)
 print(json.dumps({'binding_sha256':binding.digest,'session_sha256':hashlib.sha256(row['session_id'].encode()).hexdigest(),'status':row['status'],'writing_absent':writing is None}))
'''


def _source_observation(operator):
    expected = _retained_binding(operator, _replica_identity(operator))
    result = operator.job(_SOURCE_OBSERVATION,
        mounts=[(operator.volumes["engine_role"], "/run/skeleton", True, "volume")],
        image=operator.state["images"]["engine"], user="21028:21028",
        network=operator.project + "_guarded", timeout=30, memory="256m")
    if (type(result) is not dict or set(result) != {"binding_sha256", "session_sha256", "status", "writing_absent"}
            or result["binding_sha256"] != expected or not _digest(result["session_sha256"])
            or result["status"] not in ("active", "closed") or type(result["writing_absent"]) is not bool):
        raise OperatorError("source session does not match the installed deployment")
    return result


_SOURCE_DIAGNOSTIC = """
import json
from skeleton.app.guarded_stack import diagnose_source_role
print(json.dumps(diagnose_source_role(**operator_input), allow_nan=False))
"""


def _mongo_generation(operator):
    """Require the same three running member processes on both sides of the scan."""
    containers = _containers(operator)
    generation = {}
    for name in ("mongo-0", "mongo-1", "mongo-2"):
        value = containers.get(name)
        if not value or not _running(value) or not value.get("StartedAt"):
            raise OperatorError("three retained Mongo members must already be running")
        generation[name] = (value["id"], value["Pid"], value["StartedAt"])
    return generation


def _public_inventory(result, limit):
    """Project only bounded counters. Keep role fingerprints out of public output."""
    if (type(result) is not dict or set(result) != {"same_primary_observed", "inventory"}
            or result["same_primary_observed"] is not True or type(result["inventory"]) is not dict):
        raise OperatorError("both source observations required")
    data = result["inventory"]
    if (data.get("schema") != "skeleton.guarded-actor-epoch-inventory.v1"
            or type(data.get("limit")) is not int or data["limit"] != limit
            or any(data.get(key) is not False for key in (
                "writes_performed", "migration_authorized", "writer_quiescence_verified", "guarded_local_ai_ready"))
            or any(type(data.get(key)) is not bool for key in ("truncated", "complete"))):
        raise OperatorError("unrecognized source observation")
    keys = ("scanned", "invalid_source_rows", "actors", "stable", "missing", "unstable", "invalid_epochs")
    if not all(key in data for key in keys):
        raise OperatorError("missing source counts")
    counts = {key: data[key] for key in keys}
    if (any(type(counts[k]) is not int for k in keys[:2])
            or not 0 <= counts["invalid_source_rows"] <= counts["scanned"] <= limit
            or (data["truncated"] and counts["scanned"] != limit)):
        raise OperatorError("invalid source population")
    if data["truncated"] or counts["invalid_source_rows"]:
        if data["complete"] or any(counts[k] is not None for k in keys[2:]):
            raise OperatorError("partial source scan cannot establish actor counts")
    elif (any(type(counts[k]) is not int or not 0 <= counts[k] <= counts["scanned"] for k in keys[2:])
          or counts["actors"] != sum(counts[k] for k in keys[3:])
          or bool(counts["actors"]) != bool(counts["scanned"])
          or data["complete"] != (counts["invalid_epochs"] == 0)):
        raise OperatorError("inconsistent actor counts")
    return {"action": "diagnose", "same_primary_observed": True, "limit": limit, **counts,
            "complete": data["complete"], "truncated": data["truncated"],
            "status": "observed" if data["complete"] and counts["actors"] == counts["stable"] else "review",
            "ready": False, "guarded_local_ai_ready": False, "writes_performed": False,
            "migration_authorized": False, "writer_quiescence_verified": False}


def diagnose(operator, *, limit=10000):
    """Read the two roles separately, including after roles and before activation."""
    if type(limit) is not int or not 1 <= limit <= 10000:
        raise OperatorError("diagnostic source limit must be 1 to 10000")
    _retained_roles(operator)
    generation = _mongo_generation(operator)
    replica = _observe_replica(operator)
    binding = _retained_binding(operator, replica["replica_set_id"])

    def observe(role, uid, backend=None):
        return operator.job(_SOURCE_DIAGNOSTIC,
            mounts=[(operator.volumes[role + "_role"], "/run/skeleton", True, "volume")],
            image=operator.state["images"][role], user=f"{uid}:{uid}", network=operator.project + "_guarded",
            timeout=90, memory="384m", data={"role": role, "expected_binding": binding,
                                           "backend": backend, "limit": limit})

    first = observe("backend", 21029)
    # Pass only the fixed, non-secret observation format between jobs. The
    # engine independently verifies freshness and the checksum inside its image.
    digests = ("binding_sha256", "principal_sha256", "primary_sha256", "observation_sha256")
    if (type(first) is not dict or set(first) != {
            "schema", "code", "role", "observed_at_ms", "writes_performed", "guarded_local_ai_ready", *digests}
            or first["schema"] != "skeleton.guarded-role-primary.v1"
            or first["code"] != "primary_observed" or first["role"] != "backend"
            or first["writes_performed"] is not False or first["guarded_local_ai_ready"] is not False
            or type(first["observed_at_ms"]) is not int or not 0 < first["observed_at_ms"] < 2**63
            or any(not _digest(first[k]) for k in digests)
            or first["binding_sha256"] != binding):
        raise OperatorError("backend observation unavailable")
    report = _public_inventory(observe("engine", 21028, first), limit)
    if _observe_replica(operator) != replica or _mongo_generation(operator) != generation:
        raise OperatorError("replica changed during diagnosis")
    return report


def _ready():
    status, backend = installer._http("http://127.0.0.1:8001", "/api/health/ready")
    engine_status, engine = installer._http("http://127.0.0.1:8010", "/api/v1/health/ready")
    return status == 200 and health.backend_ready(backend) and engine_status == 200 and health.engine_ready(engine)


def _running(state):
    return (state.get("Running") is True and type(state.get("Pid")) is int and state["Pid"] > 0
            and not any(state.get(key) for key in ("Dead", "Paused", "Restarting", "OOMKilled", "Error")))


def _clean_exit(name, state):
    return (state.get("Running") is False and type(state.get("Pid")) is int and state["Pid"] == 0
            and not any(state.get(key) for key in ("Dead", "Paused", "Restarting", "OOMKilled", "Error"))
            and type(state.get("ExitCode")) is int
            and state["ExitCode"] in ({0, 143} if name in SUPERVISED else {0}))


def _running_snapshot(operator, previous):
    """A Docker restart reuses the container ID but changes the process generation."""
    after = _containers(operator)
    if set(after) != set(previous):
        raise OperatorError("service inventory changed during admission")
    for name, before in previous.items():
        state = after[name]
        if (not _running(state) or before["id"] != state["id"]
                or type(state.get("StartedAt")) is not str or not state["StartedAt"]
                or state["StartedAt"].startswith("0001-")
                or (before["Running"] and (before["Pid"], before.get("StartedAt"))
                    != (state["Pid"], state["StartedAt"]))):
            raise OperatorError("service identity or running state changed during admission")
    return after


def _observe_running(operator, current):
    """Check the same running processes on both sides of the source probe."""
    before = _running_snapshot(operator, current)
    source = _source_observation(operator)
    if source.get("status") != "active" or source.get("writing_absent") is not True:
        raise OperatorError("current source custody is not stable and active")
    _running_snapshot(operator, before)
    return source


def status(operator):
    containers = _containers(operator)
    services = {name: _running(value) for name, value in containers.items()}
    result = {"action": "status", "services": services, "ready": False}
    if set(containers) == set(compose.SERVICES) and all(services.values()):
        try:
            _completed(operator)
            if _ready():
                _observe_replica(operator)
                frontend = installer._wait_frontend(time.monotonic() + 5)
                if not _ready():
                    raise OperatorError("service readiness changed during frontend admission")
                _observe_running(operator, containers)
                result.update(frontend)
                result["ready"] = True
        except (OperatorError, mongo.MongoOperatorError):
            # Preserve the useful service observations on a held installation.
            result["status"] = "held"
    return result


def start(operator):
    current = _containers(operator)
    if set(current) != set(compose.SERVICES):
        raise OperatorError("all original completed-installation service containers are required; no replacement or adoption")
    for name, state in current.items():
        if not _running(state) and not _clean_exit(name, state):
            raise OperatorError("uncertain prior service exit requires explicit operator review")
    if all(_running(value) for value in current.values()) and _ready():
        replica = _observe_replica(operator)
        frontend = installer._wait_frontend(time.monotonic() + 30)
        if not _ready():
            raise OperatorError("service readiness changed during frontend admission")
        source = _observe_running(operator, current)
        return {"action": "start", "ready": True, "already_started": True,
            "replica_observed": replica, "source_session_observed": source, **frontend}
    operator.compose("start", "mongo-0", "mongo-1", "mongo-2", timeout=90)
    replica = _observe_replica(operator)
    prior_source = _source_observation(operator)
    if not current["backend"].get("Running") and (prior_source.get("status") != "closed" or prior_source.get("writing_absent") is not True):
        raise OperatorError("prior source writer is not closed and stable; explicit operator recovery required")
    operator.compose("start", "local-reviewer", "chroma", "backend", timeout=90)
    deadline = time.monotonic() + 150
    installer._wait_http("http://127.0.0.1:8001", "/api/health/guarded",
        health.source_ready, deadline)
    operator.compose("start", "skeleton", timeout=60)
    installer._wait_services(deadline)
    operator.compose("start", "frontend", timeout=60)
    launched = _running_snapshot(operator, current)
    frontend = installer._wait_frontend(time.monotonic() + 30)
    installer._wait_services(time.monotonic() + 10)
    source = _observe_running(operator, launched)
    if source.get("binding_sha256") != prior_source.get("binding_sha256"):
        raise OperatorError("source binding changed during service startup")
    if (not current["backend"].get("Running") and source.get("session_sha256") == prior_source.get("session_sha256")):
        raise OperatorError("new source process session was not independently observed")
    return {"action": "start", "ready": True, "prior_source_session_observed": prior_source, "replica_observed": replica,
        "source_session_observed": source, **frontend}


def _stop_service(operator, name, current):
    state = current[name]
    if state.get("Running"):
        grace = SUPERVISED_STOP_SECONDS if name in SUPERVISED else SUPPORT_STOP_SECONDS
        operator.compose("stop", "--timeout", str(grace), name, timeout=grace + 15)
    after = _containers(operator)
    stopped = after.get(name)
    if (stopped is None or stopped["id"] != state["id"] or not _clean_exit(name, stopped)):
        raise OperatorError("exact service exit is uncertain; private state retained for operator review")
    return stopped["ExitCode"]


def stop(operator):
    current = _containers(operator)
    if any(not _running(state) and not _clean_exit(name, state) for name, state in current.items()):
        raise OperatorError("uncertain prior service exit requires explicit operator review")
    if not any(value.get("Running") for value in current.values()):
        return {"action": "stop", "ready": False, "physical_containers_stopped": True,
            "already_stopped": True, "source_session_closure_observed": False}
    if not all(current.get(name, {}).get("Running") for name in ("mongo-0", "mongo-1", "mongo-2")):
        raise OperatorError("source members must remain available for exact closure observation")
    writer_used = "backend" in current and not current["backend"].get("StartedAt", "").startswith("0001-")
    source_before = _source_observation(operator) if writer_used else None
    if source_before is not None and source_before.get("status") not in {"active", "closed"}:
        raise OperatorError("exact source writer observation unavailable")
    exits = {}
    for name in ("frontend", "skeleton", "backend"):
        if name in current:
            exits[name] = _stop_service(operator, name, current)
    source_after = _source_observation(operator) if source_before is not None else None
    if source_before is not None and (source_after.get("binding_sha256") != source_before.get("binding_sha256")
            or source_after.get("session_sha256") != source_before.get("session_sha256")
            or source_after.get("status") != "closed" or source_after.get("writing_absent") is not True):
        raise OperatorError("exact writer did not close with stable sources; Mongo retained for audited recovery")
    for name in ("local-reviewer", "chroma", "mongo-0", "mongo-1", "mongo-2"):
        if name in current:
            exits[name] = _stop_service(operator, name, current)
    after = _containers(operator)
    if (set(after) != set(current)
            or any(after[name]["id"] != state["id"] or not _clean_exit(name, after[name])
                   for name, state in current.items())):
        raise OperatorError("service identity or physical exit changed during shutdown")
    return {"action": "stop", "ready": False, "physical_containers_stopped": True,
        "source_session_closed": source_after, "exit_codes": exits,
        "internal_engine_drain_independently_qualified": False}


def _load_existing(args, state):
    compose.inspect_daemon()
    source, images = compose.validate_build(args.repository, args.source_ref, args.images_env, args.build_receipt)
    fields = {"schema", "nonce", "source", "images", "volumes", "cache", "embedding_cache", "actor_sha256", "profile", "readiness_qualified", "bootstrap_owner"}
    if (set(state) != fields or state["schema"] != installer.SCHEMA or state["source"] != source
            or state["images"] != images or state["profile"] != "full-guarded-local"
            or state["readiness_qualified"] is not False or type(state["bootstrap_owner"]) is not bool
            or not re.fullmatch(r"[0-9a-f]{64}", state["actor_sha256"])
            or type(state["cache"]) is not dict or type(state["embedding_cache"]) is not dict):
        raise OperatorError("existing completed installation identity differs")
    operator = compose.DockerOperator(args.repository, args.operator_root, state)
    for relative in (*installer.OPERATOR_FILES, "scripts/manage_guarded_local.py",
                     "scripts/windows/guarded-app.ps1", "scripts/windows/SkeletonFirstInstall.psm1"):
        installer._source_bytes(args.repository, source["commit"], relative)
    installer._policy_bytes(installer._source_bytes(args.repository, source["commit"], "backend/routes/ai.py"))
    for filename, expected in (("guarded-images.env", installer._images_env(images)),
            ("operator.env", installer._operator_env(state))):
        if read_bounded(private_path(operator.root / filename)) != expected:
            raise OperatorError("private installation Compose inputs changed")
    if installer._read_owned(operator.root / "operator.compose.json") != compose.override_model(
            operator.nonce, source["commit"], operator.volumes):
        raise OperatorError("private installation override changed")
    operator.verify_custody()
    return operator


def manage(args):
    args.repository = args.repository.expanduser().absolute()
    if args.repository != ROOT or args.repository.resolve() != ROOT:
        raise OperatorError("lifecycle source must be the executed committed repository")
    args.operator_root = args.operator_root.expanduser().absolute()
    private_path(args.operator_root, directory=True)
    state = installer._read_owned(args.operator_root / "installation.json")
    initial = compose.DockerOperator(args.repository, args.operator_root, state)
    with installation_lock(initial.root, initial.nonce):
        operator = _load_existing(args, state)
        if installer._read_owned(operator.root / "installation.json") != state:
            raise OperatorError("installation identity changed during lifecycle admission")
        if args.command == "start":
            _completed(operator)
            result = start(operator)
        elif args.command == "diagnose":
            result = diagnose(operator, limit=args.limit if args.limit is not None else 10000)
        elif args.command == "stop":
            result = stop(operator)
        else:
            result = status(operator)
        return {"schema": SCHEMA, **result, "qualified": False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("status", "start", "stop", "diagnose"))
    parser.add_argument("--limit", type=int, help="diagnose only, maximum total source rows (1 to 10000)")
    parser.add_argument("--repository", type=Path, default=ROOT)
    parser.add_argument("--source-ref", default="HEAD")
    for name in ("images-env", "build-receipt", "operator-root"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args(argv)
    if args.limit is not None and (args.command != "diagnose" or not 1 <= args.limit <= 10000):
        parser.error("--limit requires diagnose and an integer from 1 to 10000")
    try:
        with compose.local_session():
            result = manage(args)
            print(json.dumps(result, sort_keys=True))
            if args.command == "diagnose" and result["status"] != "observed":
                return 2
        return 0
    except (OperatorError, mongo.MongoOperatorError):
        print(json.dumps({"schema": SCHEMA, "action": args.command, "status": "held",
            "message": "Guarded app lifecycle held. Inspect retained private installation and source custody; no automatic recovery was attempted.", "qualified": False}))
        return 2
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        print(json.dumps({"schema": SCHEMA, "action": args.command, "status": "held",
            "message": "Guarded installation inputs or local runtime could not be verified.", "qualified": False}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
