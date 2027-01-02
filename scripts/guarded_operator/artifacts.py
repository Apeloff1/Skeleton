"""Pinned cache verification and real Linux artifact admission jobs.

The existing provisioning, deployment, native-session and semantic owners do all
artifact interpretation. This operator only selects their reviewed guarded form.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict, replace
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import zipfile

from . import OperatorError, closed_json, write_new

MODEL_RECIPES = {
    "chat": {"filename": "Qwen3-0.6B-Q8_0.gguf", "bytes": 639446688, "sha256": "9465e63a22add5354d9bb4b99e90117043c7124007664907259bd16d043bb031"},
    "coding": {"filename": "qwen2.5-coder-1.5b-instruct-q4_k_m.gguf", "bytes": 1117320768, "sha256": "cc324af070c2ecbfd324a30884d2f951a7ff756aba85cb811a6ec436933bb046"},
    "runtime": {"filename": "llama-b11429-bin-ubuntu-x64.tar.gz", "bytes": 17693462, "sha256": "f6d25dde8f51133143d1453da4fd5f73b145127177612a283bf7995957af3392"},
}


GODOT_ARCHIVE = "Godot_v4.6-stable_linux.x86_64.zip"
GODOT_BINARY = "Godot_v4.6-stable_linux.x86_64"
GODOT_SHA512 = "0c1bc5e8dca8f892a9a5fd0628b742f399fbd520e5f0051ecac021c0aa4ea5a8f0d237c8ed6b767b2afda7f7a4b32001118f1b04a82e335a5e35b947a1217940"


def inspect_godot_cache(root):
    path = Path(root).absolute() / GODOT_ARCHIVE
    if path.resolve() != path or path.is_symlink():
        raise OperatorError("regular pinned Linux Godot archive required")
    with path.open("rb") as source:
        before = os.fstat(source.fileno())
        if not stat.S_ISREG(before.st_mode) or not 1 <= before.st_size <= 128 * 1024**2:
            raise OperatorError("bounded Linux Godot archive required")
        sha256, sha512 = hashlib.sha256(), hashlib.sha512()
        count = 0
        while block := source.read(1024 * 1024):
            count += len(block)
            if count > before.st_size:
                raise OperatorError("Linux Godot archive changed")
            sha256.update(block)
            sha512.update(block)
        after = os.fstat(source.fileno())
    identity = lambda info: (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    if sha512.hexdigest() != GODOT_SHA512 or count != before.st_size or identity(before) != identity(after) or identity(before) != identity(path.lstat()):
        raise OperatorError("Linux Godot archive differs from canonical Windows installer SHA512 pin")
    return {"filename": GODOT_ARCHIVE, "bytes": count, "sha512": GODOT_SHA512, "sha256": sha256.hexdigest()}


def provision_godot(cache_record):
    archive = Path("/cache") / cache_record["filename"]
    observed = inspect_godot_cache("/cache")
    if observed != cache_record:
        raise OperatorError("Linux Godot cache changed before publication")
    directory = Path("/app/local-ai/godot")
    directory.mkdir(mode=0o755)
    with zipfile.ZipFile(archive) as source:
        members = source.infolist()
        if len(members) != 1 or members[0].filename != GODOT_BINARY:
            raise OperatorError("only the exact pinned Linux Godot binary member is admitted")
        member = members[0]
        mode = member.external_attr >> 16
        if (member.is_dir() or stat.S_ISLNK(mode) or member.flag_bits & 1
                or not 1 <= member.file_size <= 256 * 1024**2):
            raise OperatorError("bounded regular Godot archive member required")
        binary = directory / GODOT_BINARY
        checksum, count = hashlib.sha256(), 0
        with source.open(member) as origin, binary.open("xb") as target:
            while block := origin.read(1024 * 1024):
                count += len(block)
                if count > member.file_size:
                    raise OperatorError("Godot member exceeds declared bound")
                checksum.update(block)
                target.write(block)
        if count != member.file_size:
            raise OperatorError("Godot member truncated")
    binary.chmod(0o555)
    directory.chmod(0o555)
    with tempfile.TemporaryDirectory(prefix="guarded-godot-version-") as temp:
        environment = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": temp,
            "XDG_DATA_HOME": temp + "/data", "XDG_CONFIG_HOME": temp + "/config", "XDG_CACHE_HOME": temp + "/cache"}
        result = subprocess.run([str(binary), "--headless", "--version"], env=environment,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20)
    version = result.stdout.decode("ascii", "strict").strip()
    if result.returncode or len(result.stdout) > 8192 or not version.startswith("4.6.stable"):
        raise OperatorError("actual Linux Godot core/version execution failed")
    return {"archive_sha512": GODOT_SHA512, "archive_sha256": observed["sha256"],
        "member_sha256": checksum.hexdigest(), "member_bytes": count, "actual_version": version,
        "binary": str(binary), "admission": "explicit-operator-selected-canonical-pinned-archive",
        "global_artifact_admission": False, "interactive_qualification": False}


def verify_file(path, recipe):
    path = Path(path).absolute()
    if path.is_symlink() or path.resolve() != path:
        raise OperatorError("linked cached artifact denied")
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    digest = hashlib.sha256()
    with os.fdopen(descriptor, "rb") as source:
        before = os.fstat(source.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_size != recipe["bytes"]:
            raise OperatorError("cached artifact exact size differs")
        count = 0
        while block := source.read(1024 * 1024):
            count += len(block)
            if count > recipe["bytes"]:
                raise OperatorError("cached artifact grew")
            digest.update(block)
        after = os.fstat(source.fileno())
    identity = lambda info: (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    if count != recipe["bytes"] or digest.hexdigest() != recipe["sha256"] or identity(before) != identity(after) or identity(before) != identity(path.lstat()):
        raise OperatorError("cached artifact changed or pin differs")
    return {"filename": path.name, "bytes": count, "sha256": digest.hexdigest()}


def inspect_cache(root, recipes=MODEL_RECIPES):
    root = Path(root).absolute()
    if root.resolve() != root or not root.is_dir():
        raise OperatorError("existing nonsymlink readonly cache directory required")
    files = list(root.iterdir())
    if len(files) > 128:
        raise OperatorError("bounded dedicated artifact cache required")
    result = {}
    for name, recipe in recipes.items():
        candidates = [path for path in files if path.is_file() and path.stat().st_size == recipe["bytes"]]
        if len(candidates) != 1:
            raise OperatorError("one exact-size pinned cache artifact per recipe required")
        result[name] = verify_file(candidates[0], recipe)
    return result


def embedding_manifest(catalog):
    if catalog.get("schema") != "skeleton.local-embedding-provisioning.v1" or catalog.get("profile") != "minilm-l6-v2-onnx-v1":
        raise OperatorError("canonical pinned semantic catalog required")
    artifacts = catalog["artifacts"]
    return {"schema": "skeleton.local-embedding-deployment.v1", "profile": catalog["profile"],
        "model_path": "/app/local-embeddings/model.onnx", "tokenizer_path": "/app/local-embeddings/tokenizer.json",
        "model_sha256": artifacts["model"]["sha256"], "tokenizer_sha256": artifacts["tokenizer"]["sha256"]}


def normalize_deployment(original, profile):
    """Closed reviewed RAW deployment, then load through the canonical parser."""
    if profile not in {"chat", "coding"}:
        raise OperatorError("known guarded model profile required")
    value = json.loads(json.dumps(original))
    value["model_id"] = "jeeves" if profile == "chat" else "jeeves-reviewer"
    config = value["config"]
    config.update(context_size=4096, threads=2, batch_size=512, gpu_layers=0,
                  timeout_seconds=120, temperature=0.0, extra_args=[], output_framing="raw",
                  runtime_scratch_bytes=512 * 1024**2, kv_bytes_per_token=229376 if profile == "chat" else 57344)
    return value


def prepare_linux(input_data):
    """Run only in the admitted engine image, with readonly host caches."""
    spec = importlib.util.spec_from_file_location("canonical_provision_local_ai", "/opt/operator/provision_local_ai.py")
    provisioner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(provisioner)
    # Recipes must remain identical to the committed canonical acquisition owner.
    for key, canonical in (("chat", provisioner.MODEL), ("coding", provisioner.CODING_MODEL), ("runtime", provisioner.RUNTIME)):
        if any(canonical[field] != MODEL_RECIPES[key][field] for field in ("filename", "bytes", "sha256")):
            raise OperatorError("canonical acquisition recipe drift")
    native = Path("/app/local-ai")
    semantic = Path("/app/local-embeddings")
    for directory in (native, semantic):
        if any(directory.iterdir()):
            raise OperatorError("fresh empty artifact volume required; partial output needs operator audit")
        directory.chmod(0o755)
    cache = input_data["cache"]
    prepared = {}
    for profile in ("chat", "coding"):
        args = argparse.Namespace(output=native / profile, target=provisioner.TARGET, prepare_for_container=False,
            download=False, model=Path("/cache") / cache[profile]["filename"],
            runtime_archive=Path("/cache") / cache["runtime"]["filename"] if profile == "chat" else None,
            runtime_from=native / "chat" if profile == "coding" else None,
            threads=2, context_size=4096, profile=profile, include_server=True)
        prepared[profile] = provisioner.provision(args)
    from skeleton.ai.runtime.inference.deployment import LocalModelDeployment
    from skeleton.ai.runtime.inference.llama_cpp import LlamaCppModel
    from skeleton.ai.runtime.inference.resident_gguf_batch import ResidentBatchPolicy, ResidentGGUFBatch
    from skeleton.ai.runtime.inference.resident_guarded_gguf import ResidentGuardedGGUF
    from skeleton.app.guarded_stack import _cpu_native_environment
    policy = ResidentBatchPolicy(1, 4096, 0, 3 * 1024**3, cpu_only=True, timeout_seconds=30, max_session_seconds=600)
    resident = asdict(policy)
    resident.pop("tuning")
    observation = {"schema": "skeleton.guarded-operator-artifacts.v1", "resident_policy": resident, "models": {}}
    for profile, renderer in (("chat", "qwen3-completion-chat"), ("coding", "llama-completion-chat")):
        original = closed_json((native / profile / "deployment.json").read_bytes())
        normalized = normalize_deployment(original, profile)
        path = native / profile / "guarded-deployment.json"
        write_new(path, normalized)
        path.chmod(0o444)
        checksum = hashlib.sha256(path.read_bytes()).hexdigest()
        deployment = LocalModelDeployment.load(path, expected_sha256=checksum)
        model = LlamaCppModel(replace(deployment.llama_cpp_config(rehash_artifacts_each_run=True), environment=_cpu_native_environment(deployment.threads)))
        server = native / profile / "runtime/llama-server"
        libraries = {name: digest for name, digest in original["runtime_libraries"].items()}
        with ResidentGGUFBatch(model, server, provisioner.SERVER_SHA256, policy, runtime_libraries=tuple(sorted(libraries.items()))) as session:
            backend = ResidentGuardedGGUF(session, rendering_profile=renderer)
            pins = {kind + "_digest": getattr(backend, kind + "_digest") for kind in ("model", "runtime", "tokenizer")}
            # Readiness uses independently observed actual native sessions. The
            # qualification child is closed before any service is launched.
            backend.execution_session_custody()
        observation["models"][profile] = {**pins, "deployment_manifest": str(path), "deployment_manifest_sha256": checksum,
            "server_path": str(server), "server_sha256": provisioner.SERVER_SHA256, "runtime_libraries": libraries,
            "rendering_profile": renderer, "native_session_admitted_and_drained": True, "admission_uid": os.geteuid()}
    catalog = input_data["embedding_catalog"]
    for kind, filename in (("model", "model.onnx"), ("tokenizer", "tokenizer.json")):
        provisioner._copy_pinned(Path("/embedding-cache") / input_data["embedding_cache"][kind]["filename"], semantic / filename, catalog["artifacts"][kind])
        (semantic / filename).chmod(0o444)
    manifest = embedding_manifest(catalog)
    write_new(semantic / "deployment.json", manifest)
    (semantic / "deployment.json").chmod(0o444)
    from skeleton.memory.local_embeddings import PinnedLocalEmbeddings
    embedding = PinnedLocalEmbeddings.from_manifest(semantic / "deployment.json")
    try:
        vectors = embedding.embed(["A small original game uses a player and a moving obstacle.", "A player avoids the moving obstacle in a small original game."])
        observation["embedding"] = {"identity": embedding.identity(), "executed_texts": embedding.health()["executed_texts"],
            "dimension": len(vectors[0]), "semantic_quality_certified": False}
    finally:
        embedding.close()
    observation["godot"] = provision_godot(input_data["cache"]["godot"])
    # The backend mounts the public compiler from this volume, but cannot
    # traverse either inference role's model/runtime directory.
    for profile, uid in (("chat", 21028), ("coding", 21027)):
        directory = native / profile
        os.chown(directory, uid, uid)
        directory.chmod(0o700)
    observation["model_directory_uids"] = {"chat": 21028, "coding": 21027}
    write_new(Path("/run/operator/artifact-observation.json"), observation)
    return observation


def probe_linux_role(input_data):
    """Observe real native/semantic execution under the exact consumer UID."""
    from skeleton.ai.runtime.inference.deployment import LocalModelDeployment
    from skeleton.ai.runtime.inference.llama_cpp import LlamaCppModel
    from skeleton.ai.runtime.inference.resident_gguf_batch import ResidentBatchPolicy, ResidentGGUFBatch
    from skeleton.ai.runtime.inference.resident_guarded_gguf import ResidentGuardedGGUF
    from skeleton.app.guarded_stack import _cpu_native_environment
    profile = input_data["profile"]
    expected_uid = {"chat": 21028, "coding": 21027}.get(profile)
    if expected_uid is None or os.geteuid() != expected_uid:
        raise OperatorError("actual admitted consumer UID required")
    pins = input_data["pins"]
    deployment = LocalModelDeployment.load(pins["deployment_manifest"], expected_sha256=pins["deployment_manifest_sha256"])
    model = LlamaCppModel(replace(deployment.llama_cpp_config(rehash_artifacts_each_run=True), environment=_cpu_native_environment(deployment.threads)))
    policy = ResidentBatchPolicy(**input_data["resident_policy"])
    with ResidentGGUFBatch(model, Path(pins["server_path"]), pins["server_sha256"], policy,
                          runtime_libraries=tuple(sorted(pins["runtime_libraries"].items()))) as session:
        backend = ResidentGuardedGGUF(session, rendering_profile=pins["rendering_profile"])
        for kind in ("model", "runtime", "tokenizer"):
            if getattr(backend, kind + "_digest") != pins[kind + "_digest"]:
                raise OperatorError("native pin changed across actual consumer UID admission")
        backend.execution_session_custody()
    result = {"profile": profile, "actual_uid": os.geteuid(), "native_pins_reobserved": True, "native_child_drained": True}
    if profile == "chat":
        from skeleton.memory.local_embeddings import PinnedLocalEmbeddings
        provider = PinnedLocalEmbeddings.from_manifest("/app/local-embeddings/deployment.json")
        try:
            provider.embed(["A real engine UID executes the pinned local semantic model."])
            result["embedding_texts_executed"] = provider.health()["executed_texts"]
        finally:
            provider.close()
    return result
