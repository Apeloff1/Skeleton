"""Known local role composition; no downloaded code or request-selected factory.

Role manifests are operator custody, not proof of readiness. The engine opens
only after live source/reviewer/native checks; each execution then revalidates
its own immutable actor, source epoch, session and bound review.
"""
from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass, field, fields, replace
import hashlib
import json
import os
from pathlib import Path
import stat
import signal
import subprocess
import sys
import time
from functools import partial
from urllib.parse import urlsplit


class GuardedStackError(RuntimeError):
    """An operator role cannot establish or retain its declared custody."""


_ENGINE_FIELDS={"schema","profile","expected_uid","host","port","state_directory",
    "environment","source_binding","mongo_uri","source_authority_id","source_public_key",
    "startup_scope","policy","native","reviewer","embedding_manifest","memory_namespace"}
_NATIVE_FIELDS={"deployment_manifest","deployment_manifest_sha256","server_path","server_sha256",
    "runtime_libraries","rendering_profile","resident_policy","expected_model_digest",
    "expected_runtime_digest","expected_tokenizer_digest"}
_REVIEWER_FIELDS={"base_url","authority_id","deployment_domain","public_key","review_policy_sha256",
    "tls_ca","tls_certificate","tls_private_key","timeout_seconds","local_hosts"}
_BACKEND_FIELDS={"schema","profile","expected_uid","host","port","environment",
    "source_binding","mongo_uri","source_authority_id","source_private_key","chroma"}
_MONGO_HOSTS=frozenset({"127.0.0.1","localhost","::1","mongo","mongo-0","mongo-1","mongo-2"})
ROLE_RENEWAL_EXIT = 75
_ENGINE_DRAIN_RESERVE_SECONDS = 120.0
_ENVIRONMENT_KEYS=frozenset({
    "APP_ENV","ENVIRONMENT","GAMEFORGE_AUTH_ENFORCE","GAMEFORGE_JWT_SECRET","JWT_SECRET",
    "SKELETON_MASTER_SECRET","GF_SEAL_SECRET","GF_KEYHOLDER_SEED","GF_SEAL_LEGACY",
    "SKL_ENGINE_SERVICE_TOKEN","SKL_ENGINE_SERVICE_PRINCIPAL","SKL_ENGINE_ALLOWED_TENANTS_CSV",
    "SKL_ENGINE_ALLOWED_CAPABILITIES_CSV","SKELETON_INTERNAL_URL","SKELETON_ENGINE_REQUEST_TIMEOUT_S",
    "SKELETON_ENGINE_EXECUTION_TIMEOUT_S","SKELETON_ENGINE_POLL_INTERVAL_S","CORS_ORIGINS",
    "SKL_SERVER_CORS_ORIGINS","SKIP_HEAVY_SEED","SKL_JEEVES_CANONICAL_CONVERSATIONS",
    "GAMEFORGE_SEED_ADMIN_EMAIL","GAMEFORGE_SEED_ADMIN_PASSWORD",
    "JEEVES_LOCAL_ONLY","JEEVES_PRIMARY_MODEL_ID","AI_PROVIDER","AI_LOCAL_GUARD_REQUIRED",
    "AI_TIMEOUT_SECONDS","AI_MAX_RETRIES","SKL_CHROMA_HOST","SKL_CHROMA_PORT",
})


_WEBHOOK_ENVIRONMENT = frozenset({
    "SKELETON_BACKEND_CORE_KEKS", "SKELETON_BACKEND_CORE_ACTIVE_KEK",
    "SKELETON_BACKEND_CORE_CURSOR_KEY", "SKELETON_BACKEND_CORE_OPERATOR",
    "SKELETON_BACKEND_CORE_OPERATOR_TENANT",
})


def _clear_webhook_environment():
    # Caller-provided environment cannot grant global privileges or provide a
    # replacement for a missing private role file. Preserve Compose DB paths.
    for key in _WEBHOOK_ENVIRONMENT:
        os.environ.pop(key, None)


def _json(raw: bytes, *, maximum=131072):
    if not 0<len(raw)<=maximum:raise GuardedStackError("role JSON exceeds bound")
    def unique(pairs):
        result={}
        for key,value in pairs:
            if key in result:raise GuardedStackError("duplicate role field")
            result[key]=value
        return result
    def constant(_):raise GuardedStackError("nonfinite role value")
    try:result=json.loads(raw.decode("utf-8","strict"),object_pairs_hook=unique,parse_constant=constant)
    except (ValueError,UnicodeError,RecursionError):raise GuardedStackError("role JSON invalid") from None
    if type(result) is not dict:raise GuardedStackError("closed role object required")
    return result


def _role_file(path, *, private, maximum):
    if type(path) is not str or not Path(path).is_absolute():raise GuardedStackError("absolute role file required")
    requested=Path(path)
    try:
        if any(part.is_symlink() for part in (requested,*requested.parents)):
            raise GuardedStackError("role file symlinks denied")
        descriptor=os.open(requested,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(descriptor,"rb") as source:
            before=os.fstat(source.fileno())
            if (not stat.S_ISREG(before.st_mode) or before.st_nlink!=1 or not 0<before.st_size<=maximum
                    or before.st_uid not in ({os.geteuid()} if private else {0,os.geteuid()})
                    or before.st_mode & (0o077 if private else 0o022)):
                raise GuardedStackError("role file ownership or mode invalid")
            if private:
                parent=requested.parent.stat()
                if parent.st_uid!=os.geteuid() or parent.st_mode&0o077:
                    raise GuardedStackError("role secrets require private owned directory")
            raw=source.read(maximum+1);after=os.fstat(source.fileno());current=requested.lstat()
            identity=lambda info:(info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns,info.st_ctime_ns)
            if len(raw)!=before.st_size or identity(before)!=identity(after) or identity(before)!=identity(current):
                raise GuardedStackError("role file changed during read")
            return raw
    except GuardedStackError:raise
    except (OSError,ValueError):raise GuardedStackError("role file unavailable") from None


def _sha(value):
    return type(value) is str and len(value)==64 and all(c in "0123456789abcdef" for c in value)


def _environment(value, *, backend=False):
    allowed = _ENVIRONMENT_KEYS | _WEBHOOK_ENVIRONMENT if backend else _ENVIRONMENT_KEYS
    if (type(value) is not dict or set(value)-allowed
            or any(type(item) is not str or len(item)>16384 or "\x00" in item for item in value.values())):
        raise GuardedStackError("closed role environment required")
    for key,expected in {"JEEVES_LOCAL_ONLY":"1","JEEVES_PRIMARY_MODEL_ID":"jeeves",
                         "AI_PROVIDER":"local","AI_LOCAL_GUARD_REQUIRED":"1"}.items():
        if value.get(key)!=expected:raise GuardedStackError("explicit local-only guarded role required")
    secret = value.get("SKL_ENGINE_SERVICE_TOKEN")
    if type(secret) is not str or not 32 <= len(secret) <= 4096 or secret != secret.strip():
        raise GuardedStackError("guarded engine service authentication secret required")


def _binding_and_mongo(config):
    from skeleton.persistence.source_writer_custody import SourceDeploymentBinding
    from pymongo.uri_parser import parse_uri
    binding = SourceDeploymentBinding.from_wire(config["source_binding"])
    try:
        uri = config["mongo_uri"]
        if type(uri) is not str or not uri.startswith("mongodb://") or len(uri) > 8192:
            raise ValueError
        parsed = parse_uri(uri)
        if (parsed["options"].get("replicaSet") != binding.replica_set
                or not parsed["username"] or not parsed["password"]
                or not parsed["nodelist"]
                or any(host not in _MONGO_HOSTS for host, _ in parsed["nodelist"])):
            raise ValueError
    except Exception:
        raise GuardedStackError("authenticated declared local Mongo replica set required") from None
    return binding


def _listener_and_identity(config, role):
    if type(config["expected_uid"]) is not int or config["expected_uid"] != os.geteuid():
        raise GuardedStackError(role + " OS identity mismatch")
    if (type(config["host"]) is not str
            or config["host"] not in {"127.0.0.1", "localhost", "::1", "0.0.0.0"}
            or type(config["port"]) is not int or not 1024 <= config["port"] <= 65535):
        raise GuardedStackError("explicit local role listener required")
    if config["profile"] not in {"guarded-local", "full-guarded-local"}:
        raise GuardedStackError("known guarded profile required")
    authority = config["source_authority_id"]
    if (type(authority) is not str or not 1 <= len(authority) <= 128
            or not authority.isascii() or any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-" for c in authority)):
        raise GuardedStackError("bounded source writer authority required")


def _resident_policy(value):
    from skeleton.ai.runtime.inference.resident_gguf_batch import ResidentBatchPolicy
    expected={item.name for item in fields(ResidentBatchPolicy)}-{"tuning"}
    if type(value) is not dict or set(value)!=expected:raise GuardedStackError("closed native residency policy required")
    policy=ResidentBatchPolicy(**value)
    if (not policy.cpu_only or policy.timeout_seconds>30
            or policy.max_session_seconds <= _ENGINE_DRAIN_RESERVE_SECONDS + policy.timeout_seconds):
        raise GuardedStackError("bounded CPU profile with a complete renewal drain window required")
    return policy


def _cpu_native_environment(threads):
    if type(threads) is not int or not 1 <= threads <= 4096:
        raise GuardedStackError("explicit bounded native CPU thread count required")
    return {"PATH": "/usr/local/bin:/usr/bin:/bin", "CUDA_VISIBLE_DEVICES": "",
            "ROCR_VISIBLE_DEVICES": "", "HIP_VISIBLE_DEVICES": "",
            "OMP_NUM_THREADS": str(threads), "GGML_CUDA_ENABLE_UNIFIED_MEMORY": "0"}


def _validate_engine(config):
    if type(config) is not dict or set(config)!=_ENGINE_FIELDS or config["schema"]!="skeleton.guarded-engine-role.v2":
        raise GuardedStackError("closed engine role fields required")
    _listener_and_identity(config, "engine")
    _environment(config["environment"])
    _binding_and_mongo(config)
    scope=config["startup_scope"]
    if type(scope) is not dict or set(scope)!={"tenant_id","actor_id","context_id"}:raise GuardedStackError("explicit startup source scope required")
    from skeleton.ai.runtime.inference.compose_activation import ExecutionScopedMongoGuardedActivation
    ExecutionScopedMongoGuardedActivation._validate_scope(scope["tenant_id"],scope["actor_id"],scope["context_id"])
    policy=config["policy"]
    if (type(policy) is not dict or set(policy)!={"version","sha256","instruction_policies"} or type(policy["version"]) is not int
            or not 1<=policy["version"]<=2**63-1 or not _sha(policy["sha256"])):raise GuardedStackError("independently pinned instruction policy required")
    _instruction_policies(policy)
    native=config["native"]
    if type(native) is not dict or set(native)!=_NATIVE_FIELDS:raise GuardedStackError("closed native role required")
    for name in ["deployment_manifest_sha256","server_sha256","expected_model_digest","expected_runtime_digest","expected_tokenizer_digest"]:
        if not _sha(native[name]):raise GuardedStackError("operator native artifact pins required")
    if native["rendering_profile"]!="qwen3-completion-chat":raise GuardedStackError("explicit declared primary renderer required")
    _resident_policy(native["resident_policy"])
    if (type(native["runtime_libraries"]) is not dict or not 1<=len(native["runtime_libraries"])<=128
            or any(type(name) is not str or not _sha(pin) for name,pin in native["runtime_libraries"].items())):
        raise GuardedStackError("pinned native runtime libraries required")
    reviewer=config["reviewer"]
    if type(reviewer) is not dict or set(reviewer)!=_REVIEWER_FIELDS or not _sha(reviewer["review_policy_sha256"]):
        raise GuardedStackError("closed pinned local reviewer role required")
    if type(reviewer["local_hosts"]) is not list or not 1<=len(reviewer["local_hosts"])<=8:
        raise GuardedStackError("explicit local reviewer hosts required")
    if config["profile"]=="full-guarded-local" and config["embedding_manifest"] is None:
        raise GuardedStackError("full local profile requires pinned semantic embeddings")
    for name in ["state_directory","source_public_key"]:
        if type(config[name]) is not str or not Path(config[name]).is_absolute():raise GuardedStackError("absolute role path required")
    if type(config["memory_namespace"]) is not str or not 1<=len(config["memory_namespace"])<=128:
        raise GuardedStackError("explicit memory namespace required")


def _validate_backend(config):
    if (type(config) is not dict or set(config) != _BACKEND_FIELDS
            or config["schema"] != "skeleton.guarded-backend-role.v2"):
        raise GuardedStackError("closed backend role fields required")
    _listener_and_identity(config, "backend")
    environment = config["environment"]
    _environment(environment, backend=True)
    if _WEBHOOK_ENVIRONMENT.intersection(environment):
        if not environment.get("SKELETON_BACKEND_CORE_KEKS", "").strip():
            raise GuardedStackError("private webhook keyring required")
        pair = ("SKELETON_BACKEND_CORE_OPERATOR", "SKELETON_BACKEND_CORE_OPERATOR_TENANT")
        if any(k in environment for k in pair) and not all(
                environment.get(k) and environment[k] == environment[k].strip() for k in pair):
            raise GuardedStackError("explicit webhook operator and tenant required")
        cursor = environment.get("SKELETON_BACKEND_CORE_CURSOR_KEY")
        if cursor is not None and len(cursor.strip()) < 32:
            raise GuardedStackError("private webhook cursor key required")
    _binding_and_mongo(config)
    if config["environment"].get("GAMEFORGE_AUTH_ENFORCE") != "1":
        raise GuardedStackError("guarded backend requires enforced application authentication")
    secret = config["environment"].get("GAMEFORGE_JWT_SECRET")
    if type(secret) is not str or not 32 <= len(secret) <= 4096 or secret != secret.strip():
        raise GuardedStackError("guarded backend authentication secret required")
    if type(config["source_private_key"]) is not str or not Path(config["source_private_key"]).is_absolute():
        raise GuardedStackError("absolute private source signing key required")
    try:
        engine = urlsplit(config["environment"]["SKELETON_INTERNAL_URL"])
        if (engine.scheme not in {"http", "https"} or engine.hostname not in {"127.0.0.1", "localhost", "::1", "skeleton"}
                or engine.username is not None or engine.password is not None
                or engine.path not in {"", "/"} or engine.query or engine.fragment
                or not engine.port):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise GuardedStackError("explicit local authenticated engine endpoint required") from None
    chroma = config["chroma"]
    if (type(chroma) is not dict or set(chroma) != {"host", "port", "ssl"}
            or chroma["host"] not in {"127.0.0.1", "localhost", "::1", "chroma"}
            or type(chroma["port"]) is not int or not 1024 <= chroma["port"] <= 65535
            or type(chroma["ssl"]) is not bool):
        raise GuardedStackError("closed local Chroma binding required")


def _instruction_policies(policy):
    from skeleton.context.instruction_policy import CHAT_EVIDENCE_POLICY, InstructionPolicy
    inventory=policy["instruction_policies"]
    expected={item.name for item in fields(InstructionPolicy)}
    if (type(inventory) is not list or len(inventory) not in (1, 2)
            or any(type(item) is not dict or set(item)!=expected for item in inventory)):
        raise GuardedStackError("closed supported instruction policy inventory required")
    try:
        result=tuple(InstructionPolicy(**item) for item in inventory)
    except (TypeError, ValueError):
        raise GuardedStackError("closed supported instruction policy inventory required") from None
    primary=result[0]
    if (primary.policy_id!="backend.ai.chat.jeeves" or primary.version!=str(policy["version"])
            or type(primary.schema_version) is not int
            or inventory[0]["source_type"]!="product-policy" or inventory[0]["data_class"]!="internal"
            or hashlib.sha256(primary.instructions.encode("utf-8")).hexdigest()!=policy["sha256"]):
        raise GuardedStackError("primary instruction bytes differ from independent policy pin")
    if len(result)==2:
        evidence=result[1]
        if (type(evidence.schema_version) is not int or evidence!=CHAT_EVIDENCE_POLICY
                or inventory[1]["data_class"]!=CHAT_EVIDENCE_POLICY.data_class):
            raise GuardedStackError("only the fixed canonical chat evidence policy is supported")
        return (primary,CHAT_EVIDENCE_POLICY)
    return result


@dataclass(frozen=True,slots=True)
class GuardedEngineConfig:
    _bytes: bytes=field(repr=False)

    @classmethod
    def from_dict(cls,value):
        try:raw=json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=True,allow_nan=False).encode()
        except (ValueError,TypeError,UnicodeError,RecursionError):raise GuardedStackError("role configuration invalid") from None
        config=_json(raw);_validate_engine(config);return cls(raw)

    @classmethod
    def from_manifest(cls,path):
        return cls.from_dict(_json(_role_file(str(path),private=True,maximum=131072)))

    def to_dict(self):
        config=_json(self._bytes);_validate_engine(config);return config


@dataclass(frozen=True, slots=True)
class GuardedBackendRoleConfig:
    """Closed application-role custody, independent of backend import order."""
    _bytes: bytes = field(repr=False)

    @classmethod
    def from_dict(cls, value):
        try:
            raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode()
        except (ValueError, TypeError, UnicodeError, RecursionError):
            raise GuardedStackError("backend role configuration invalid") from None
        config = _json(raw)
        _validate_backend(config)
        return cls(raw)

    @classmethod
    def from_manifest(cls, path):
        return cls.from_dict(_json(_role_file(str(path), private=True, maximum=131072)))

    def to_dict(self):
        config = _json(self._bytes)
        _validate_backend(config)
        return config

    def application_config(self):
        """Use the existing application client and source singleton owners."""
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from core.databases import client, core_db
        from core.engine_client import EngineClient
        from services.guarded_bootstrap import GuardedBackendConfig
        from skeleton.app.guarded_migration import GuardedMigrationAuthority
        config = self.to_dict()
        binding = _binding_and_mongo(config)
        if core_db.name != binding.conversation_database:
            raise GuardedStackError("existing application database differs from role binding")
        key = serialization.load_pem_private_key(
            _role_file(config["source_private_key"], private=True, maximum=4096), password=None,
        )
        if not isinstance(key, Ed25519PrivateKey):
            raise GuardedStackError("private Ed25519 source writer key required")
        engine = EngineClient.from_env()
        if engine is None:
            raise GuardedStackError("authenticated local engine transport required")
        database = client[binding.epoch_database]
        migration = GuardedMigrationAuthority(database, binding)
        chroma = config["chroma"]
        return GuardedBackendConfig(
            profile=config["profile"], binding=binding, epoch_database=database,
            migration_authorizer=migration, onboarding_authorizer=migration,
            private_key=key, authority_id=config["source_authority_id"], engine_client=engine,
            chroma_host=chroma["host"], chroma_port=chroma["port"], chroma_ssl=chroma["ssl"],
        )


def diagnose_source_role(role, *, expected_binding, backend=None, limit=10000):
    """Read only the mounted role. Never start or borrow either service's runtime."""
    from pymongo import MongoClient
    from skeleton.app.guarded_epoch_inventory import inspect_actor_epochs
    from skeleton.app.guarded_role_probe import compare_role_primaries, inspect_role_primary

    if (type(role) is not str or role not in ("backend", "engine")
            or not _sha(expected_binding) or type(limit) is not int or not 1 <= limit <= 10000
            or (role == "backend" and backend is not None)
            or (role == "engine" and type(backend) is not dict)):
        raise GuardedStackError("invalid diagnostic request")
    loader = GuardedBackendRoleConfig if role == "backend" else GuardedEngineConfig
    try:
        config = loader.from_manifest(f"/run/skeleton/{role}.json").to_dict()
        binding = _binding_and_mongo(config)
        if binding.digest != expected_binding or config["profile"] != "full-guarded-local":
            raise GuardedStackError("installation differs")
        with MongoClient(config["mongo_uri"], retryReads=False, retryWrites=False,
                         serverSelectionTimeoutMS=3000, connectTimeoutMS=2000, socketTimeoutMS=5000) as client:
            initial = inspect_role_primary(client, binding, role=role)
            if initial["code"] != "primary_observed":
                raise GuardedStackError("primary observation unavailable")
            if role == "backend":
                return initial
            if compare_role_primaries(backend, initial)["code"] != "same_primary_observed":
                raise GuardedStackError("primary comparison held")
            # Only the engine role has read access to all canonical sources
            # without the backend's conversation and memory write grants.
            counts = inspect_actor_epochs(client, binding, limit=limit)
            final = inspect_role_primary(client, binding, role=role)
            if (compare_role_primaries(backend, final)["code"] != "same_primary_observed"
                    or initial["principal_sha256"] != final["principal_sha256"]):
                raise GuardedStackError("source observation changed")
            return {"same_primary_observed": True, "inventory": counts}
    except Exception:
        # Driver and manifest errors can include principal names or URI fragments.
        pass
    raise GuardedStackError("guarded source diagnostic unavailable")


async def _drained_worker(function, *args):
    """Return a completed physical result plus any pending cancellation."""
    future = asyncio.get_running_loop().run_in_executor(None, partial(function, *args))
    cancelled = None
    while True:
        try:
            result = await asyncio.shield(future)
            return result, cancelled
        except asyncio.CancelledError as exc:
            cancelled = exc


class TrustedGuardedStack:
    def __init__(self,config: GuardedEngineConfig):
        if type(config) is not GuardedEngineConfig:raise GuardedStackError("frozen engine role required")
        self.config=config;self._config=config.to_dict();self._client=None;self._session=None
        self._reviewer=None;self._adapter=None;self._memory_writer=None;self.gate=None;self.embedding_provider=None
        self._initialized=False;self._closed=False;self._binding=None;self._epoch=None;self._memory=None;self._verifier=None
        self._close_task = None

    @property
    def adapter(self):
        if self._closed or self._adapter is None:raise GuardedStackError("engine source binding has not completed")
        return self._adapter

    @property
    def memory_writer(self):
        if self._closed or self._adapter is None or self._memory_writer is None:
            raise GuardedStackError("engine delegated memory binding has not completed")
        return self._memory_writer

    async def initialize(self):
        if self._initialized or self._closed:raise GuardedStackError("guarded stack initialization is single-use")
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        from motor.motor_asyncio import AsyncIOMotorClient
        from skeleton.persistence.source_writer_custody import SourceDeploymentBinding,MongoSourceCustodyVerifier
        from skeleton.persistence.mongo_source_epoch import MongoCanonicalSourceEpoch
        from skeleton.persistence.memory_repository import MongoMemoryRepository
        from skeleton.ai.runtime.inference.reviewer_custody import ReviewerTrustAnchor
        from skeleton.ai.runtime.inference.reviewer_service import load_reviewer_tls
        from skeleton.ai.runtime.inference.signed_reviewer_client import SignedReviewerClient
        from skeleton.ai.runtime.inference.compose_activation import ExecutionScopedMongoGuardedActivation
        config=self._config;native=config["native"];reviewer=config["reviewer"]
        try:
            source_key=serialization.load_pem_public_key(_role_file(config["source_public_key"],private=False,maximum=4096))
            review_key=serialization.load_pem_public_key(_role_file(reviewer["public_key"],private=False,maximum=4096))
            if not isinstance(source_key,Ed25519PublicKey) or not isinstance(review_key,Ed25519PublicKey):
                raise GuardedStackError("pinned Ed25519 role public keys required")
            tls=load_reviewer_tls(certificate=reviewer["tls_certificate"], private_key=reviewer["tls_private_key"],
                ca=reviewer["tls_ca"], server=False).context
            anchor=ReviewerTrustAnchor(reviewer["authority_id"],reviewer["deployment_domain"],
                review_key.public_bytes(serialization.Encoding.Raw,serialization.PublicFormat.Raw),reviewer["review_policy_sha256"])
            self._reviewer=SignedReviewerClient(base_url=reviewer["base_url"],trust_anchor=anchor,tls_context=tls,
                protocol_version=2,review_policy_sha256=reviewer["review_policy_sha256"],
                timeout_seconds=reviewer["timeout_seconds"],local_hosts=tuple(reviewer["local_hosts"]))
            self._binding=SourceDeploymentBinding.from_wire(config["source_binding"])
            self._client=AsyncIOMotorClient(config["mongo_uri"],serverSelectionTimeoutMS=5000,
                socketTimeoutMS=10000, connectTimeoutMS=5000, retryWrites=False, retryReads=False,
                appname="skeleton-guarded-engine")
            database=self._client[self._binding.epoch_database]
            self._epoch=MongoCanonicalSourceEpoch(database,source_binding=self._binding)
            self._memory=MongoMemoryRepository(self._client[self._binding.memory_database],
                canonical_source_epoch=self._epoch)
            self._verifier=MongoSourceCustodyVerifier(database,binding=self._binding,
                public_key=source_key,authority_id=config["source_authority_id"])
            def start_native():
                from skeleton.ai.runtime.inference.deployment import LocalModelDeployment
                from skeleton.ai.runtime.inference.llama_cpp import LlamaCppModel
                from skeleton.ai.runtime.inference.resident_gguf_batch import ResidentGGUFBatch
                from skeleton.ai.runtime.inference.resident_guarded_gguf import ResidentGuardedGGUF
                deployment=LocalModelDeployment.load(native["deployment_manifest"],expected_sha256=native["deployment_manifest_sha256"])
                if deployment.model_id!="jeeves":raise GuardedStackError("exact primary Jeeves deployment required")
                model=LlamaCppModel(replace(deployment.llama_cpp_config(rehash_artifacts_each_run=True),
                    environment=_cpu_native_environment(deployment.threads)))
                session=ResidentGGUFBatch(model,Path(native["server_path"]),native["server_sha256"],
                    _resident_policy(native["resident_policy"]),runtime_libraries=tuple(sorted(native["runtime_libraries"].items())))
                try:
                    session.__enter__();backend=ResidentGuardedGGUF(session,rendering_profile=native["rendering_profile"])
                    # The exact activation constructor also rehashes the
                    # resident artifacts. Keep its acquisition inside this
                    # same physically drained startup worker.
                    gate=ExecutionScopedMongoGuardedActivation(database=database,epoch=self._epoch,backend=backend,
                        reviewer=self._reviewer,reviewer_authority_id=anchor.authority_id,reviewer_trust_anchor=anchor,
                        source_binding=self._binding,source_verifier=self._verifier,**config["startup_scope"],
                        expected_model_digest=native["expected_model_digest"],expected_runtime_digest=native["expected_runtime_digest"],
                        expected_tokenizer_digest=native["expected_tokenizer_digest"],policy_version=config["policy"]["version"],
                        policy_sha256=config["policy"]["sha256"])
                    return session,backend,gate
                except BaseException:session.close();raise
            native_result, cancelled = await _drained_worker(start_native)
            self._session,self._backend,self.gate = native_result
            if cancelled is not None:
                raise cancelled
            await self.gate.activate()
            if config["embedding_manifest"] is not None:
                from skeleton.memory.local_embeddings import PinnedLocalEmbeddings
                self.embedding_provider, cancelled = await _drained_worker(
                    PinnedLocalEmbeddings.from_manifest, config["embedding_manifest"],
                )
                if cancelled is not None:
                    raise cancelled
            self._initialized=True
        except BaseException:
            await self.close();raise

    def bind_engine(self,service):
        if not self._initialized or self._closed or self._adapter is not None:
            raise GuardedStackError("guarded engine binding is single-use after activation")
        from skeleton.api.engine_service import EngineExecutionService
        if type(service) is not EngineExecutionService or service.require_explicit_start is not True:
            raise GuardedStackError("exact durable held-start engine authority required")
        from skeleton.persistence.guarded_source_reader import SignedExecutionSourceFactory
        from skeleton.persistence.source_writer_custody import DelegatedCanonicalMemoryWriter
        from skeleton.ai.runtime.inference.engine_submission_snapshot import ScopedEngineCompiledSnapshotReader
        from skeleton.ai.runtime.inference.resident_guarded_gguf import resident_guard_components,compose_guarded_resident_adapter
        source=SignedExecutionSourceFactory(service=service,binding=self._binding,verifier=self._verifier,
            epoch=self._epoch,memory=self._memory,memory_namespace=self._config["memory_namespace"],
            instruction_policies=_instruction_policies(self._config["policy"]))
        reader=ScopedEngineCompiledSnapshotReader(service=service,source_authority_factory=source,
            policy_sha256=self._config["policy"]["sha256"])
        self.gate.set_scope_resolver(reader.resolve_execution_scope)
        components=replace(resident_guard_components(self._backend,snapshots=reader,reviewer=self._reviewer),
            require_bound_review=True,review_authority=self.gate.review_authority,review_timeout_seconds=30.0)
        writer=DelegatedCanonicalMemoryWriter(verifier=self._verifier,service=service,epoch=self._epoch)
        self._adapter=compose_guarded_resident_adapter(self._backend,components=components,activation_gate=self.gate)
        self._memory_writer=writer
        return components

    def observation(self):
        from skeleton.ai.runtime.inference.compose_activation import ActivationPhase
        active=self.gate is not None and self.gate.phase is ActivationPhase.ACTIVE and not self._closed
        return {"schema":"skeleton.guarded-stack-observation.v2","profile":self._config["profile"],
            "activated":active,"bound":self._adapter is not None,"model_quality_qualified":False,
            "deployment_ready_claimed":False,"artifact_pins":self._backend.artifact_pins() if active else None}

    async def close(self):
        if self._closed:return
        # The task owns teardown through physical completion. Repeated caller
        # cancellation cannot abandon a still-running native worker or key
        # transport, and a failed teardown retains handles for an explicit retry.
        if self._close_task is None or self._close_task.done():
            self._close_task = asyncio.create_task(self._close_resources(), name="guarded-stack-drain")
        cancelled = None
        while not self._close_task.done():
            try:
                await asyncio.shield(self._close_task)
            except asyncio.CancelledError as exc:
                cancelled = exc
        self._close_task.result()
        if cancelled is not None:
            raise cancelled

    async def _close_resources(self):
        if self.gate is not None:await self.gate.revoke()
        if self._adapter is not None:await self._adapter.close(cancel_running=True)
        if self._session is not None:await asyncio.to_thread(self._session.close)
        if self._reviewer is not None:await self._reviewer.aclose()
        if self.embedding_provider is not None:await asyncio.to_thread(self.embedding_provider.close)
        if self._client is not None:self._client.close()
        self._closed=True


def _apply_engine_environment(config):
    values=config.to_dict();directory=Path(values["state_directory"])
    if directory.resolve()!=directory or not directory.is_dir() or directory.stat().st_uid!=os.geteuid() or directory.stat().st_mode&0o077:
        raise GuardedStackError("existing private durable engine state directory required")
    # This known CLI owns its new role process. Never alter another process or
    # accept arbitrary import hooks, executable paths or loader environment.
    _clear_webhook_environment()
    os.environ.update(values["environment"])
    for name in ["AI_SECONDARY_API_KEY","AI_SECONDARY_BASE_URL","AI_SECONDARY_MODEL","AI_VERIFICATION_MODEL",
                 "AI_LOCAL_MODEL_PATH","AI_LOCAL_DEPLOYMENT_PATH","AI_LOCAL_MODEL_CATALOG_PATH"]:
        os.environ.pop(name,None)
    for key,name in {"EXECUTION_STATE":"executions","SUBMISSION_STATE":"submissions","TOOL_RECEIPT":"tools",
        "QUOTA_STATE":"quota","PRESSURE_STATE":"pressure"}.items():
        os.environ["SKL_ENGINE_"+key+"_PATH"]=str(directory/(name+".sqlite"))
    os.environ["SKL_OPERATION_STATE_PATH"]=str(directory/"operations.sqlite")
    os.environ["SKL_OPERATION_STREAM_PATH"]=str(directory/"streams.sqlite")


def _apply_backend_environment(config):
    values = config.to_dict()
    binding = _binding_and_mongo(values)
    _clear_webhook_environment()
    os.environ.update(values["environment"])
    os.environ["MONGO_URL"] = values["mongo_uri"]
    os.environ["DB_NAME"] = binding.conversation_database
    for name in ("AI_SECONDARY_API_KEY", "AI_SECONDARY_BASE_URL", "AI_SECONDARY_MODEL", "AI_VERIFICATION_MODEL",
                 "AI_LOCAL_MODEL_PATH", "AI_LOCAL_DEPLOYMENT_PATH", "AI_LOCAL_MODEL_CATALOG_PATH"):
        os.environ.pop(name, None)


def _run_backend_role(config):
    # Source checkout and the canonical flat backend image are the only known
    # layouts. No operator field or environment value selects Python code.
    import importlib
    import sys
    root = Path(__file__).resolve().parents[2]
    candidates = (root / "backend", root)
    backend = next((path for path in candidates if (path / "server.py").is_file()
                    and (path / "core/databases.py").is_file()), None)
    if backend is None:
        raise GuardedStackError("canonical backend application is not installed")
    _apply_backend_environment(config)
    values = config.to_dict()
    sys.path.insert(0, str(backend))
    # Validate optional private custody before opening any application state,
    # using the same backend parser that wraps and unwraps webhook secrets.
    if "SKELETON_BACKEND_CORE_KEKS" in values["environment"]:
        from core.core_v1.keys import EnvKeyProvider, KeyProviderError
        try:
            EnvKeyProvider(values["environment"])
        except KeyProviderError:
            raise GuardedStackError("invalid private webhook keyring") from None
    module = importlib.import_module("server")
    if Path(module.__file__).resolve() != backend / "server.py":
        raise GuardedStackError("canonical backend module identity mismatch")
    application = config.application_config()
    app = module.create_app(trusted_bootstrap=application.bootstrap())
    import uvicorn
    uvicorn.run(app, host=values["host"], port=values["port"], log_level="warning")


async def _renew_engine_before_expiry(server, stack):
    """Hold the old gate before native expiry and request ordinary ASGI drain."""
    while not server.should_exit:
        if stack._initialized:
            remaining = stack._session._deadline - time.monotonic()
            if remaining <= _ENGINE_DRAIN_RESERVE_SECONDS:
                server.should_exit = True
                await stack.gate.revoke()
                return True
            interval = min(0.25, remaining - _ENGINE_DRAIN_RESERVE_SECONDS)
        else:
            interval = 0.05
        await asyncio.sleep(max(interval, 0.001))
    return False


async def _serve_engine_role(config):
    from skeleton.api.server import create_app
    import uvicorn
    stack = TrustedGuardedStack(config)
    async def bootstrap(state):
        await stack.initialize()
        state.configure_trusted_guarded_stack(stack)
    app = create_app(trusted_protected_bootstrap=bootstrap)
    values = config.to_dict()
    server = uvicorn.Server(uvicorn.Config(app, host=values["host"], port=values["port"],
        log_level="warning", timeout_graceful_shutdown=45))
    monitor = asyncio.create_task(_renew_engine_before_expiry(server, stack), name="guarded-engine-expiry")
    try:
        await server.serve()
        if not server.started:
            raise GuardedStackError("guarded engine startup did not reach service admission")
        renewed = monitor.done() and not monitor.cancelled() and monitor.result()
        # Existing engine lifespan drains durable workers before calling stack
        # close. Never request a restart while the old physical owner survives.
        if renewed and not stack._closed:
            raise GuardedStackError("engine renewal did not establish physical shutdown")
        return ROLE_RENEWAL_EXIT if renewed else 0
    finally:
        if not monitor.done():
            monitor.cancel()
        await asyncio.gather(monitor, return_exceptions=True)
        if not stack._closed:
            # Startup failure can occur after native activation but before
            # FastAPI registers a successful lifespan. Drain the actual engine
            # authority first whenever it acquired this stack's resources.
            from skeleton.api.server import get_state
            state = get_state()
            if getattr(state, "_trusted_guarded_stack", None) is stack:
                await state.close_engine_execution_service()
            await stack.close()


def supervise_role(role, manifest):
    """Restart only an intentional completed renewal of this exact role."""
    if role not in {"engine", "backend", "reviewer"}:
        raise GuardedStackError("known supervised role required")
    path = str(Path(manifest).absolute())
    _role_file(path, private=True, maximum=131072)
    command = [sys.executable, "-m", "skeleton.app.guarded_stack", role, "--manifest", path]
    child = None
    stopping = None
    previous = {}
    def request_stop(number, _frame):
        nonlocal stopping
        if stopping is None:
            stopping = number
            if child is not None and child.poll() is None:
                child.send_signal(number)
    try:
        for number in (signal.SIGINT, signal.SIGTERM):
            previous[number] = signal.signal(number, request_stop)
        while stopping is None:
            child = subprocess.Popen(command, start_new_session=True)
            # A stopping parent keeps custody until its exact child drains;
            # it does not create a replacement after operator termination.
            if stopping is not None and child.poll() is None:
                child.send_signal(stopping)
            result = child.wait()
            if stopping is not None:
                return 128 + stopping
            if result != ROLE_RENEWAL_EXIT:
                return result if result >= 0 else 128 - result
        return 128 + stopping
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role",choices=("engine","backend","reviewer"));parser.add_argument("--manifest",type=Path,required=True)
    parser.add_argument("--supervise", action="store_true",
                        help="restart this exact known role after a completed bounded-session renewal")
    args=parser.parse_args(argv)
    _clear_webhook_environment()
    if args.supervise:
        return supervise_role(args.role, args.manifest)
    if args.role=="reviewer":
        from skeleton.ai.runtime.inference.reviewer_service import run_reviewer_manifest
        result = run_reviewer_manifest(args.manifest)
        if type(result) is not int or result not in {0, ROLE_RENEWAL_EXIT}:
            raise GuardedStackError("reviewer role returned an invalid lifecycle result")
        return result
    if args.role=="backend":
        config = GuardedBackendRoleConfig.from_manifest(args.manifest)
        _run_backend_role(config)
        return 0
    config=GuardedEngineConfig.from_manifest(args.manifest);_apply_engine_environment(config)
    return asyncio.run(_serve_engine_role(config))


if __name__=="__main__":
    try:raise SystemExit(main())
    except GuardedStackError:
        print("Guarded local role failed; inspect private operator custody and dependency receipts.",file=__import__("sys").stderr)
        raise SystemExit(2)
