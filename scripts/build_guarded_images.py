#!/usr/bin/env python3
"""Build known guarded role images from one committed public source tree.

Outputs are local immutable Docker image IDs and build/import observations.
This command never initializes Mongo, acquires models, provisions private role
keys, starts product services, pushes images or certifies an installation.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = "skeleton.guarded-role-image-build.v1"
ROLES = ("engine", "reviewer", "backend", "frontend")
UIDS = {"engine": 21028, "reviewer": 21027, "backend": 21029, "frontend": 10001}
IMAGE_VARIABLES = {role: "SKL_GUARDED_" + role.upper() + "_IMAGE" for role in ROLES}
_HEX = re.compile(r"^[0-9a-f]{40}$")
_IMAGE = re.compile(r"^sha256:[0-9a-f]{64}$")
_CONTEXT_PATHS = ("Dockerfile.guarded", "Dockerfile.guarded.dockerignore", "pyproject.toml", "README.md",
                  "skeleton", "backend", "machine", "docs/AI_APP_CONSTRUCTION_MANUAL.md",
                  "scripts/check_jeeves_training_modules.py")
_SECRET_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".crt", ".cer", ".gguf", ".onnx",
                    ".safetensors", ".pt", ".pth", ".sqlite", ".sqlite3", ".db")
_ARCHIVE_TAIL_BYTES = 1024 * 1024
_ARCHIVE_EXIT_SECONDS = 15


class ImageBuildError(RuntimeError):
    """A build observation was absent or failed; no activation follows."""


def _json_command(command, *, cwd=ROOT, timeout=30):
    raw = _output_command(command, cwd=cwd, timeout=timeout)
    try:
        return json.loads(raw)
    except (ValueError, UnicodeError):
        raise ImageBuildError("local tool returned invalid JSON") from None


def _output_command(command, *, cwd=ROOT, timeout=30):
    result = subprocess.run(command, cwd=cwd, check=False, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, timeout=timeout)
    if result.returncode or len(result.stdout) > 1024**2:
        raise ImageBuildError("required local tool observation failed")
    return result.stdout


def source_identity(repository, reference):
    if type(reference) is not str or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_./-]{0,254}", reference):
        raise ImageBuildError("bounded Git source reference required")
    def resolve(value):
        result = subprocess.run(["git", "rev-parse", "--verify", "--end-of-options", value],
            cwd=repository, check=False, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)
        value = result.stdout.decode("ascii", "strict").strip()
        if result.returncode or not _HEX.fullmatch(value):
            raise ImageBuildError("committed Git source identity unavailable")
        return value
    commit = resolve(reference + "^{commit}")
    return {"commit": commit, "tree": resolve(commit + "^{tree}")}


def public_member(name):
    """Filter Git archives before Docker sees them; no host extraction needed."""
    path = PurePosixPath(name)
    if (path.is_absolute() or "\\" in name or any(part in {"", ".", ".."} or ":" in part for part in name.split("/"))
            or any(ord(char) < 32 for char in name)):
        raise ImageBuildError("unsafe committed build-context path")
    if any(part in {".git", ".runtime", "__pycache__", "node_modules", ".expo", ".venv"} for part in path.parts):
        return False
    leaf = path.name.lower()
    if (leaf == ".env" or leaf.startswith(".env.")
            or leaf.endswith(".json") and leaf.startswith(("credentials", "service-account"))
            or leaf.endswith(_SECRET_SUFFIXES + (".pyc", ".log", ".tmp"))):
        return False
    return not any(name == prefix or name.startswith(prefix + "/")
                   for prefix in ("backend/data", "backend/artifacts", "backend/artifacts_media", "frontend/dist", "frontend/web-build"))


def _retire_archive_process(process):
    """Retire only the retained Git child, including a failed termination."""
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=10)


def _drain_archive_tail(process, stream):
    """Consume bounded tar padding before waiting on a possibly full pipe.

    Read through tarfile's stream so already buffered bytes are checked too.
    Git can still be writing zero padding after tarfile sees its end marker;
    waiting before draining deadlocks on Windows' smaller anonymous pipes.
    """
    failures = []

    def drain():
        try:
            total = 0
            while True:
                block = stream.read(min(65536, _ARCHIVE_TAIL_BYTES - total + 1))
                if not block:
                    return
                total += len(block)
                if total > _ARCHIVE_TAIL_BYTES or block.strip(b"\0"):
                    raise ImageBuildError("committed source archive has invalid trailing padding")
        except BaseException as error:
            failures.append(error)

    reader = threading.Thread(target=drain, name="guarded-git-archive-tail")
    reader.start()
    deadline = time.monotonic() + _ARCHIVE_EXIT_SECONDS
    try:
        reader.join(timeout=max(0, deadline - time.monotonic()))
        if reader.is_alive():
            raise ImageBuildError("committed source archive padding drain exceeded deadline")
        if failures:
            raise ImageBuildError("committed source archive padding drain failed") from failures[0]
        remaining = deadline - time.monotonic()
        if remaining <= 0 or process.wait(timeout=remaining):
            raise ImageBuildError("committed public source archive failed")
    except subprocess.TimeoutExpired:
        raise ImageBuildError("committed source archive exit exceeded deadline") from None
    finally:
        try:
            _retire_archive_process(process)
        finally:
            reader.join(timeout=10)
            if reader.is_alive():
                raise ImageBuildError("committed source archive reader retirement unproven")


def archive_context(repository, commit, target, *, frontend=False):
    paths = ("frontend",) if frontend else _CONTEXT_PATHS
    count = total = 0
    names = set()
    with tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(["git", "archive", "--format=tar", commit, "--", *paths],
                                   cwd=repository, stdout=subprocess.PIPE, stderr=errors)
        try:
            with tarfile.open(fileobj=process.stdout, mode="r|") as source, tarfile.open(target, "w") as output:
                for member in source:
                    if member.isdir():
                        continue
                    if not member.isfile():
                        raise ImageBuildError("linked or nonregular committed build input denied")
                    if not public_member(member.name):
                        continue
                    name = member.name.removeprefix("frontend/") if frontend else member.name
                    if name in names:
                        raise ImageBuildError("duplicate committed build input denied")
                    names.add(name)
                    count += 1
                    total += member.size
                    if count > 120000 or total > 2 * 1024**3 or member.size > 128 * 1024**2:
                        raise ImageBuildError("committed public build context exceeds bound")
                    # A tar context preserves Linux case-sensitive filenames
                    # when the command runs on a Windows NTFS checkout.
                    entry = tarfile.TarInfo(name)
                    entry.size = member.size
                    entry.mode = 0o755 if member.mode & 0o111 else 0o644
                    output.addfile(entry, source.extractfile(member))
                _drain_archive_tail(process, source.fileobj)
        finally:
            try:
                _retire_archive_process(process)
            finally:
                process.stdout.close()
    required = {"Dockerfile", "package.json", "yarn.lock", "nginx.conf"} if frontend else {
        "Dockerfile.guarded", "Dockerfile.guarded.dockerignore", "pyproject.toml", "backend/requirements.txt",
        "backend/pyproject.toml", "machine/ai_app_construction.json", "skeleton/app/guarded_stack.py"}
    if not required <= names:
        raise ImageBuildError("selected commit lacks required guarded build inputs")
    with target.open("rb") as stream:
        checksum = hashlib.file_digest(stream, "sha256").hexdigest()
    return {"sha256": checksum, "files": count, "source_bytes": total}


def build_command(role, identity, iid_path, platform):
    if role not in ROLES or platform not in {"linux/amd64", "linux/arm64"}:
        raise ImageBuildError("known Linux guarded build target required")
    return ["docker", "build", "--pull", "--platform", platform,
            "--file", "Dockerfile" if role == "frontend" else "Dockerfile.guarded",
            "--target", "production" if role == "frontend" else role,
            "--iidfile", str(iid_path), "--tag", "skeleton-guarded-" + role + ":" + identity["commit"][:12], "-"]


def run_build(command, context, log, *, timeout):
    if os.name == "nt":
        if __package__:
            from .guarded_operator.process import ProcessCustodyError, run_windows_build
        else:
            from guarded_operator.process import ProcessCustodyError, run_windows_build
        try:
            return run_windows_build(command, context, log, timeout=timeout,
                environment={**os.environ, "DOCKER_BUILDKIT": "1"})
        except ProcessCustodyError as failure:
            raise ImageBuildError(str(failure)) from None
    with context.open("rb") as source, log.open("xb") as output:
        process = subprocess.Popen(command, stdin=source, stdout=output, stderr=subprocess.STDOUT,
                                   env={**os.environ, "DOCKER_BUILDKIT": "1"})
        deadline = time.monotonic() + timeout
        try:
            while process.poll() is None:
                if time.monotonic() >= deadline or os.fstat(output.fileno()).st_size > 16 * 1024**2:
                    raise ImageBuildError("role build exceeded its deadline or log bound")
                time.sleep(0.2)
            if process.returncode:
                raise ImageBuildError("role image build failed; inspect the private build log")
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=10)


def probe_command(role, image, *, nonce=None, cidfile=None):
    uid = UIDS[role]
    prefix = ["docker", "run", "--rm", "--network", "none", "--read-only", "--cap-drop", "ALL",
              "--security-opt", "no-new-privileges:true", "--user", f"{uid}:{uid}",
              "--memory", "1g", "--cpus", "1", "--pids-limit", "64", "--stop-timeout", "5",
              "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=32m,mode=1777"]
    if nonce is not None:
        if type(nonce) is not str or not re.fullmatch(r"[0-9a-f]{32}", nonce) or cidfile is None:
            raise ImageBuildError("unique owned probe custody required")
        prefix += ["--name", "skeleton-guarded-probe-" + nonce,
                   "--label", "io.skeleton.build-probe=" + nonce, "--cidfile", str(cidfile)]
    if role == "frontend":
        return prefix + ["--tmpfs", "/var/cache/nginx:rw,noexec,nosuid,nodev,size=16m,uid=10001,gid=10001",
            "--tmpfs", "/var/run:rw,noexec,nosuid,nodev,size=4m,uid=10001,gid=10001",
            "--add-host", "backend:127.0.0.1", "--add-host", "skeleton:127.0.0.1",
            "--entrypoint", "/bin/sh", image, "-ec",
            "test \"$(id -u)\" = 10001; /docker-entrypoint.sh nginx -t >&2; printf '{\"uid\":10001,\"nginx_configuration_valid\":true}\\n'"]
    packages = ["httpx", "regex"] if role == "backend" else ["onnxruntime", "tokenizers", "httpx", "regex"]
    imports = "import services.guarded_bootstrap, httpx, regex" if role == "backend" else "import onnxruntime, tokenizers, httpx, regex"
    code = ("import os,sys,json,importlib.metadata as m; "
            "from skeleton.app.guarded_stack import GuardedEngineConfig; " + imports + "; "
            f"assert os.getuid()=={uid} and sys.version_info[:2]==(3,11); "
            f"v={{p:m.version(p) for p in {packages!r}}}; "
            "from skeleton.memory.chroma_http import CHROMA_CLIENT_VERSION; "
            "assert v['httpx']==CHROMA_CLIENT_VERSION=='0.29.0' and v['regex']=='2026.11.25'; "
            "assert not {'orjson', 'chromadb-client'} & {d.name.lower() for d in m.distributions()}; ")
    if role != "backend":
        code += "assert v['onnxruntime']=='1.24.4' and v['tokenizers']=='0.22.2'; assert 'CPUExecutionProvider' in onnxruntime.get_available_providers(); "
    code += "print(json.dumps({'uid':os.getuid(),'python':sys.version.split()[0],'packages':v,'model_loaded':False}))"
    return prefix + ["--entrypoint", "python", image, "-c", code]


def _cleanup_probe(nonce):
    """Retire only this invocation's labeled container, including run timeouts."""
    if type(nonce) is not str or not re.fullmatch(r"[0-9a-f]{32}", nonce):
        raise ImageBuildError("bounded owned probe identity required")
    command = ["docker", "container", "ls", "--all", "--quiet", "--no-trunc",
               "--filter", "name=^/skeleton-guarded-probe-" + nonce + "$",
               "--filter", "label=io.skeleton.build-probe=" + nonce]
    observed = _output_command(command, timeout=15).decode("ascii", "strict").strip()
    if observed:
        if not re.fullmatch(r"[0-9a-f]{64}", observed):
            raise ImageBuildError("owned probe container identity is ambiguous")
        try:
            _output_command(["docker", "container", "rm", "--force", observed], timeout=15)
        except (ImageBuildError, subprocess.TimeoutExpired):
            # Docker's automatic --rm may win this exact removal race. Only a
            # subsequent successful absence observation can establish drain.
            pass
        if _output_command(command, timeout=15).strip():
            raise ImageBuildError("owned probe container has not physically retired")


def probe_image(role, image, directory):
    nonce = uuid.uuid4().hex
    try:
        result = _json_command(probe_command(role, image, nonce=nonce,
            cidfile=directory / (role + ".probe.cid")), timeout=90)
    finally:
        # Killing the Docker CLI does not stop its daemon-owned container.
        # Name+label custody works even if cancellation preceded cidfile write.
        _cleanup_probe(nonce)
    if type(result) is not dict:
        raise ImageBuildError("role probe returned invalid observations")
    result["owned_probe_retired"] = True
    return result


def _write_new(path, value):
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as output:
        output.write(value)


def build(repository, reference, roles, output_directory, *, min_free_gib=8, timeout=1800):
    if type(min_free_gib) is not int or not 6 <= min_free_gib <= 1024 or type(timeout) is not int or not 60 <= timeout <= 7200:
        raise ImageBuildError("bounded build deadline and at least 6 GiB workspace reserve required")
    identity = source_identity(repository, reference)
    if not roles or len(set(roles)) != len(roles) or any(role not in ROLES for role in roles):
        raise ImageBuildError("select each known guarded role at most once")
    output_directory = Path(output_directory).absolute()
    if output_directory.exists() or not output_directory.parent.is_dir():
        raise ImageBuildError("new output directory under an existing parent required")
    if shutil.disk_usage(output_directory.parent).free < min_free_gib * 1024**3:
        raise ImageBuildError("insufficient host workspace reserve for guarded image construction")
    daemon = _json_command(["docker", "info", "--format", "{{json .}}"])
    architecture = {"x86_64": "amd64", "aarch64": "arm64", "amd64": "amd64", "arm64": "arm64"}.get(daemon.get("Architecture"))
    if daemon.get("OSType") != "linux" or architecture is None:
        raise ImageBuildError("Docker must be connected to its supported Linux engine")
    output_directory.mkdir(mode=0o700)
    receipt = {"schema": SCHEMA, "source": identity, "platform": "linux/" + architecture,
               "selected_roles": list(roles), "phase": "building", "images": {},
               "private_role_custody_created": False, "models_acquired": False,
               "guarded_activation_qualified": False, "laptop_installation_qualified": False}
    try:
        with tempfile.TemporaryDirectory(prefix="guarded-public-context-", dir=output_directory) as temp:
            contexts = {}
            for role in roles:
                kind = "frontend" if role == "frontend" else "roles"
                if kind not in contexts:
                    path = Path(temp) / (kind + ".tar")
                    contexts[kind] = (path, archive_context(repository, identity["commit"], path, frontend=kind == "frontend"))
                path, context_receipt = contexts[kind]
                iid = Path(temp) / (role + ".iid")
                process_custody = run_build(build_command(role, identity, iid, receipt["platform"]), path,
                          output_directory / (role + ".log"), timeout=timeout)
                image = iid.read_text().strip()
                if not _IMAGE.fullmatch(image):
                    raise ImageBuildError("builder did not publish an immutable local image ID")
                inspected = _json_command(["docker", "image", "inspect", image])
                if (type(inspected) is not list or len(inspected) != 1 or type(inspected[0]) is not dict
                        or inspected[0].get("Id") != image or inspected[0].get("Os") != "linux"
                        or inspected[0].get("Architecture") != architecture
                        or type(inspected[0].get("Config")) is not dict
                        or role != "frontend" and inspected[0]["Config"].get("User") != f"{UIDS[role]}:{UIDS[role]}"):
                    raise ImageBuildError("built image identity or platform differs")
                probe = probe_image(role, image, Path(temp))
                if type(probe) is not dict or probe.get("uid") != UIDS[role]:
                    raise ImageBuildError("built image role import or OS identity proof failed")
                receipt["images"][role] = {"local_image_id": image, "registry_manifest_digest": None,
                    "configured_user": inspected[0].get("Config", {}).get("User"),
                    "runtime_uid": UIDS[role], "context": context_receipt, "probe": probe,
                    "build_process_custody": process_custody}
        receipt["phase"] = "built-and-import-probed"
        _write_new(output_directory / "guarded-images.env", "".join(
            IMAGE_VARIABLES[role] + "=" + receipt["images"][role]["local_image_id"] + "\n" for role in roles))
        return receipt
    except BaseException as failure:
        receipt["phase"] = "held"
        receipt["failure_reason"] = str(failure) if isinstance(failure, ImageBuildError) else "external tool failed or operator cancelled"
        raise
    finally:
        _write_new(output_directory / "image-build-receipt.json", json.dumps(receipt, indent=2) + "\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", type=Path, default=ROOT)
    parser.add_argument("--source-ref", default="HEAD")
    parser.add_argument("--roles", nargs="+", choices=ROLES, default=list(ROLES))
    parser.add_argument("--output-directory", type=Path, required=True)
    parser.add_argument("--minimum-free-gib", type=int, default=8)
    parser.add_argument("--build-timeout", type=int, default=1800)
    args = parser.parse_args(argv)
    if not 6 <= args.minimum_free_gib <= 1024 or not 60 <= args.build_timeout <= 7200:
        parser.error("reserve must be 6..1024 GiB and build timeout 60..7200 seconds")
    try:
        receipt = build(args.repository, args.source_ref, args.roles, args.output_directory,
                        min_free_gib=args.minimum_free_gib, timeout=args.build_timeout)
    except ImageBuildError as failure:
        print("Guarded image construction held: " + str(failure), file=sys.stderr)
        return 2
    except (OSError, ValueError, subprocess.SubprocessError):
        print("Guarded image construction held; inspect Docker/Linux availability, source and private build observations.", file=sys.stderr)
        return 2
    print(json.dumps(receipt, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
