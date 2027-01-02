#!/usr/bin/env python3
"""Create and exercise one fresh guarded local deployment using native Docker.

Host execution is standard-library-only on Python 3.11 Windows or POSIX. Linux
artifact/crypto/Mongo work runs in bounded, labelled one-off admitted image jobs.
No existing deployment, writer generation, role key or source namespace is adopted.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import inspect
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.guarded_operator import OperatorError, closed_json, private_path, write_new, installation_lock, read_bounded
from scripts.guarded_operator import artifacts, compose, health, mongo, roles

SCHEMA = "skeleton.guarded-local-operator.v1"
PUBLIC_JOB_FILES = ("scripts/provision_local_ai.py", "scripts/ai_chat_installed_smoke.py",
    "scripts/guarded_operator/__init__.py", "scripts/guarded_operator/artifacts.py",
    "scripts/guarded_operator/roles.py", "backend/core/auth_security.py")
OPERATOR_FILES = (*PUBLIC_JOB_FILES, "scripts/provision_guarded_local.py", "scripts/guarded_operator/compose.py",
    "scripts/guarded_operator/mongo.py", "scripts/guarded_operator/health.py", "docker-compose.guarded.yml")


def _write_owned(path, value):
    write_new(path, value)
    private_path(path, create_acl=os.name == "nt")


def _read_owned(path):
    private_path(path)
    return closed_json(read_bounded(path))


def _source_bytes(repository, commit, relative):
    value = compose.run(["git", "show", commit + ":" + relative], cwd=repository, maximum=1024**2)
    if (repository / relative).read_bytes() != value:
        raise OperatorError("operator execution source differs from selected committed source")
    return value


def _policy_bytes(source):
    tree = ast.parse(source)
    assignments = [node.value for node in tree.body if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "CHAT_INSTRUCTION_POLICY" for target in node.targets)]
    if len(assignments) != 1 or not isinstance(assignments[0], ast.Call):
        raise OperatorError("canonical application instruction policy declaration unavailable")
    fields = {item.arg: ast.literal_eval(item.value) for item in assignments[0].keywords}
    if (fields.get("policy_id") != "backend.ai.chat.jeeves" or fields.get("version") != "1"
            or fields.get("instructions") != roles.PRODUCT_INSTRUCTIONS):
        raise OperatorError("operator policy bytes differ from canonical application policy")


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, newurl):
        return None


def _operator_env(state):
    variables = {"SKL_GUARDED_" + key.upper() + "_VOLUME": value for key, value in state["volumes"].items()
        if key not in {"operator_state", "native_assets", "semantic_assets"}}
    variables.update(SKL_GUARDED_NATIVE_DIR="native_assets", SKL_GUARDED_EMBEDDING_DIR="semantic_assets")
    return "".join(name + "=" + value + "\n" for name, value in sorted(variables.items())).encode()


def _images_env(images):
    return "".join("SKL_GUARDED_" + role.upper() + "_IMAGE=" + images[role] + "\n" for role in compose.ROLES).encode()


def _validate_account_owner(account, bootstrap_owner):
    # This existing framework-free owner needs no backend framework/runtime.
    from backend.core.auth_security import resolve_seed_admin
    roles.owner_seed_environment(account, bootstrap_owner, resolver=resolve_seed_admin)


def _new_root(args, source, images, cache, embedding_cache):
    root = args.operator_root.expanduser().absolute()
    account = roles.account_input(read_bounded(private_path(args.account_file), maximum=8192))
    _validate_account_owner(account, args.bootstrap_owner)
    if not root.parent.is_dir() or root.exists() or root.is_symlink():
        raise OperatorError("new operator root under an existing directory required")
    root.mkdir(mode=0o700)
    private_path(root, directory=True, create_acl=os.name == "nt")
    nonce = secrets.token_hex(16)
    state = {"schema": SCHEMA, "nonce": nonce, "source": source, "images": images,
        "volumes": compose.volume_names(nonce), "cache": cache, "embedding_cache": embedding_cache,
        "actor_sha256": hashlib.sha256(account["email"].encode()).hexdigest(),
        "profile": "full-guarded-local", "readiness_qualified": False, "bootstrap_owner": args.bootstrap_owner}
    _write_owned(root / "installation.json", state)
    _write_owned(root / "guarded-images.env", _images_env(images))
    _write_owned(root / "operator.env", _operator_env(state))
    _write_owned(root / "operator.compose.json", compose.override_model(nonce, source["commit"], state["volumes"]))
    jobs = root / "jobs"
    jobs.mkdir(mode=0o700)
    private_path(jobs, directory=True, create_acl=os.name == "nt")
    package = jobs / "guarded_operator"
    package.mkdir(mode=0o700)
    private_path(package, directory=True, create_acl=os.name == "nt")
    for relative in PUBLIC_JOB_FILES:
        value = _source_bytes(args.repository, source["commit"], relative)
        target = package / Path(relative).name if "/guarded_operator/" in relative else jobs / Path(relative).name
        _write_owned(target, value)
    return state


def _load_root(args, source, images, cache, embedding_cache):
    root = private_path(args.operator_root, directory=True)
    state = _read_owned(root / "installation.json")
    if (set(state) != {"schema", "nonce", "source", "images", "volumes", "cache", "embedding_cache", "actor_sha256", "profile", "readiness_qualified", "bootstrap_owner"}
            or state["schema"] != SCHEMA or state["source"] != source or state["images"] != images
            or state["profile"] != "full-guarded-local" or state["readiness_qualified"] is not False
            or type(state["bootstrap_owner"]) is not bool or state["bootstrap_owner"] is not args.bootstrap_owner
            or state["volumes"] != compose.volume_names(state["nonce"]) or state["cache"] != cache or state["embedding_cache"] != embedding_cache):
        raise OperatorError("existing private installation identity differs; no adoption or retargeting")
    account = roles.account_input(read_bounded(private_path(args.account_file), maximum=8192))
    if hashlib.sha256(account["email"].encode()).hexdigest() != state["actor_sha256"]:
        raise OperatorError("chosen real startup account differs from installation")
    for path in (root / "guarded-images.env", root / "operator.env", root / "operator.compose.json"):
        private_path(path)
    if (root / "guarded-images.env").read_bytes() != _images_env(images) or (root / "operator.env").read_bytes() != _operator_env(state):
        raise OperatorError("private Compose/image environment changed")
    expected_override = compose.override_model(state["nonce"], source["commit"], state["volumes"])
    if _read_owned(root / "operator.compose.json") != expected_override:
        raise OperatorError("private Compose override changed")
    for relative in PUBLIC_JOB_FILES:
        target = root / "jobs" / ("guarded_operator/" if "/guarded_operator/" in relative else "") / Path(relative).name
        if private_path(target).read_bytes() != _source_bytes(args.repository, source["commit"], relative):
            raise OperatorError("staged known operator job differs from committed source")
    return state


def _mounts(operator, keys=(), *, operator_write=True, jobs=True):
    result = [(operator.volumes["operator_state"], "/run/operator", not operator_write, "volume")]
    if jobs:
        result.append((operator.root / "jobs", "/opt/operator", True, "bind"))
    for key in keys:
        target = {"native_assets": "/app/local-ai", "semantic_assets": "/app/local-embeddings", "mongo_secrets": "/run/mongo-secrets"}.get(key, "/out/" + key)
        result.append((operator.volumes[key], target, False, "volume"))
    return result


def _job(operator, expression, *, keys=(), data=None, timeout=180, **kwargs):
    code = "import sys,json; sys.path.insert(0,'/opt/operator')\n" + expression + "\n"
    return operator.job(code, mounts=_mounts(operator, keys), data=data, timeout=timeout, **kwargs)


def _phase(operator, name, function, *, resumable=False):
    complete = operator.root / ("phase-" + name + "-complete.json")
    started = operator.root / ("phase-" + name + "-started.json")
    if complete.exists():
        value = _read_owned(complete)
        if value.get("nonce") != operator.nonce or value.get("phase") != name:
            raise OperatorError("phase observation custody differs")
        return value["observation"]
    if started.exists():
        value = _read_owned(started)
        if value != {"nonce": operator.nonce, "phase": name} or not resumable:
            raise OperatorError("uncertain " + name + " phase requires private operator audit; no automatic replacement")
    else:
        _write_owned(started, {"nonce": operator.nonce, "phase": name})
    print(json.dumps({"phase": name, "status": "executing", "qualified": False}), flush=True)
    result = function()
    _write_owned(complete, {"nonce": operator.nonce, "phase": name, "observation": result})
    return result


def _ensure_support_images(operator):
    observations = {}
    for key, reference in (("mongo", compose.MONGO_IMAGE), ("chroma", compose.CHROMA_IMAGE)):
        try:
            value = compose.inspect_image(reference)
        except OperatorError:
            compose.run(["docker", "pull", "--platform", "linux/amd64", reference], timeout=900)
            value = compose.inspect_image(reference)
        observations[key] = value["Id"]
    # The image defines a named account; Config.User may be blank because its
    # known entrypoint drops root only after fresh initialization.
    import uuid
    job_nonce = uuid.uuid4().hex
    name = "skeleton-guarded-mongo-uid-" + job_nonce
    try:
        raw = compose.run(["docker", "run", "--rm", "--name", name,
            "--label", compose.LABEL + "=" + operator.nonce, "--label", "io.skeleton.guarded.job=" + job_nonce,
            "--network", "none", "--read-only", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges:true", "--entrypoint", "sh", observations["mongo"], "-ec", "id -u mongodb"], timeout=20)
    finally:
        found = compose.run(["docker", "container", "ls", "--all", "--quiet", "--no-trunc", "--filter", "name=^/" + name + "$",
            "--filter", "label=" + compose.LABEL + "=" + operator.nonce,
            "--filter", "label=io.skeleton.guarded.job=" + job_nonce]).decode().strip()
        if found:
            if not __import__("re").fullmatch(r"[0-9a-f]{64}", found):
                raise OperatorError("ambiguous Mongo UID probe custody")
            compose.run(["docker", "container", "rm", "--force", found], timeout=30)
            if compose.run(["docker", "container", "ls", "--all", "--quiet", "--filter", "id=" + found]).strip():
                raise OperatorError("Mongo UID probe physical retirement unproven")
    try:
        uid = int(raw.strip())
    except ValueError:
        raise OperatorError("actual Mongo image account UID unavailable") from None
    if not 1 <= uid <= 65534:
        raise OperatorError("Mongo image nonroot account required")
    return {"images": observations, "mongo_uid": uid}


def _http(origin, path, *, body=None, token=None, timeout=10):
    payload = None if body is None else json.dumps(body).encode()
    headers = {"Accept": "application/json"}
    if payload is not None:
        headers["Content-Type"] = "application/json"
    if token is not None:
        headers["Authorization"] = "Bearer " + token
    request = urllib.request.Request(origin + path, data=payload, headers=headers)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirects())
    try:
        with opener.open(request, timeout=timeout) as response:
            if (response.status != 200 or response.headers.get_content_type() != "application/json"
                    or response.headers.get("Content-Encoding", "identity").lower() != "identity"):
                return 0, {}
            return response.status, closed_json(response.read(262145))
    except urllib.error.HTTPError as error:
        raw = error.read(262145)
        try:
            return error.code, closed_json(raw)
        except OperatorError:
            return error.code, {}
    except (OSError, ValueError):
        return 0, {}


def _wait_http(origin, path, predicate, deadline):
    while time.monotonic() < deadline:
        status, value = _http(origin, path, timeout=min(5, max(0.1, deadline - time.monotonic())))
        if value.get("phase") in ("retrieval-held", "source-held", "dependency-held"):
            raise OperatorError("guarded source/retrieval owner reported a hold; explicit audited recovery required")
        if status == 200 and predicate(value) and time.monotonic() < deadline:
            return value
        time.sleep(min(1, max(0, deadline - time.monotonic())))
    raise OperatorError("actual guarded HTTP admission was not observed before deadline")


def _wait_services(deadline):
    _wait_http("http://127.0.0.1:8001", "/api/health/ready", health.backend_ready, deadline)
    _wait_http("http://127.0.0.1:8010", "/api/v1/health/ready", health.engine_ready, deadline)


def _wait_frontend(deadline):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirects())
    while time.monotonic() < deadline:
        try:
            with opener.open("http://127.0.0.1:3000/", timeout=min(5, max(0.1, deadline - time.monotonic()))) as response:
                raw = response.read(1048577)
                if (response.status == 200 and response.headers.get_content_type() == "text/html"
                        and 0 < len(raw) <= 1048576 and b"<html" in raw.lower() and b"<script" in raw.lower()):
                    return {"frontend_shell_sha256": hashlib.sha256(raw).hexdigest(), "browser_journey_qualified": False}
        except (OSError, ValueError):
            pass
        time.sleep(min(1, max(0, deadline - time.monotonic())))
    raise OperatorError("actual frontend HTML shell was not observed before deadline")


def _assert_account_identity(identity, account, bootstrap_owner):
    user = identity.get("user")
    if (identity.get("authenticated") is not True or type(user) is not dict
            or user.get("email") != account["email"] or user.get("tenant_id") != "default"
            or user.get("disabled") is True or user.get("role") not in {"viewer", "editor", "admin"}
            or bootstrap_owner and user.get("role") != "admin"):
        raise OperatorError("chosen real account email, tenant or requested owner role was not independently authenticated")
    return user["role"]


def _authenticate_account(origin, account, bootstrap_owner):
    # Existing login also invokes the explicit canonical seed owner. Signup
    # fallback accepts only the exact declared duplicate response, then obtains
    # a real session through login; no role/JWT is manufactured by the operator.
    status, authenticated = _http(origin, "/api/auth/login", body=account, timeout=15)
    if status == 401:
        status, authenticated = _http(origin, "/api/auth/register", body=account, timeout=20)
        if bootstrap_owner and status == 400 and authenticated == {"detail": "Email already registered"}:
            status, authenticated = _http(origin, "/api/auth/login", body=account, timeout=15)
    if status != 200:
        raise OperatorError("real account authentication/onboarding held; private account retained, no fixture actor inserted")
    token = authenticated.get("access_token")
    if (type(token) is not str or not 32 <= len(token) <= 4096 or token != token.strip()
            or bootstrap_owner and authenticated.get("role") != "admin"):
        raise OperatorError("actual account onboarding did not return a bounded token and requested owner role")
    status, identity = _http(origin, "/api/auth/me", token=token)
    if status != 200:
        raise OperatorError("chosen real account token was not independently authenticated")
    role = _assert_account_identity(identity, account, bootstrap_owner)
    return token, role


def _current_owner_observation(operator, account_file):
    enabled = operator.state["bootstrap_owner"]
    if not enabled:
        return {"bootstrap_owner_requested": False, "bootstrap_owner_authenticated": False}
    account = roles.account_input(read_bounded(private_path(account_file), maximum=8192))
    token = read_bounded(private_path(operator.root / "acceptance-token.txt"), maximum=8192).decode().strip()
    status, identity = _http("http://127.0.0.1:8001", "/api/auth/me", token=token)
    if status != 200:
        raise OperatorError("requested bootstrap owner is no longer independently authenticated")
    role = _assert_account_identity(identity, account, True)
    return {"bootstrap_owner_requested": True, "bootstrap_owner_authenticated": True, "authenticated_role": role}


def _activate(operator, account_file):
    # A repeated activation may inspect/reuse only this exact live generation.
    # Compose up is create-only here; --no-recreate forbids replacing a writer.
    operator.verify_custody()
    operator.compose("up", "--detach", "--no-recreate", "local-reviewer", "chroma", "backend", timeout=90)
    deadline = time.monotonic() + 150
    origin = "http://127.0.0.1:8001"
    diagnostic = _wait_http(origin, "/api/health/guarded", health.source_ready, deadline)
    account = roles.account_input(read_bounded(private_path(account_file), maximum=8192))
    bootstrap_owner = operator.state["bootstrap_owner"]
    token, authenticated_role = _authenticate_account(origin, account, bootstrap_owner)
    token_path = operator.root / "acceptance-token.txt"
    if token_path.exists():
        # Never replace a retained token without proving its file custody.
        private_path(token_path)
        existing = token_path.read_text().strip()
        status, prior = _http(origin, "/api/auth/me", token=existing)
        if status != 200:
            raise OperatorError("retained account token needs explicit private renewal")
        _assert_account_identity(prior, account, bootstrap_owner)
    else:
        _write_owned(token_path, (token + "\n").encode())
    if time.monotonic() >= deadline:
        raise OperatorError("source-first retrieval admission window elapsed; no writer restart attempted")
    operator.compose("up", "--detach", "--no-recreate", "skeleton", timeout=min(60, max(1, deadline - time.monotonic())))
    _wait_services(deadline)
    operator.compose("up", "--detach", "--no-recreate", "frontend", timeout=60)
    frontend = _wait_frontend(time.monotonic() + 30)
    return {**frontend,"source_first_phase": diagnostic["phase"], "chosen_account_authenticated_and_onboarded": True,
        "backend_ready_observed": True, "engine_ready_observed": True,
        "bootstrap_owner_requested": bootstrap_owner, "bootstrap_owner_authenticated": bootstrap_owner and authenticated_role == "admin",
        "authenticated_role": authenticated_role, "full_stack_qualified": False}


def install(args):
    daemon = compose.inspect_daemon()
    source, images = compose.validate_build(args.repository, args.source_ref, args.images_env, args.build_receipt)
    # Check this exact operator implementation and public Compose bytes before
    # trusting its worktree or staging any executable job source.
    for relative in OPERATOR_FILES:
        _source_bytes(args.repository, source["commit"], relative)
    _policy_bytes(_source_bytes(args.repository, source["commit"], "backend/routes/ai.py"))
    # This framework-free canonical owner keeps host help/bootstrap stdlib-only.
    # Its source was checked above before any private publication or mutation.
    chosen_account = roles.account_input(read_bounded(private_path(args.account_file), maximum=8192))
    _validate_account_owner(chosen_account, args.bootstrap_owner)
    cache = artifacts.inspect_cache(args.cache_root)
    cache["godot"] = artifacts.inspect_godot_cache(args.cache_root)
    godot_owner = _source_bytes(args.repository, source["commit"], "scripts/windows/SkeletonFirstInstall.psm1")
    if artifacts.GODOT_SHA512.encode() not in godot_owner or artifacts.GODOT_ARCHIVE.encode() not in godot_owner:
        raise OperatorError("canonical Linux Godot archive pin drift")
    catalog = closed_json(_source_bytes(args.repository, source["commit"], "machine/ai_local_embedding_provisioning.json"))
    if args.download_embeddings:
        if args.phase == "inspect":
            raise OperatorError("inspect is readonly; select prepare/all for explicit semantic acquisition")
        from scripts.provision_local_ai import _download_pinned
        destination = args.embedding_cache_root.expanduser().absolute()
        if not destination.exists():
            if not destination.parent.is_dir() or destination.parent.resolve() != destination.parent:
                raise OperatorError("existing nonsymlink embedding-cache parent required")
            destination.mkdir(mode=0o755)
        if destination.resolve() != destination or not destination.is_dir():
            raise OperatorError("nonsymlink embedding-cache directory required")
        for kind, filename in (("model", "model.onnx"), ("tokenizer", "tokenizer.json")):
            path = destination / filename
            if path.exists():
                artifacts.verify_file(path, catalog["artifacts"][kind])
            else:
                _download_pinned(path, catalog["artifacts"][kind])
                artifacts.verify_file(path, catalog["artifacts"][kind])
    embedding_cache = artifacts.inspect_cache(args.embedding_cache_root, catalog["artifacts"])
    if args.phase == "inspect" and not args.operator_root.exists():
        return {"schema": SCHEMA, "phase": "inspected", "source": source, "images": images, "daemon": daemon,
            "cache_artifacts_verified": len(cache), "semantic_artifacts_verified": len(embedding_cache),
            "bootstrap_owner_requested": args.bootstrap_owner, "qualified": False}
    if args.operator_root.exists():
        state = _load_root(args, source, images, cache, embedding_cache)
    else:
        if args.phase not in {"all", "prepare"}:
            raise OperatorError("prepare a fresh operator root before selecting this phase")
        state = _new_root(args, source, images, cache, embedding_cache)
    operator = compose.DockerOperator(args.repository, args.operator_root, state)
    if args.phase == "inspect":
        return {"schema": SCHEMA, "phase": "inspected", **operator.verify_custody(), "qualified": False}
    with installation_lock(operator.root, operator.nonce):
        return _execute(args, operator, state, source, images, cache, catalog, embedding_cache)


def _execute(args, operator, state, source, images, cache, catalog, embedding_cache):
    _phase(operator, "volumes", lambda: operator.create_volumes(), resumable=True)
    operator.verify_custody()
    operator.compose("config", "--quiet")
    def identity_phase():
        support = _ensure_support_images(operator)
        account = roles.account_input(read_bounded(private_path(args.account_file), maximum=8192))
        keys = ("mongo_secrets", *roles.UIDS.keys(), "mongo_0_data", "mongo_0_config", "mongo_1_data", "mongo_1_config", "mongo_2_data", "mongo_2_config")
        mounts = _mounts(operator, keys)
        # Initial identity job writes Mongo secrets at /out/mongo_secrets.
        mounts = [(source, "/out/mongo_secrets" if target == "/run/mongo-secrets" else target, ro, kind) for source, target, ro, kind in mounts]
        result = operator.job("import sys,json; sys.path.insert(0,'/opt/operator'); from guarded_operator.roles import prepare_identity; print(json.dumps(prepare_identity(operator_input)))",
            mounts=mounts, data={"nonce": state["nonce"], "source": source, "account": account, "mongo_uid": support["mongo_uid"], "bootstrap_owner": state["bootstrap_owner"]})
        result["support_images"] = support["images"]
        return result
    identity = _phase(operator, "identity", identity_phase)
    def artifacts_phase():
        mounts = _mounts(operator, ("native_assets", "semantic_assets")) + [(args.cache_root.absolute(), "/cache", True, "bind"), (args.embedding_cache_root.absolute(), "/embedding-cache", True, "bind")]
        return operator.job("import sys,json; sys.path.insert(0,'/opt/operator'); from guarded_operator.artifacts import prepare_linux; print(json.dumps(prepare_linux(operator_input)))",
            mounts=mounts, data={"cache": cache, "embedding_cache": embedding_cache, "embedding_catalog": catalog}, timeout=900)
    admitted_artifacts = _phase(operator, "artifacts", artifacts_phase)
    def role_probe_phase():
        result = {}
        for profile, uid, role in (("chat", 21028, "engine"), ("coding", 21027, "reviewer")):
            mounts = [(operator.volumes["native_assets"], "/app/local-ai", True, "volume")]
            if profile == "chat":
                mounts.append((operator.volumes["semantic_assets"], "/app/local-embeddings", True, "volume"))
            code = ("import os,json; from pathlib import Path; from dataclasses import replace\n"
                "class OperatorError(RuntimeError): pass\n" + inspect.getsource(artifacts.probe_linux_role)
                + "\nprint(json.dumps(probe_linux_role(operator_input)))")
            result[profile] = operator.job(code,
                mounts=mounts, image=images[role], user=f"{uid}:{uid}", timeout=180,
                data={"profile": profile, "pins": admitted_artifacts["models"][profile], "resident_policy": admitted_artifacts["resident_policy"]})
        return result
    _phase(operator, "native-role-probes", role_probe_phase, resumable=True)
    if args.phase == "prepare":
        return {"schema": SCHEMA, "phase": "artifacts-admitted", "qualified": False}
    def mongo_phase():
        operator.compose("up", "--detach", "--no-recreate", "mongo-0", "mongo-1", "mongo-2", timeout=90)
        def execute(service, source, timeout):
            return operator.compose("exec", "-T", service, *mongo.MONGOSH_COMMAND, data=source, timeout=timeout).decode()
        mongo.wait_authenticated_members(execute)
        replica_path = operator.root / "replica-set-identity.json"
        expected = _read_owned(replica_path)["replica_set_id"] if replica_path.exists() else None
        def observed(replica_id):
            if not replica_path.exists():
                _write_owned(replica_path, {"nonce": state["nonce"], "replica_set_id": replica_id})
        replica = mongo.initialize_replica(execute, expected_replica_set_id=expected, observe_created=observed)
        code = mongo.build_migration_job(identity["source_binding"], replica, install_nonce=state["nonce"])
        mounts = _mounts(operator, ("mongo_secrets",))
        mounts = [(source, target, True if target == "/run/mongo-secrets" else ro, kind) for source, target, ro, kind in mounts]
        receipt = operator.job(code, mounts=mounts, network=operator.project + "_guarded", timeout=180)
        return {"replica": replica.to_wire(), "migration": receipt}
    _phase(operator, "mongo", mongo_phase, resumable=True)
    if args.phase == "mongo":
        return {"schema": SCHEMA, "phase": "mongo-admitted", "qualified": False}
    _phase(operator, "roles", lambda: _job(operator, "from guarded_operator.roles import provision_roles; print(json.dumps(provision_roles(operator_input)))",
        keys=("reviewer_role", "engine_role", "backend_role"), data={"bootstrap_owner": state["bootstrap_owner"],
            "account": roles.account_input(read_bounded(private_path(args.account_file), maximum=8192)) if state["bootstrap_owner"] else None}))
    # Parse role manifests under their actual UIDs before any consumer starts.
    for role, uid in (("engine", 21028), ("backend", 21029)):
        keys = ((role + "_role", "/run/skeleton", True, "volume"),)
        mounts = [(operator.volumes[key], target, ro, kind) for key, target, ro, kind in keys]
        name = "GuardedEngineConfig" if role == "engine" else "GuardedBackendRoleConfig"
        operator.job("import json; from skeleton.app.guarded_stack import " + name + "; " + name + ".from_manifest('/run/skeleton/" + role + ".json'); print(json.dumps({'parsed':True}))",
            mounts=mounts, image=images[role], user=f"{uid}:{uid}", timeout=30)
    if args.phase == "roles":
        return {"schema": SCHEMA, "phase": "roles-admitted", "qualified": False}
    _phase(operator, "activate", lambda: _activate(operator, args.account_file), resumable=True)
    if args.phase == "activate":
        # A resumed phase can have a receipt from an earlier process.
        _wait_services(time.monotonic() + 30)
        _wait_frontend(time.monotonic() + 30)
        owner = _current_owner_observation(operator, args.account_file)
        return {"schema": SCHEMA, "phase": "activated-awaiting-product-exercise", **owner, "qualified": False}
    def verify_phase():
        # A historical phase receipt never substitutes for current health.
        _wait_services(time.monotonic() + 30)
        raw = compose.run([sys.executable, str(operator.root / "jobs/ai_chat_installed_smoke.py"),
            "--base-url", "http://127.0.0.1:8001", "--allow-loopback-http", "--token-file", str(operator.root / "acceptance-token.txt"), "--exercise"], timeout=240, env={**os.environ, "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost"})
        rows = [closed_json(line) for line in raw.splitlines() if line.strip()]
        if not rows or rows[-1].get("phase") != "completed" or rows[-1].get("persisted") is not True or rows[-1].get("replay_verified") is not True:
            raise OperatorError("real authenticated chat exercise did not complete with persistence/replay")
        status, final = _http("http://127.0.0.1:8001", "/api/health/guarded")
        if status != 200 or not health.source_ready(final) or final.get("ready") is not True:
            raise OperatorError("actual full guarded readiness was not retained after chat")
        return {"authenticated_chat": rows[-1], "current_full_guarded_ready": True, "full_stack_qualified": False,
            "remaining_acceptance": ["browser product journey", "review and memory/source mutation acceptance", "physical stop/restart and retrieval recovery",
                *([] if state["bootstrap_owner"] else ["explicit existing-owner editor/admin authorization before game build where required"]), "original game build and play"]}
    _phase(operator, "verify", verify_phase)
    _wait_services(time.monotonic() + 30)
    _wait_frontend(time.monotonic() + 30)
    owner = _current_owner_observation(operator, args.account_file)
    return {"schema": SCHEMA, "phase": "application-started-and-chat-exercised", "full_stack_qualified": False,
        "operator_root": str(operator.root), **owner,
        "game_build_authorization_observed": owner["bootstrap_owner_authenticated"],
        "remaining_acceptance": [*([] if owner["bootstrap_owner_authenticated"] else ["explicit existing-owner role authorization before game build where required"]),
            "browser, trained review, source/memory mutation, physical restart/retrieval recovery and original game build/play"]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", type=Path, default=ROOT)
    parser.add_argument("--source-ref", default="HEAD")
    parser.add_argument("--images-env", type=Path, required=True)
    parser.add_argument("--build-receipt", type=Path, required=True)
    parser.add_argument("--operator-root", type=Path, required=True)
    parser.add_argument("--cache-root", type=Path, required=True)
    parser.add_argument("--embedding-cache-root", type=Path, required=True)
    parser.add_argument("--download-embeddings", action="store_true", help="explicitly acquire the two catalog-pinned semantic artifacts into the selected cache")
    parser.add_argument("--bootstrap-owner", action="store_true", help="explicitly seed the chosen real account as admin through the existing auth owner in this fresh installation")
    parser.add_argument("--account-file", type=Path, required=True, help="private JSON with chosen real email/password; never argv values")
    parser.add_argument("--phase", choices=("inspect", "prepare", "mongo", "roles", "activate", "verify", "all"), default="inspect")
    args = parser.parse_args(argv)
    args.repository = args.repository.expanduser().absolute()
    args.operator_root = args.operator_root.expanduser().absolute()
    try:
        if sys.version_info[:2] != (3, 11):
            raise OperatorError("native host Python 3.11 required")
        with compose.local_session():
            result = install(args)
    except (OperatorError, mongo.MongoOperatorError) as error:
        print("Guarded local installation held: " + str(error), file=sys.stderr)
        return 2
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        print("Guarded local installation held; inspect private phase custody, exact committed inputs and native Linux Docker availability.", file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
