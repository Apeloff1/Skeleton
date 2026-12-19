"""Provision a pinned optional CPU model; never start inference or services.

Downloads require --download. Existing approved files can be supplied instead.
Only the canonical local deployment loader admits the resulting configuration.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import stat
import subprocess
import sys
import tarfile
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

MODEL = {
    "filename": "Qwen3-0.6B-Q8_0.gguf",
    "url": "https://huggingface.co/Qwen/Qwen3-0.6B-GGUF/resolve/23749fefcc72300e3a2ad315e1317431b06b590a/Qwen3-0.6B-Q8_0.gguf",
    "sha256": "9465e63a22add5354d9bb4b99e90117043c7124007664907259bd16d043bb031",
    "bytes": 639_446_688,
    "license": "Apache-2.0",
}
CODING_MODEL = {
    "filename": "qwen2.5-coder-1.5b-instruct-q4_k_m.gguf",
    "url": "https://huggingface.co/Qwen/Qwen2.5-Coder-1.5B-Instruct-GGUF/resolve/f86cb2c1fa58255f8052cc32aeede1b7482d4361/qwen2.5-coder-1.5b-instruct-q4_k_m.gguf",
    "sha256": "cc324af070c2ecbfd324a30884d2f951a7ff756aba85cb811a6ec436933bb046",
    "bytes": 1_117_320_768,
    "license": "Apache-2.0",
}
DEFAULT_PROFILE = "chat"
MODEL_PROFILES = ("chat", "coding")
MODEL_IDS = {"chat": "Qwen3-0.6B-Q8_0", "coding": "Qwen2.5-Coder-1.5B-Instruct-Q4_K_M"}
# Deliberate bootstrap mirrors: --help and recipe inspection remain stdlib-only
# before application dependencies exist. Provisioning tests bind these exact
# literals to the canonical native profile and immutable deployment receipts.
CODING_COMPLETION_CHAT_TEMPLATE = (
    "{% for message in messages %}"
    "{{ '<|im_start|>' + message['role'] + '\\n' + message['content'] + '<|im_end|>\\n' }}"
    "{% endfor %}{% if add_generation_prompt %}"
    "{{ '<|im_start|>assistant\\n' }}"
    "{% endif %}"
)
RUNTIME = {
    "filename": "llama-b11429-bin-ubuntu-x64.tar.gz",
    "url": "https://github.com/ggml-org/llama.cpp/releases/download/b11429/llama-b11429-bin-ubuntu-x64.tar.gz",
    "sha256": "f6d25dde8f51133143d1453da4fd5f73b145127177612a283bf7995957af3392",
    "bytes": 17_693_462,
    "license": "MIT",
}
EXECUTABLE_SHA256 = "7119bef261611b26f326f7c4da4dc3fdeb7bb28e2faf1ec392bda7b21215ef52"
SERVER_SHA256 = "5faf410bbbc00a1b94b09ee01623699f255365628dfa73b1ee552d9e52a2231d"
SERVER_BYTES = 17_864
SCHEMA = "skeleton.application.local_model_provisioning_receipt.v1"
MAX_EXTRACTED = 128 * 1024 * 1024
TARGET = "linux-x86_64-glibc"
DOWNLOAD_SECONDS = 1800
_DOWNLOAD_PROGRAM = r"""import hashlib,os,sys,time,urllib.request
url,expected_text,destination=sys.argv[1:]
expected=int(expected_text)
request=urllib.request.Request(url,headers={'User-Agent':'Skeleton-Local-Model-Installer/1.0','Accept-Encoding':'identity'})
with urllib.request.urlopen(request,timeout=60) as origin,open(destination,'xb') as target:
    if not origin.geturl().startswith('https://') or origin.status!=200: raise ValueError('HTTPS success required')
    length=origin.headers.get('content-length')
    if length is not None and int(length)!=expected: raise ValueError('artifact length differs')
    received=0
    while True:
        block=origin.read1(min(1024*1024,expected+1-received))
        if not block: break
        received+=len(block)
        if received>expected: raise ValueError('artifact exceeds pinned length')
        target.write(block)
    if received!=expected: raise ValueError('artifact is truncated')
    target.flush();os.fsync(target.fileno())
"""
PROFILE_ARGS = [
    "--conversation",
    "--single-turn",
    "--simple-io",
    "--no-perf",
    "--no-escape",
    "--color",
    "off",
    "--jinja",
    "--reasoning",
    "off",
]


def _model_recipe(profile: str = DEFAULT_PROFILE) -> dict:
    if not isinstance(profile, str) or profile not in MODEL_PROFILES:
        raise ValueError("Choose the pinned chat or coding model profile.")
    return MODEL if profile == "chat" else CODING_MODEL


def _profile_args(profile: str = DEFAULT_PROFILE):
    from skeleton.ai.runtime.inference.deployment import QWEN3_COMPLETION_CHAT_TEMPLATE

    _model_recipe(profile)
    template = QWEN3_COMPLETION_CHAT_TEMPLATE if profile == "chat" else CODING_COMPLETION_CHAT_TEMPLATE
    return [*PROFILE_ARGS, "--chat-template", template]


def _sha(path: Path, *, max_bytes: int = MAX_EXTRACTED) -> str:
    value = hashlib.sha256()
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(descriptor, "rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_size > max_bytes:
            raise ValueError("Artifact is not a bounded regular file.")
        count = 0
        while block := stream.read(1024 * 1024):
            count += len(block)
            if count > before.st_size:
                raise ValueError("Artifact grew during hashing.")
            value.update(block)
        if count != before.st_size or _identity(before) != _identity(os.fstat(stream.fileno())):
            raise ValueError("Artifact changed during hashing.")
    return value.hexdigest()


def _identity(value):
    return value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, value.st_ctime_ns


def _copy_pinned(source: Path, destination: Path, recipe: dict) -> None:
    source_stat = source.lstat()
    if not stat.S_ISREG(source_stat.st_mode):
        raise ValueError("Artifact source must be a regular file without a symlink.")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    descriptor = os.open(source, flags)
    with os.fdopen(descriptor, "rb") as origin:
        before = os.fstat(origin.fileno())
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_size != recipe["bytes"]
            or _identity(before) != _identity(source_stat)
        ):
            raise ValueError("Source must be an exact-size regular artifact.")
        copied, digest = 0, hashlib.sha256()
        with destination.open("xb") as target:
            while True:
                block = origin.read(min(1024 * 1024, recipe["bytes"] + 1 - copied))
                if not block:
                    break
                copied += len(block)
                if copied > recipe["bytes"]:
                    raise ValueError("Source grew beyond its pinned byte bound.")
                digest.update(block)
                target.write(block)
            if (
                copied != recipe["bytes"]
                or digest.hexdigest() != recipe["sha256"]
                or _identity(before) != _identity(os.fstat(origin.fileno()))
            ):
                raise ValueError("Source identity or exact artifact bytes changed during copy.")
            target.flush()
            os.fsync(target.fileno())


def _download_pinned(destination: Path, recipe: dict) -> None:
    names = {
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "no_proxy",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "REQUESTS_CA_BUNDLE",
        "CURL_CA_BUNDLE",
        "CODEX_PROXY_CERT",
    }
    environment = {name: os.environ[name] for name in names if name in os.environ}
    environment.update(PATH=os.defpath, LANG="C.UTF-8")
    # Windows Winsock/side-by-side system components need the real Windows
    # directory even in an otherwise isolated child environment. Without it,
    # the pinned HTTPS acquisition fails DNS resolution with WinError 11003.
    if sys.platform == "win32":
        system_root = os.environ.get("SystemRoot")
        if not system_root or not Path(system_root).is_absolute() or not Path(system_root).is_dir():
            raise ValueError("Windows system directory is required for pinned artifact acquisition.")
        environment["SystemRoot"] = system_root
    process = subprocess.Popen(
        [
            sys.executable,
            "-I",
            "-S",
            "-c",
            _DOWNLOAD_PROGRAM,
            recipe["url"],
            str(recipe["bytes"]),
            str(destination),
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=environment,
        close_fds=True,
    )
    try:
        if process.wait(timeout=DOWNLOAD_SECONDS) != 0:
            raise ValueError("Pinned artifact transfer failed.")
    except subprocess.TimeoutExpired as exc:
        raise ValueError("Artifact transfer exceeded its absolute deadline.") from exc
    finally:
        if process.poll() is None:
            try:
                process.terminate()
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired as exc:
                    raise RuntimeError(
                        "Artifact download cleanup is not quiescent; destination remains incomplete."
                    ) from exc


def _verify(path: Path, recipe: dict) -> None:
    if path.is_symlink() or not path.is_file():
        raise ValueError("Artifact must be an existing regular file, without a symlink.")
    if path.stat().st_size != recipe["bytes"] or _sha(path, max_bytes=recipe["bytes"]) != recipe["sha256"]:
        raise ValueError("Artifact bytes or SHA256 do not match the pinned recipe.")


def _write_json(path: Path, value: dict) -> None:
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2, ensure_ascii=False, allow_nan=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())


def _acquire(destination: Path, recipe: dict, source: Path | None, *, download: bool) -> None:
    # One staging inode; publishing never copies a downloaded weight again or
    # replaces a file that appeared concurrently in the claimed directory.
    staged = destination.with_name("." + destination.name + ".pending")
    if source is not None:
        source = source.expanduser().absolute()
        _copy_pinned(source, staged, recipe)
    else:
        if not download:
            raise ValueError("Supply both existing artifacts, or explicitly request --download.")
        _download_pinned(staged, recipe)
    _verify(staged, recipe)
    os.link(staged, destination)
    staged.unlink()
    _verify(destination, recipe)


def _server_record() -> dict:
    return {"path": "runtime/llama-server", "bytes": SERVER_BYTES,
            "sha256": SERVER_SHA256, "runtime_archive_sha256": RUNTIME["sha256"]}


def _runtime_files(archive: Path, target: Path, *, include_server: bool = False) -> list[dict]:
    """Resolve bounded archive aliases into regular files; never extract links."""
    target.mkdir(mode=0o755)
    target.chmod(0o755)
    with tarfile.open(archive, "r:gz") as bundle:
        members = {}
        declared_bytes = 0
        for member in bundle:
            if len(members) >= 512:
                raise ValueError("Runtime archive has too many members.")
            name = PurePosixPath(member.name)
            if name.is_absolute() or ".." in name.parts or len(name.parts) not in (1, 2):
                raise ValueError("Runtime archive path is outside its fixed root.")
            if name.parts[0] != "llama-b11429" or member.name in members:
                raise ValueError("Runtime archive identity or member uniqueness differs.")
            if member.size < 0 or member.size > MAX_EXTRACTED:
                raise ValueError("Runtime archive member size exceeds its bound.")
            declared_bytes += member.size
            if declared_bytes > MAX_EXTRACTED:
                raise ValueError("Runtime archive total declared size exceeds its bound.")
            members[member.name] = member
        selected = [
            name
            for name in members
            if len(PurePosixPath(name).parts) == 2
            and (
                PurePosixPath(name).name in ({"llama-completion", "LICENSE", "llama-server"}
                                           if include_server else {"llama-completion", "LICENSE"})
                or (PurePosixPath(name).name.startswith("lib") and ".so" in PurePosixPath(name).name)
            )
        ]
        if not {"llama-b11429/llama-completion", "llama-b11429/LICENSE"}.issubset(selected):
            raise ValueError("Runtime archive is missing its executable or license.")
        if include_server and "llama-b11429/llama-server" not in selected:
            raise ValueError("Runtime archive is missing its pinned server executable.")
        records, total = [], 0
        for name in sorted(selected):
            member, visited = members[name], set()
            while member.issym():
                if member.name in visited or len(visited) >= 8:
                    raise ValueError("Runtime archive alias is cyclic.")
                visited.add(member.name)
                alias = PurePosixPath(member.linkname)
                if alias.is_absolute() or len(alias.parts) != 1 or alias.name in {".", ".."}:
                    raise ValueError("Runtime alias escapes its fixed library directory.")
                member = members.get("llama-b11429/" + alias.name)
                if member is None:
                    raise ValueError("Runtime archive alias has no target.")
            if not member.isfile() or not 0 < member.size <= 32 * 1024 * 1024:
                raise ValueError("Runtime archive contains an unsupported member.")
            total += member.size
            if total > MAX_EXTRACTED:
                raise ValueError("Expanded runtime exceeds its size bound.")
            output = target / PurePosixPath(name).name
            source = bundle.extractfile(member)
            if source is None:
                raise ValueError("Runtime archive member could not be opened.")
            with source, output.open("xb") as stream:
                shutil.copyfileobj(source, stream, 1024 * 1024)
            if output.stat().st_size != member.size:
                raise ValueError("Runtime archive member was truncated.")
            output.chmod(0o444 if output.name == "LICENSE" else 0o555)
            records.append({"path": "runtime/" + output.name, "bytes": member.size, "sha256": _sha(output)})
    if _sha(target / "llama-completion") != EXECUTABLE_SHA256:
        raise ValueError("Runtime executable does not match its pinned digest.")
    if include_server:
        _verify(target / "llama-server", _server_record())
    return records


def _existing(
    target: Path, *, threads: int, context_size: int = 8192, profile: str = DEFAULT_PROFILE,
    include_server: bool = False,
) -> dict:
    from skeleton.ai.runtime.inference.deployment import LocalModelDeployment

    recipe = _model_recipe(profile)
    if target.is_symlink() or (target / ".incomplete").exists():
        raise ValueError("Destination is incomplete or symlinked; choose a new directory.")
    receipt_path = target / "provisioning.json"
    if receipt_path.is_symlink() or not receipt_path.is_file() or receipt_path.stat().st_size > 128 * 1024:
        raise ValueError("Existing directory has no bounded provisioning receipt.")
    receipt = json.loads(receipt_path.read_text())
    if not isinstance(receipt, dict):
        raise ValueError("Existing provisioning receipt must be an object.")
    unsigned = {key: value for key, value in receipt.items() if key != "receipt_digest"}
    identity = hashlib.sha256(
        json.dumps(unsigned, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()
    if receipt.get("schema_version") != SCHEMA or receipt.get("receipt_digest") != identity:
        raise ValueError("Existing provisioning receipt identity differs.")
    if receipt.get("model") != recipe or receipt.get("runtime") != RUNTIME:
        raise ValueError("Existing provisioning recipe differs.")
    if receipt.get("runtime_platform") != TARGET:
        raise ValueError("Existing target runtime differs.")
    if receipt.get("resident_server") != (_server_record() if include_server else None):
        raise ValueError("Existing server selection differs; choose a new directory.")
    records = receipt.get("files")
    if not isinstance(records, list) or not 4 <= len(records) <= 512:
        raise ValueError("Existing provisioning file list is invalid.")
    paths, total = set(), 0
    for record in records:
        if not isinstance(record, dict) or type(record.get("bytes")) is not int or not 0 < record["bytes"] <= recipe["bytes"]:
            raise ValueError("Existing provisioning file bound is invalid.")
        total += record["bytes"]
        if total > recipe["bytes"] + MAX_EXTRACTED + 128 * 1024:
            raise ValueError("Existing provisioning total file bound is invalid.")
        relative = PurePosixPath(record["path"])
        if (
            relative.is_absolute()
            or ".." in relative.parts
            or len(relative.parts) > 2
            or str(relative) in paths
        ):
            raise ValueError("Provisioning file path is invalid or duplicated.")
        paths.add(str(relative))
        path = target.joinpath(*relative.parts)
        if path.resolve() != path.absolute():
            raise ValueError("Provisioning path contains a symlink.")
        _verify(path, record)
    required = {recipe["filename"], "runtime/llama-completion", "runtime/LICENSE", "deployment.json"}
    if include_server:
        required.add("runtime/llama-server")
    if not required.issubset(paths):
        raise ValueError("Provisioning receipt omits a required artifact.")
    _verify(target / recipe["filename"], recipe)
    if _sha(target / "runtime/llama-completion") != EXECUTABLE_SHA256:
        raise ValueError("Existing runtime executable identity differs.")
    if include_server:
        _verify(target / "runtime/llama-server", _server_record())
    deployment = LocalModelDeployment.load(target / "deployment.json")
    if deployment.manifest_digest != receipt.get("deployment_digest"):
        raise ValueError("Existing deployment identity differs.")
    if deployment.threads != threads:
        raise ValueError("Existing thread configuration conflicts; choose a new directory.")
    if (
        deployment.model_id != MODEL_IDS[profile]
        or deployment.context_size != context_size
        or deployment.batch_size != 512
        or deployment.gpu_layers != 0
        or deployment.timeout_seconds != 600
        or deployment.temperature != 0.0
        or deployment.extra_args != tuple(_profile_args(profile))
        or deployment.output_framing != "llama_completion_eog"
    ):
        raise ValueError("Existing deployment profile differs from the pinned installer recipe.")
    return receipt


def _runtime_source(source: Path, *, include_server: bool = False) -> tuple[Path, dict]:
    """Verify an existing complete pinned installation without retargeting it."""
    source = source.expanduser().absolute()
    if source.resolve() != source or not source.is_dir() or source.is_symlink():
        raise ValueError("Runtime reuse requires a nonsymlink complete provisioning directory.")
    receipt_path, manifest_path = source / "provisioning.json", source / "deployment.json"
    for path in (receipt_path, manifest_path):
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 128 * 1024:
            raise ValueError("Runtime reuse requires bounded regular provisioning and deployment records.")
    receipt = json.loads(receipt_path.read_text())
    if not isinstance(receipt, dict):
        raise ValueError("Runtime reuse provisioning receipt must be an object.")
    profile = next((name for name in MODEL_PROFILES if receipt.get("model") == _model_recipe(name)), None)
    if profile is None:
        raise ValueError("Runtime reuse source does not have a pinned model recipe.")
    manifest = json.loads(manifest_path.read_text())
    if not isinstance(manifest, dict) or not isinstance(manifest.get("config"), dict):
        raise ValueError("Runtime reuse deployment configuration must be an object.")
    config = manifest["config"]
    receipt = _existing(source, threads=config.get("threads"),
                        context_size=config.get("context_size"), profile=profile,
                        include_server="resident_server" in receipt)
    if include_server and receipt.get("resident_server") != _server_record():
        raise ValueError("Runtime reuse source lacks the selected pinned server.")
    return source, receipt


def _reuse_runtime(source: Path, receipt: dict, target: Path, *, include_server: bool = False) -> list[dict]:
    target.mkdir(mode=0o755)
    # Provisioning commonly runs under a private umask. Only this newly claimed
    # artifact subdirectory must remain traversable by the nonroot engine UID.
    target.chmod(0o755)
    records, total = [], 0
    for record in receipt["files"]:
        path = PurePosixPath(record["path"])
        if not path.parts or path.parts[0] != "runtime":
            continue
        name = path.name
        if name == "llama-server" and not include_server:
            continue
        if (len(path.parts) != 2 or not 0 < record["bytes"] <= 32 * 1024 * 1024
            or not (name in {"llama-completion", "llama-server", "LICENSE"} or (name.startswith("lib") and ".so" in name))):
            raise ValueError("Runtime reuse source contains an unsupported member.")
        total += record["bytes"]
        if total > MAX_EXTRACTED:
            raise ValueError("Reused runtime exceeds the fixed extracted byte bound.")
        destination = target / name
        _copy_pinned(source.joinpath(*path.parts), destination, record)
        destination.chmod(0o444 if name == "LICENSE" else 0o555)
        records.append(dict(record))
    if not {"runtime/llama-completion", "runtime/LICENSE"}.issubset({record["path"] for record in records}):
        raise ValueError("Runtime reuse source omits its executable or license.")
    if _sha(target / "llama-completion") != EXECUTABLE_SHA256:
        raise ValueError("Reused runtime executable identity differs.")
    if include_server:
        _verify(target / "llama-server", _server_record())
    return records


def _platform_diagnostic(args):
    if args.target != TARGET:
        raise ValueError("Only the pinned linux-x86_64-glibc target is supported.")
    system, machine, libc = platform.system(), platform.machine().lower(), platform.libc_ver()[0]
    compatible = system == "Linux" and machine in {"x86_64", "amd64"} and libc == "glibc"
    if not compatible and not args.prepare_for_container:
        if system == "Windows":
            raise ValueError(
                "Use an x86-64 WSL2 Linux filesystem to prepare the Linux container runtime."
            )
        raise ValueError(
            "This runtime requires Linux x86_64 glibc; use explicit container preparation on another host."
        )
    return {
        "target": TARGET,
        "host_system": system,
        "host_machine": machine,
        "host_libc": libc or "unknown",
        "host_native_compatible": compatible,
        "preparation_mode": "container" if args.prepare_for_container else "native",
        "native_execution_verified": False,
    }


def provision(args) -> dict:
    from skeleton.ai.runtime.inference.deployment import SCHEMA as DEPLOYMENT_SCHEMA
    from skeleton.ai.runtime.inference.deployment import LocalModelDeployment

    if type(args.threads) is not int or not 1 <= args.threads <= 8:
        raise ValueError("Threads must be between one and eight.")
    context_size = getattr(args, "context_size", 8192)
    if type(context_size) is not int or context_size not in {4096, 8192, 12288, 16384}:
        raise ValueError("Context size must be 4096, 8192, 12288 or 16384 tokens.")
    profile = getattr(args, "profile", DEFAULT_PROFILE)
    recipe = _model_recipe(profile)
    include_server = getattr(args, "include_server", False)
    if type(include_server) is not bool:
        raise ValueError("Server selection must be explicit boolean.")
    runtime_from = getattr(args, "runtime_from", None)
    if runtime_from is not None and args.runtime_archive is not None:
        raise ValueError("Choose an existing runtime archive or a complete runtime source, not both.")
    platform_diagnostic = _platform_diagnostic(args)
    target = args.output.expanduser().absolute()
    existing_empty = False
    if target.exists() or target.is_symlink():
        if target.is_symlink() or not target.is_dir() or target.resolve() != target:
            raise ValueError("Destination must be a nonsymlink artifact directory.")
        if any(target.iterdir()):
            receipt = _existing(target, threads=args.threads, context_size=context_size, profile=profile,
                                include_server=include_server)
            return {
                "status": "verified_existing",
                "receipt_digest": receipt["receipt_digest"],
                "destination": str(target),
                "platform": platform_diagnostic,
                "threads": args.threads,
                "context_size": context_size,
                "profile": profile,
                "activation": {
                    "AI_PROVIDER": "local",
                    "AI_LOCAL_MODEL_PATH": "",
                    "AI_LOCAL_DEPLOYMENT_PATH": "/app/local-ai/deployment.json",
                    "AI_LOCAL_MODEL_CATALOG_PATH": "",
                    "SKELETON_LOCAL_MODEL_DIR": target.as_posix(),
                },
            }
        existing_empty = True
    if platform_diagnostic["host_system"] == "Windows":
        # An NTFS readonly hardlink cannot safely use the same unlink sequence
        # as POSIX, and st_uid does not establish the operator's Windows ACL.
        # Refuse before claiming a directory or transferring pinned artifacts.
        raise ValueError(
            "Native Windows acquisition is not yet qualified; provision from an "
            "x86-64 WSL2 Linux filesystem for the Linux container."
        )
    if existing_empty:
        ownership = target.stat()
        if (
            not hasattr(os, "geteuid")
            or ownership.st_uid != os.geteuid()
            or stat.S_IMODE(ownership.st_mode) & 0o022
        ):
            raise ValueError(
                "An existing empty directory must be operator-owned and not writable by other users."
            )
    if not args.download and (args.model is None or (args.runtime_archive is None and runtime_from is None)):
        raise ValueError("Supply both pinned local artifacts or explicitly request --download.")
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.parent.resolve() != target.parent:
        raise ValueError("Destination parent must not contain symlinks.")
    required_space = 2 * 1024**3 + recipe["bytes"] + RUNTIME["bytes"] + MAX_EXTRACTED
    if shutil.disk_usage(target.parent).free < required_space:
        raise ValueError("Provisioning must retain two GiB free after the bounded model/runtime acquisition.")
    runtime_source = _runtime_source(runtime_from, include_server=include_server) if runtime_from is not None else None
    if not existing_empty:
        target.mkdir(mode=0o755)
    marker = target / ".incomplete"
    with marker.open("x", encoding="utf-8") as stream:
        stream.write("Not admitted. Do not activate this directory.\n")
        stream.flush()
        os.fsync(stream.fileno())
    if any(path.name != ".incomplete" for path in target.iterdir()):
        raise ValueError("Destination changed while claiming the empty artifact directory.")
    target.chmod(0o755)
    model = target / recipe["filename"]
    archive = target / RUNTIME["filename"]
    _acquire(model, recipe, args.model, download=args.download)
    if runtime_source is None:
        _acquire(archive, RUNTIME, args.runtime_archive, download=args.download)
        files = _runtime_files(archive, target / "runtime", include_server=include_server)
        archive.unlink()
    else:
        files = _reuse_runtime(*runtime_source, target / "runtime", include_server=include_server)
    model.chmod(0o444)
    # Pin every extracted adjacent shared-library name and digest. This is a
    # file inventory, not a claim about system libraries or tokenizer identity.
    runtime_libraries = {
        PurePosixPath(record["path"]).name: record["sha256"]
        for record in files
        if PurePosixPath(record["path"]).name.startswith("lib")
        and ".so" in PurePosixPath(record["path"]).name
    }
    if not runtime_libraries:
        raise ValueError("Pinned runtime archive has no adjacent shared libraries.")
    manifest = {
        "schema_version": DEPLOYMENT_SCHEMA,
        "runtime_kind": "llama.cpp-cli",
        "model_id": MODEL_IDS[profile],
        "executable_path": "runtime/llama-completion",
        "executable_sha256": EXECUTABLE_SHA256,
        "runtime_libraries": runtime_libraries,
        "model_path": recipe["filename"],
        "model_sha256": recipe["sha256"],
        "config": {
            "context_size": context_size,
            "threads": args.threads,
            "batch_size": 512,
            "gpu_layers": 0,
            "timeout_seconds": 600,
            "temperature": 0.0,
            "extra_args": _profile_args(profile),
            "output_framing": "llama_completion_eog",
            "runtime_scratch_bytes": 512 * 1024 * 1024,
            "kv_bytes_per_token": None,
        },
    }
    candidate = target / ".deployment-candidate.json"
    _write_json(candidate, manifest)
    admitted = LocalModelDeployment.load(candidate)
    for name in (recipe["filename"], "deployment.json"):
        path = model if name == recipe["filename"] else candidate
        files.append({"path": name, "bytes": path.stat().st_size,
                      "sha256": _sha(path, max_bytes=recipe["bytes"])})
    receipt = {
        "schema_version": SCHEMA,
        "model": recipe,
        "runtime": RUNTIME,
        "runtime_platform": TARGET,
        "preparation": platform_diagnostic,
        "files": sorted(files, key=lambda item: item["path"]),
        "deployment_digest": admitted.manifest_digest,
        "inference_executed": False,
        "production_promotion_authorized": False,
    }
    if runtime_source is not None:
        receipt["runtime_source_receipt_digest"] = runtime_source[1]["receipt_digest"]
    if include_server:
        receipt["resident_server"] = _server_record()
    receipt["receipt_digest"] = hashlib.sha256(
        json.dumps(receipt, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()
    _write_json(target / "provisioning.json", receipt)
    (target / "provisioning.json").chmod(0o444)
    candidate.chmod(0o444)
    os.link(candidate, target / "deployment.json")
    candidate.unlink()
    marker.unlink()
    return {
        "status": "provisioned",
        "receipt_digest": receipt["receipt_digest"],
        "destination": str(target),
        "model_bytes": recipe["bytes"],
        "runtime_files": len(files) - 2,
        "platform": platform_diagnostic,
        "threads": args.threads,
        "context_size": context_size,
        "profile": profile,
        "activation": {
            "AI_PROVIDER": "local",
            "AI_LOCAL_MODEL_PATH": "",
            "AI_LOCAL_DEPLOYMENT_PATH": "/app/local-ai/deployment.json",
            "AI_LOCAL_MODEL_CATALOG_PATH": "",
            "SKELETON_LOCAL_MODEL_DIR": target.as_posix(),
        },
        "inference_executed": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", type=Path, required=True, help="new operator artifact directory, e.g. ./data/local-ai"
    )
    parser.add_argument("--target", required=True, choices=(TARGET,), help="explicit pinned runtime target")
    parser.add_argument(
        "--profile", choices=MODEL_PROFILES, default=DEFAULT_PROFILE,
        help="chat: existing small Qwen3 default; coding: opt-in Qwen2.5-Coder-1.5B Q4_K_M (~1.1 GB)",
    )
    parser.add_argument(
        "--prepare-for-container",
        action="store_true",
        help="prepare Linux x86_64 artifacts on a supported host; on Windows use a WSL2 Linux filesystem",
    )
    parser.add_argument(
        "--download", action="store_true", help="explicitly download the selected pinned public model/runtime artifacts"
    )
    parser.add_argument("--model", type=Path, help="existing exact pinned Qwen GGUF instead of downloading")
    parser.add_argument(
        "--runtime-archive", type=Path, help="existing exact pinned Ubuntu x64 release archive"
    )
    parser.add_argument(
        "--runtime-from", type=Path,
        help="reuse the verified executable/libraries from a complete pinned provisioning directory without changing it",
    )
    parser.add_argument("--threads", type=int, default=2)
    parser.add_argument("--include-server", action="store_true",
                        help="also prepare the exact pinned native server; does not launch or activate it")
    parser.add_argument(
        "--context-size",
        type=int,
        choices=(4096, 8192, 12288, 16384),
        default=8192,
        help="requested context; use 12288 for the original studio workflow when capacity permits",
    )
    args = parser.parse_args()
    try:
        result = provision(args)
    except (OSError, ValueError, tarfile.TarError, RuntimeError, KeyError, TypeError):
        # Underlying transport exceptions may contain proxy URLs and credentials.
        print(
            "Local AI provisioning failed. Verify the pinned artifacts, free space and trusted proxy/CA configuration. An incomplete destination is never activated; use a new directory after correcting the issue.",
            file=sys.stderr,
        )
        return 1
    print(json.dumps(result, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
