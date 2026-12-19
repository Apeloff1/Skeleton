"""Native Docker CLI orchestration and exact labelled resource custody."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
import uuid

from . import OperatorError, closed_json, read_bounded

LABEL = "io.skeleton.guarded.install"
SOURCE_LABEL = "io.skeleton.guarded.source"
ROLES = ("engine", "reviewer", "backend", "frontend")
UIDS = {"engine": 21028, "reviewer": 21027, "backend": 21029, "frontend": 10001}
SERVICES = ("mongo-0", "mongo-1", "mongo-2", "local-reviewer", "skeleton", "backend", "chroma", "frontend")
VOLUMES = ("operator_state", "native_assets", "semantic_assets", "mongo_secrets", "reviewer_role", "engine_role", "backend_role",
           "mongo_0_data", "mongo_0_config", "mongo_1_data", "mongo_1_config", "mongo_2_data", "mongo_2_config",
           "engine_data", "backend_data", "chroma_data")
MONGO_IMAGE = "mongo:7.0.41@sha256:b096b4cb9269f3ebcf363be63f1c50920f786879d03a1890347a3bf33f1f0df0"
CHROMA_IMAGE = "chromadb/chroma:latest@sha256:1e0b73a187a28757c572acba508c46f48c9e8b0acaf5c20e6d95cdedce1acdf6"
IMAGE_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_LOCAL_ENDPOINT = ContextVar("guarded_operator_endpoint", default=None)


def run(command, *, data=None, timeout=30, cwd=None, maximum=1048576, env=None):
    """Bound time/output and suppress raw tool failures, which may echo secrets."""
    if type(timeout) not in (int, float) or not 0 < timeout <= 7200:
        raise OperatorError("bounded local command deadline required")
    endpoint = _LOCAL_ENDPOINT.get()
    if endpoint is not None and command[0] == "docker":
        # The active Docker Desktop context can change while the operation
        # runs. Keep every child on the originally admitted socket. A context
        # variable takes precedence over DOCKER_HOST in Docker's CLI.
        env = dict(os.environ if env is None else env)
        env.pop("DOCKER_CONTEXT", None)
        env["DOCKER_HOST"] = endpoint
    with tempfile.TemporaryFile() as source, tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
        if data is not None:
            source.write(data.encode() if type(data) is str else data)
        source.seek(0)
        process = subprocess.Popen(command, stdin=source, stdout=output, stderr=errors, cwd=cwd, env=env)
        deadline = time.monotonic() + timeout
        try:
            while process.poll() is None:
                if time.monotonic() >= deadline or output.tell() > maximum or errors.tell() > maximum:
                    raise OperatorError("local command exceeded deadline or output bound")
                time.sleep(0.1)
            if process.returncode or output.tell() > maximum or errors.tell() > maximum:
                raise OperatorError("required local command failed; private state retained for inspection")
            output.seek(0)
            return output.read(maximum + 1)
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)


def json_run(command, **kwargs):
    try:
        return json.loads(run(command, **kwargs))
    except (ValueError, UnicodeError):
        raise OperatorError("local command observation was not JSON") from None


def _local_endpoint():
    # Inspect the effective context without contacting the engine. Never
    # substitute an inherited DOCKER_HOST for the selected context's address.
    contexts = json_run(["docker", "context", "inspect"])
    if type(contexts) is not list or len(contexts) != 1 or type(contexts[0]) is not dict:
        raise OperatorError("unambiguous local Docker context required")
    targets = contexts[0].get("Endpoints")
    target = targets.get("docker") if type(targets) is dict else None
    endpoint = target.get("Host") if type(target) is dict else None
    if type(endpoint) is not str or not re.fullmatch(
            r"unix:///[^/\x00\r\n][^\x00\r\n]*|npipe:////\./pipe/[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", endpoint):
        raise OperatorError("local native Docker socket or Windows named pipe required")
    return endpoint


@contextmanager
def local_session():
    token = _LOCAL_ENDPOINT.set(_local_endpoint())
    try:
        yield
    finally:
        _LOCAL_ENDPOINT.reset(token)


def inspect_daemon():
    if _LOCAL_ENDPOINT.get() is None:
        _local_endpoint()
    daemon = json_run(["docker", "info", "--format", "{{json .}}"])
    if type(daemon) is not dict or daemon.get("OSType") != "linux" or daemon.get("Architecture") not in {"x86_64", "amd64"}:
        raise OperatorError("connected Linux amd64 Docker engine required")
    version = json_run(["docker", "compose", "version", "--format", "json"])
    number = version.get("version") if type(version) is dict else None
    matched = re.fullmatch(r"v?([0-9]{1,2})\.[0-9]{1,3}\.[0-9]{1,3}(?:[-+][A-Za-z0-9_.-]{1,64})?", number or "") if type(number) is str else None
    if matched is None or int(matched.group(1)) < 2:
        raise OperatorError("Docker Compose v2-compatible native CLI required")
    return {"os": "linux", "architecture": "amd64", "server_version": daemon.get("ServerVersion"), "compose_version": version["version"]}


def inspect_image(reference):
    # Docker's content store records digest pulls as repository@digest, without
    # retaining the advisory tag. Inspect that same pinned content identity.
    lookup = reference
    if reference in {MONGO_IMAGE, CHROMA_IMAGE}:
        repository, digest = reference.rsplit("@", 1)
        prefix, separator, leaf = repository.rpartition("/")
        lookup = prefix + separator + leaf.split(":", 1)[0] + "@" + digest
    values = json_run(["docker", "image", "inspect", lookup])
    if type(values) is not list or len(values) != 1:
        raise OperatorError("unambiguous actual local image observation required")
    value = values[0]
    if value.get("Os") != "linux" or value.get("Architecture") != "amd64" or not IMAGE_RE.fullmatch(value.get("Id", "")):
        raise OperatorError("actual Linux amd64 immutable image required")
    if lookup != reference and lookup not in value.get("RepoDigests", []):
        raise OperatorError("actual support image repository digest differs from the pinned input")
    return value


def validate_build(repository, source_ref, images_env, build_receipt):
    from scripts.build_guarded_images import ImageBuildError, source_identity
    try:
        identity = source_identity(repository, source_ref)
    except ImageBuildError:
        raise OperatorError("committed application source could not be verified") from None
    receipt = closed_json(read_bounded(build_receipt))
    if (receipt.get("schema") != "skeleton.guarded-role-image-build.v1" or receipt.get("phase") != "built-and-import-probed"
            or receipt.get("source") != identity or receipt.get("platform") != "linux/amd64"
            or set(receipt.get("selected_roles", [])) != set(ROLES) or set(receipt.get("images", {})) != set(ROLES)):
        raise OperatorError("exact committed four-role image build receipt required")
    raw = read_bounded(images_env, maximum=4096)
    if len(raw) > 4096:
        raise OperatorError("bounded public image env required")
    try:
        lines = [line.split("=", 1) for line in raw.decode("ascii").splitlines() if line]
        observed = dict(lines)
    except (ValueError, UnicodeError):
        raise OperatorError("closed public image env required") from None
    expected = {"SKL_GUARDED_" + role.upper() + "_IMAGE": receipt["images"][role]["local_image_id"] for role in ROLES}
    if len(lines) != 4 or observed != expected:
        raise OperatorError("public image env differs from exact build receipt")
    for role in ROLES:
        image = receipt["images"][role]
        probe = image.get("probe", {})
        if not IMAGE_RE.fullmatch(image["local_image_id"]) or probe.get("uid") != UIDS[role] or probe.get("owned_probe_retired") is not True:
            raise OperatorError("actual drained role import probe required")
        actual = inspect_image(image["local_image_id"])
        if actual.get("Id") != image["local_image_id"] or (actual.get("Config", {}).get("User") != image.get("configured_user")
                or role != "frontend" and actual.get("Config", {}).get("User") != f"{UIDS[role]}:{UIDS[role]}"):
            raise OperatorError("actual image role identity differs from build receipt")
    return identity, {role: receipt["images"][role]["local_image_id"] for role in ROLES}


def volume_names(nonce):
    if type(nonce) is not str or not re.fullmatch(r"[0-9a-f]{32}", nonce):
        raise OperatorError("private exact installation nonce required")
    return {key: "skeleton-guarded-" + nonce + "-" + key.replace("_", "-") for key in VOLUMES}


def override_model(nonce, commit, volumes):
    labels = {LABEL: nonce, SOURCE_LABEL: commit}
    return {"services": {name: {"labels": labels, **({"volumes": [
        {"type": "volume", "source": "native_assets", "target": "/app/local-ai", "read_only": True},
        *([{ "type": "volume", "source": "semantic_assets", "target": "/app/local-embeddings", "read_only": True}] if name == "skeleton" else [])]}
        if name in {"local-reviewer", "skeleton"} else {})} for name in SERVICES},
        "volumes": {key: {"external": True, "name": volumes[key]} for key in ("native_assets", "semantic_assets")},
        "networks": {key: {"labels": labels} for key in ("guarded", "product_egress")}}


class DockerOperator:
    def __init__(self, repository, root, state):
        self.repository, self.root, self.state = Path(repository), Path(root), state
        self.nonce = state["nonce"]
        self.project = "skeleton-guarded-" + self.nonce[:16]
        self.volumes = state["volumes"]
        if self.volumes != volume_names(self.nonce):
            raise OperatorError("private volume custody differs")

    def compose(self, *arguments, data=None, timeout=60):
        # Keep all three inputs in every invocation, including exec/ps/stop.
        command = ["docker", "compose", "--project-name", self.project,
            "--env-file", str(self.root / "guarded-images.env"), "--env-file", str(self.root / "operator.env"),
            "-f", str(self.repository / "docker-compose.guarded.yml"), "-f", str(self.root / "operator.compose.json"),
            "--profile", "full-guarded-local", *arguments]
        # Shell variables have higher priority than both --env-file inputs.
        # A previous development session must never redirect a role, data
        # volume or loopback port, load other profiles, or delete orphans.
        env = {key: value for key, value in os.environ.items()
               if not key.upper().startswith(("SKL_GUARDED_", "COMPOSE_"))
               and key.upper() not in {"BACKEND_PORT", "SKELETON_PORT", "FRONTEND_PORT"}}
        env["COMPOSE_REMOVE_ORPHANS"] = "0"
        return run(command, data=data, timeout=timeout, cwd=self.repository, env=env)

    def verify_custody(self):
        for key, name in self.volumes.items():
            observed = json_run(["docker", "volume", "inspect", name])[0]
            labels = observed.get("Labels") or {}
            if labels.get(LABEL) != self.nonce or labels.get(SOURCE_LABEL) != self.state["source"]["commit"] or labels.get("io.skeleton.guarded.volume") != key:
                raise OperatorError("foreign or changed external volume denied")
        ids = run(["docker", "container", "ls", "--all", "--quiet", "--no-trunc", "--filter", "label=com.docker.compose.project=" + self.project]).decode().split()
        for identifier in ids:
            value = json_run(["docker", "container", "inspect", identifier])[0]
            labels = value.get("Config", {}).get("Labels") or {}
            service = labels.get("com.docker.compose.service")
            if labels.get(LABEL) != self.nonce or labels.get(SOURCE_LABEL) != self.state["source"]["commit"] or service not in SERVICES:
                raise OperatorError("foreign or changed project container denied")
            role = {"skeleton": "engine", "local-reviewer": "reviewer", "backend": "backend", "frontend": "frontend"}.get(service)
            if role is not None:
                if value.get("Image") != self.state["images"][role] or value.get("Config", {}).get("User") != f"{UIDS[role]}:{UIDS[role]}":
                    raise OperatorError("resumed consumer image or UID differs")
            expected_mounts = ({"/data/db": service.replace("-", "_") + "_data", "/data/configdb": service.replace("-", "_") + "_config", "/run/mongo-secrets": "mongo_secrets"}
                if service.startswith("mongo-") else
                {"/run/skeleton": "reviewer_role", "/app/local-ai": "native_assets"} if service == "local-reviewer" else
                {"/run/skeleton": "engine_role", "/app/data": "engine_data", "/app/local-ai": "native_assets", "/app/local-embeddings": "semantic_assets"} if service == "skeleton" else
                {"/run/skeleton": "backend_role", "/app/data": "backend_data", "/app/local-ai": "native_assets"} if service == "backend" else
                {"/data": "chroma_data"} if service == "chroma" else {})
            actual_mounts = {item.get("Destination"): item for item in value.get("Mounts", [])}
            for target, key in expected_mounts.items():
                mount = actual_mounts.get(target, {})
                if mount.get("Type") != "volume" or mount.get("Name") != self.volumes[key]:
                    raise OperatorError("resumed role/data volume differs")
                if target in {"/run/skeleton", "/run/mongo-secrets", "/app/local-ai", "/app/local-embeddings"} and mount.get("RW") is not False:
                    raise OperatorError("resumed immutable role/artifact mount is writable")
            if any(item.get("Type") == "bind" or item.get("Type") == "volume" and item.get("Destination") not in expected_mounts
                   for item in value.get("Mounts", [])):
                raise OperatorError("unadmitted mount or operator authority in consumer role")
        networks = run(["docker", "network", "ls", "--quiet", "--no-trunc", "--filter", "label=com.docker.compose.project=" + self.project]).decode().split()
        for identifier in networks:
            value = json_run(["docker", "network", "inspect", identifier])[0]
            labels = value.get("Labels") or {}
            if (labels.get(LABEL) != self.nonce or labels.get(SOURCE_LABEL) != self.state["source"]["commit"]
                    or labels.get("com.docker.compose.network") not in {"guarded", "product_egress"}
                    or value.get("Name") != self.project + "_" + labels.get("com.docker.compose.network", "")
                    or value.get("Internal") != (labels.get("com.docker.compose.network") == "guarded")
                    or set(value.get("Containers") or {}) - set(ids)):
                raise OperatorError("foreign or changed project network denied")
        return {"volumes_verified": len(self.volumes), "project_containers_verified": len(ids), "project_networks_verified": len(networks)}

    def create_volumes(self):
        existing = set(run(["docker", "volume", "ls", "--quiet"]).decode().split())
        for key, name in self.volumes.items():
            if name not in existing:
                run(["docker", "volume", "create", "--label", LABEL + "=" + self.nonce,
                    "--label", SOURCE_LABEL + "=" + self.state["source"]["commit"],
                    "--label", "io.skeleton.guarded.volume=" + key, name])
        return self.verify_custody()

    def job(self, code, *, mounts, image=None, network="none", user="0:0", timeout=180, data=None, memory="4g"):
        """A known labelled one-off operator job; never a consumer socket mount."""
        token = uuid.uuid4().hex
        name = "skeleton-guarded-operator-" + token
        command = ["docker", "run", "--interactive", "--rm", "--name", name, "--label", LABEL + "=" + self.nonce,
            "--label", "io.skeleton.guarded.job=" + token, "--network", network, "--read-only",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true", "--user", user,
            "--memory", memory, "--cpus", "2", "--pids-limit", "128", "--stop-timeout", "10",
            "--tmpfs", "/tmp:rw,nosuid,nodev,size=128m,mode=1777"]
        if user == "0:0":
            command += ["--cap-add", "CHOWN", "--cap-add", "FOWNER", "--cap-add", "DAC_OVERRIDE"]
        for source, target, readonly, kind in mounts:
            if "," in str(source) or "," in target or target == "/var/run/docker.sock":
                raise OperatorError("unsafe operator mount denied")
            command += ["--mount", f"type={kind},source={source},target={target}" + (",readonly" if readonly else "")]
        # Job source and private input arrive on stdin. Only known source is
        # executed; no credentials appear in argv or container configuration.
        payload = json.dumps({"code": code, "input": data}, separators=(",", ":")).encode()
        bootstrap = ("import json,sys\ntry:\n p=json.load(sys.stdin); globals()['operator_input']=p['input']; "
            "exec(compile(p['code'],'<known-guarded-operator>','exec'))\n"
            "except Exception:\n print('Known guarded operator job held; private custody retained.',file=sys.stderr); sys.exit(2)\n")
        command += ["--entrypoint", "python", image or self.state["images"]["engine"], "-c", bootstrap]
        try:
            return closed_json(run(command, data=payload, timeout=timeout))
        finally:
            found = run(["docker", "container", "ls", "--all", "--quiet", "--no-trunc", "--filter", "name=^/" + name + "$",
                "--filter", "label=" + LABEL + "=" + self.nonce, "--filter", "label=io.skeleton.guarded.job=" + token]).decode().strip()
            if found:
                if not re.fullmatch(r"[0-9a-f]{64}", found):
                    raise OperatorError("ambiguous operator job custody")
                run(["docker", "container", "rm", "--force", found], timeout=30)
                if run(["docker", "container", "ls", "--all", "--quiet", "--filter", "id=" + found]).strip():
                    raise OperatorError("operator job physical retirement unproven")
