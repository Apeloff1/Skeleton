"""Fresh private credentials and closed manifests for the existing role owners."""
from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import secrets

from . import OperatorError, closed_json, write_new

PRODUCT_INSTRUCTIONS = (
    "You are Jeeves, a practical coding assistant for Tutolage Academy. Help with programming, "
    "debugging, architecture, and learning. Be concise, distinguish facts from assumptions, and "
    "prefer concrete examples when they improve the answer."
)
UIDS = {"reviewer_role": 21027, "engine_role": 21028, "backend_role": 21029,
        "engine_data": 21028, "backend_data": 21029, "chroma_data": 10001}


def account_input(raw):
    account = closed_json(raw, maximum=8192)
    if (set(account) != {"email", "password"} or type(account["email"]) is not str
            or not 3 <= len(account["email"]) <= 254 or "@" not in account["email"]
            or account["email"] != account["email"].strip().lower()
            or any(ord(c) < 33 for c in account["email"])
            or type(account["password"]) is not str or not 8 <= len(account["password"].encode("utf-8")) <= 72):
        raise OperatorError("private normalized real account email and 8..72 byte password required")
    return account


def owner_seed_environment(account, enabled, *, resolver=None):
    """Use the existing auth configuration owner for explicit paired bootstrap."""
    if type(enabled) is not bool:
        raise OperatorError("explicit bootstrap-owner boolean required")
    if not enabled:
        return {}
    account = account_input(json.dumps(account).encode())
    environment = {"GAMEFORGE_SEED_ADMIN_EMAIL": account["email"], "GAMEFORGE_SEED_ADMIN_PASSWORD": account["password"]}
    if resolver is None:
        # The exact committed framework-free owner is staged next to the known
        # operator package. Engine images intentionally carry no backend app.
        from auth_security import resolve_seed_admin
        resolver = resolve_seed_admin
    try:
        seed = resolver(environment)
    except Exception:
        raise OperatorError("chosen bootstrap owner credentials fail the existing auth owner's policy") from None
    if seed is None or seed.email != account["email"] or seed.password != account["password"]:
        raise OperatorError("existing auth owner did not admit the exact chosen paired credentials")
    return environment


def _save(directory, name, raw, uid=0):
    path = directory / name
    write_new(path, raw)
    os.chown(path, uid, uid)
    return path


def prepare_identity(input_data):
    """Initial one-off Linux job, before Mongo or consumer services start."""
    from skeleton.persistence.source_writer_custody import SourceDeploymentBinding
    operator = Path("/run/operator")
    operator.chmod(0o700)
    if any(operator.iterdir()):
        raise OperatorError("fresh empty operator volume required; partial credentials require audit")
    nonce = input_data["nonce"]
    account = account_input(json.dumps(input_data["account"]).encode())
    bootstrap_owner = input_data["bootstrap_owner"]
    owner_seed_environment(account, bootstrap_owner)
    source = input_data["source"]
    release = hashlib.sha256(json.dumps(source, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    binding = SourceDeploymentBinding("guarded-local-" + nonce, 1, "guarded-local",
        "guarded_app_" + nonce[:16], "guarded_memory_" + nonce[:16], "guarded_epoch_" + nonce[:16], release)
    write_new(operator / "binding.json", binding.to_wire())
    # The password is not stored in operator identity. An explicitly requested
    # bootstrap owner is later passed only to the private backend auth owner.
    write_new(operator / "identity.json", {"actor_id": account["email"], "tenant_id": "default",
        "context_id": "guarded-install-" + nonce, "source_authority_id": "guarded-source-" + nonce,
        "bootstrap_owner": bootstrap_owner,
        "service_token": secrets.token_urlsafe(48), "jwt_secret": secrets.token_urlsafe(48),
        "master_secret": secrets.token_urlsafe(48), "seal_secret": secrets.token_urlsafe(48)})
    mongo_uid = input_data["mongo_uid"]
    if type(mongo_uid) is not int or not 1 <= mongo_uid <= 65534:
        raise OperatorError("actual admitted Mongo image UID required")
    mongo = Path("/out/mongo_secrets")
    if any(mongo.iterdir()):
        raise OperatorError("fresh empty Mongo secret volume required")
    mongo.chmod(0o700)
    for name, value in {"username": "guarded_operator_" + nonce[:16], "password": secrets.token_urlsafe(48),
                        "replica-key": __import__("base64").b64encode(secrets.token_bytes(756)).decode()}.items():
        _save(mongo, name, (value + "\n").encode(), mongo_uid)
    (mongo / "replica-key").chmod(0o400)
    os.chown(mongo, mongo_uid, mongo_uid)
    for name in ("mongo_0_data", "mongo_0_config", "mongo_1_data", "mongo_1_config", "mongo_2_data", "mongo_2_config"):
        directory = Path("/out") / name
        if any(directory.iterdir()):
            raise OperatorError("fresh empty Mongo data volume required")
        directory.chmod(0o700)
        os.chown(directory, mongo_uid, mongo_uid)
    for name, uid in UIDS.items():
        directory = Path("/out") / name
        if any(directory.iterdir()):
            raise OperatorError("fresh empty role/data volume required")
        directory.chmod(0o700)
        os.chown(directory, uid, uid)
    return {"schema": "skeleton.guarded-operator-identity.v1", "source_binding": binding.to_wire(),
        "role_uids": UIDS, "mongo_uid": mongo_uid, "account_password_persisted_in_operator_identity": False,
        "bootstrap_owner_requested": bootstrap_owner}


def provision_roles(input_data=None):
    """Fresh local CA, source/reviewer signers and exact independent pins."""
    from cryptography import x509
    from cryptography.x509.oid import NameOID, ExtendedKeyUsageOID
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec, ed25519
    from skeleton.context.instruction_policy import InstructionPolicy, CHAT_EVIDENCE_POLICY
    from skeleton.ai.runtime.inference.reviewer_service import LocalReviewPolicy
    from skeleton.app.setup_runtime import fresh_webhook_custody
    operator = Path("/run/operator")
    binding = closed_json((operator / "binding.json").read_bytes())
    identity = closed_json((operator / "identity.json").read_bytes())
    principals = closed_json((operator / "source-principals.json").read_bytes())
    if principals.get("schema") != "skeleton.guarded-source-principals.v2" or principals.get("phase") != "active" or principals.get("binding") != binding:
        raise OperatorError("exact active canonical source principal custody required")
    credentials = principals["credentials"]
    request = {"bootstrap_owner": False, "account": None} if input_data is None else input_data
    if (type(request) is not dict or set(request) != {"bootstrap_owner", "account"}
            or type(request["bootstrap_owner"]) is not bool
            or request["bootstrap_owner"] is not identity.get("bootstrap_owner", False)):
        raise OperatorError("bootstrap owner choice differs from fresh installation custody")
    seed_environment = owner_seed_environment(request["account"], request["bootstrap_owner"])
    if seed_environment and (seed_environment["GAMEFORGE_SEED_ADMIN_EMAIL"] != identity["actor_id"]
                             or identity["tenant_id"] != "default" or binding["generation"] != 1):
        raise OperatorError("fresh chosen default-tenant bootstrap owner binding required")
    artifacts = closed_json((operator / "artifact-observation.json").read_bytes())
    roles = {name: Path("/out") / name for name in ("reviewer_role", "engine_role", "backend_role")}
    if any(any(path.iterdir()) for path in roles.values()):
        raise OperatorError("fresh role volumes required; existing keys never replaced")
    now = datetime.now(timezone.utc)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    # X.509 CommonName is limited to 64 UTF-8 bytes. The real nonce-based
    # deployment ID already occupies 46 bytes; keep this descriptive label
    # bounded while the full deployment binding remains in the signed policy.
    ca_label = "Skeleton local CA " + hashlib.sha256(binding["deployment_id"].encode()).hexdigest()[:40]
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, ca_label)])
    ca = (x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name).public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True).sign(ca_key, hashes.SHA256()))
    def key_pem(key):
        return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    def public_pem(key):
        return key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    def certificate(common, server):
        key = ec.generate_private_key(ec.SECP256R1())
        builder = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common)]))
            .issuer_name(ca_name).public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(days=29))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH if server else ExtendedKeyUsageOID.CLIENT_AUTH]), critical=True))
        if server:
            builder = builder.add_extension(x509.SubjectAlternativeName([x509.DNSName("local-reviewer")]), critical=False)
        return key, builder.sign(ca_key, hashes.SHA256())
    server_key, server_cert = certificate("local-reviewer", True)
    client_key, client_cert = certificate("engine-role", False)
    reviewer_signer, source_signer = ed25519.Ed25519PrivateKey.generate(), ed25519.Ed25519PrivateKey.generate()
    write_new(operator / "ca-key.pem", key_pem(ca_key))
    write_new(operator / "ca.pem", ca.public_bytes(serialization.Encoding.PEM))
    ca_pem = ca.public_bytes(serialization.Encoding.PEM)
    for role, files in {
        "reviewer_role": {"signing.pem": key_pem(reviewer_signer), "tls-key.pem": key_pem(server_key),
            "tls-cert.pem": server_cert.public_bytes(serialization.Encoding.PEM), "ca.pem": ca_pem},
        "engine_role": {"reviewer-public.pem": public_pem(reviewer_signer), "source-public.pem": public_pem(source_signer),
            "tls-key.pem": key_pem(client_key), "tls-cert.pem": client_cert.public_bytes(serialization.Encoding.PEM), "ca.pem": ca_pem},
        "backend_role": {"source-signing.pem": key_pem(source_signer)},
    }.items():
        for name, payload in files.items():
            _save(roles[role], name, payload, UIDS[role])
    instruction = InstructionPolicy("backend.ai.chat.jeeves", "1", PRODUCT_INSTRUCTIONS)
    instruction_hash = hashlib.sha256(instruction.instructions.encode()).hexdigest()
    policy = {"schema": "skeleton.local-review-policy.v2", "authority_id": "local-coding-reviewer",
        "deployment_domain": binding["deployment_id"], "version": 1, "instruction_policy_sha256": instruction_hash,
        "client_certificate_sha256": hashlib.sha256(client_cert.public_bytes(serialization.Encoding.DER)).hexdigest(),
        "maximum_review_seconds": 30, "maximum_output_tokens": 128}
    for field, profile in (("proposer", "chat"), ("reviewer", "coding")):
        for kind in ("model", "runtime", "tokenizer"):
            policy[field + "_" + kind + "_digest"] = artifacts["models"][profile][kind + "_digest"]
    policy_hash = LocalReviewPolicy.from_dict(policy).digest
    coding = artifacts["models"]["coding"]
    reviewer = {"schema": "skeleton.local-reviewer-role.v2", "expected_uid": 21027, "generator_uid": 21028,
        "policy": policy, "signing_key": "/run/skeleton/signing.pem", "tls_certificate": "/run/skeleton/tls-cert.pem",
        "tls_private_key": "/run/skeleton/tls-key.pem", "client_ca": "/run/skeleton/ca.pem", "host": "0.0.0.0", "port": 8463,
        **{key: coding[key] for key in ("deployment_manifest", "deployment_manifest_sha256", "server_path", "server_sha256", "runtime_libraries", "rendering_profile")},
        "resident_policy": artifacts["resident_policy"]}
    common_environment = {"APP_ENV": "production", "ENVIRONMENT": "production", "JEEVES_LOCAL_ONLY": "1",
        "JEEVES_PRIMARY_MODEL_ID": "jeeves", "AI_PROVIDER": "local", "AI_LOCAL_GUARD_REQUIRED": "1",
        "SKL_ENGINE_SERVICE_TOKEN": identity["service_token"], "SKL_ENGINE_SERVICE_PRINCIPAL": "codedock-backend",
        "SKL_ENGINE_ALLOWED_TENANTS_CSV": "default", "SKL_ENGINE_ALLOWED_CAPABILITIES_CSV": "*",
        "AI_TIMEOUT_SECONDS": "120", "AI_MAX_RETRIES": "0"}
    chat = artifacts["models"]["chat"]
    engine = {"schema": "skeleton.guarded-engine-role.v2", "profile": "full-guarded-local", "expected_uid": 21028,
        "host": "0.0.0.0", "port": 8001, "state_directory": "/app/data",
        # The existing Forge BFF mints the same declared request seal. Only
        # that shared capability secret crosses here, never backend JWT or
        # canonical-source writer/signing credentials.
        "environment": {**common_environment, "GF_SEAL_SECRET": identity["seal_secret"]},
        "source_binding": binding, "mongo_uri": credentials["engine_uri"], "source_authority_id": identity["source_authority_id"],
        "source_public_key": "/run/skeleton/source-public.pem",
        "startup_scope": {key: identity[key] for key in ("tenant_id", "actor_id", "context_id")},
        "policy": {"version": 1, "sha256": instruction_hash, "instruction_policies": [asdict(instruction), asdict(CHAT_EVIDENCE_POLICY)]},
        "native": {**{key: chat[key] for key in ("deployment_manifest", "deployment_manifest_sha256", "server_path", "server_sha256", "runtime_libraries", "rendering_profile")},
            "resident_policy": artifacts["resident_policy"], **{"expected_" + key: chat[key] for key in ("model_digest", "runtime_digest", "tokenizer_digest")}},
        "reviewer": {"base_url": "https://local-reviewer:8463", "authority_id": policy["authority_id"], "deployment_domain": policy["deployment_domain"],
            "public_key": "/run/skeleton/reviewer-public.pem", "review_policy_sha256": policy_hash,
            "tls_ca": "/run/skeleton/ca.pem", "tls_certificate": "/run/skeleton/tls-cert.pem", "tls_private_key": "/run/skeleton/tls-key.pem",
            "timeout_seconds": 30, "local_hosts": ["local-reviewer"]},
        "embedding_manifest": "/app/local-embeddings/deployment.json", "memory_namespace": "assistant"}
    backend_environment = {**common_environment, "GAMEFORGE_AUTH_ENFORCE": "1", "GAMEFORGE_JWT_SECRET": identity["jwt_secret"],
        "SKELETON_MASTER_SECRET": identity["master_secret"], "GF_SEAL_SECRET": identity["seal_secret"],
        "SKELETON_INTERNAL_URL": "http://skeleton:8001", "CORS_ORIGINS": "http://127.0.0.1:3000,http://localhost:3000",
        "SKIP_HEAVY_SEED": "1", "SKL_JEEVES_CANONICAL_CONVERSATIONS": "1", "SKELETON_ENGINE_EXECUTION_TIMEOUT_S": "120",
        "SKELETON_ENGINE_REQUEST_TIMEOUT_S": "30", "SKL_CHROMA_HOST": "chroma", "SKL_CHROMA_PORT": "8000"}
    # provision_roles admits fresh role volumes only. The backend manifest
    # holds the persistent keys. No bootstrap account inherits rewrap rights.
    backend_environment.update(fresh_webhook_custody())
    backend_environment.update(seed_environment)
    backend = {"schema": "skeleton.guarded-backend-role.v2", "profile": "full-guarded-local", "expected_uid": 21029,
        "host": "0.0.0.0", "port": 8001, "environment": backend_environment, "source_binding": binding,
        "mongo_uri": credentials["backend_uri"], "source_authority_id": identity["source_authority_id"],
        "source_private_key": "/run/skeleton/source-signing.pem", "chroma": {"host": "chroma", "port": 8000, "ssl": False}}
    for name, manifest, directory in (("reviewer.json", reviewer, "reviewer_role"), ("engine.json", engine, "engine_role"), ("backend.json", backend, "backend_role")):
        _save(roles[directory], name, (json.dumps(manifest, indent=2) + "\n").encode(), UIDS[directory])
    receipt = {"schema": "skeleton.guarded-operator-roles.v1", "review_policy_sha256": policy_hash,
        "instruction_policy_sha256": instruction_hash, "client_certificate_sha256": policy["client_certificate_sha256"],
        "reviewer_dns": "local-reviewer", "certificate_expiry": (now + timedelta(days=29)).isoformat(),
        "ca_private_key_mounted_in_consumer": False, "bootstrap_owner_requested": request["bootstrap_owner"], "qualified": False}
    write_new(operator / "role-observation.json", receipt)
    return receipt
