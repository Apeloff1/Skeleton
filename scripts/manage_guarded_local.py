#!/usr/bin/env python3
"""Inspect, start or stop one completed exact guarded local installation.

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


def _completed(operator):
    for phase in ("roles", "activate", "verify"):
        path = operator.root / ("phase-" + phase + "-complete.json")
        if not path.exists():
            raise OperatorError("completed installation required; use the installation operator for held phases")
        value = installer._read_owned(path)
        if (set(value) != {"nonce", "phase", "observation"}
                or value["nonce"] != operator.nonce or value["phase"] != phase
                or type(value["observation"]) is not dict):
            raise OperatorError("completed installation phase custody differs")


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


def _observe_replica(operator):
    identity = installer._read_owned(operator.root / "replica-set-identity.json")
    if set(identity) != {"nonce", "replica_set_id"} or identity["nonce"] != operator.nonce:
        raise OperatorError("retained replica identity custody differs")
    def execute(service, source, timeout):
        return operator.compose("exec", "-T", service, *mongo.MONGOSH_COMMAND,
            data=source, timeout=timeout).decode()
    mongo.wait_authenticated_members(execute)
    # A retained expected ID makes the existing helper observation-only, even
    # if a member responds NotYetInitialized. No initiate callback is supplied.
    return mongo.initialize_replica(execute,
        expected_replica_set_id=identity["replica_set_id"]).to_wire()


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
    return operator.job(_SOURCE_OBSERVATION,
        mounts=[(operator.volumes["engine_role"], "/run/skeleton", True, "volume")],
        image=operator.state["images"]["engine"], user="21028:21028",
        network=operator.project + "_guarded", timeout=30, memory="256m")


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


def _observe_running(operator, current):
    """Recheck the same retained containers after startup and readiness waits."""
    after = _containers(operator)
    if (set(after) != set(current)
            or any(state["id"] != after[name]["id"] or not _running(after[name])
                   for name, state in current.items())):
        raise OperatorError("service identity or running state changed during admission")
    source = _source_observation(operator)
    if source.get("status") != "active" or source.get("writing_absent") is not True:
        raise OperatorError("current source custody is not stable and active")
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
                _observe_running(operator, containers)
                result.update(installer._wait_frontend(time.monotonic() + 5))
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
    frontend = installer._wait_frontend(time.monotonic() + 30)
    source = _observe_running(operator, current)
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
        elif args.command == "stop":
            result = stop(operator)
        else:
            result = status(operator)
        return {"schema": SCHEMA, **result, "qualified": False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("status", "start", "stop"))
    parser.add_argument("--repository", type=Path, default=ROOT)
    parser.add_argument("--source-ref", default="HEAD")
    for name in ("images-env", "build-receipt", "operator-root"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        with compose.local_session():
            print(json.dumps(manage(args), sort_keys=True))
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
