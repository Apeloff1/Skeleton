"""Operator contract fixtures; no Docker, model or installed-readiness claim."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest

from scripts.guarded_operator import OperatorError, closed_json, private_path
from scripts.guarded_operator import artifacts, compose, roles
from scripts import provision_guarded_local as installer


def test_host_help_needs_only_standard_library():
    result = subprocess.run([sys.executable, "-S", "scripts/provision_guarded_local.py", "--help"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
    assert result.returncode == 0
    assert b"--embedding-cache-root" in result.stdout


@pytest.mark.parametrize("reference", [compose.MONGO_IMAGE, compose.CHROMA_IMAGE])
def test_support_image_inspection_uses_observed_content_store_name(reference, monkeypatch):
    repository, digest = reference.split("@")
    expected = repository.split(":")[0] + "@" + digest
    actual = {"Id": "sha256:" + "a" * 64, "Os": "linux", "Architecture": "amd64", "RepoDigests": [expected]}
    calls = []
    monkeypatch.setattr(compose, "json_run", lambda command: calls.append(command) or [actual])
    assert compose.inspect_image(reference) is actual
    assert calls == [["docker", "image", "inspect", expected]]
    actual["RepoDigests"] = [expected[:-1] + ("0" if expected[-1] != "0" else "1")]
    with pytest.raises(OperatorError, match="repository digest differs"):
        compose.inspect_image(reference)


@pytest.mark.parametrize("raw", [b'{"a":1,"a":2}', b'{"a":NaN}', b'{"a":1e999}', b'[]', b''])
def test_closed_operator_input_rejects_ambiguity(raw):
    with pytest.raises(OperatorError):
        closed_json(raw)


def test_pinned_cache_verifies_content_and_rejects_duplicate_candidate(tmp_path):
    data = b"explicit fixture bytes"
    recipe = {"artifact": {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}}
    (tmp_path / "fixture.bin").write_bytes(data)
    assert artifacts.inspect_cache(tmp_path, recipe)["artifact"]["sha256"] == recipe["artifact"]["sha256"]
    (tmp_path / "second.bin").write_bytes(data)
    with pytest.raises(OperatorError, match="one exact-size"):
        artifacts.inspect_cache(tmp_path, recipe)
    (tmp_path / "second.bin").unlink()
    (tmp_path / "fixture.bin").write_bytes(b"X" * len(data))
    with pytest.raises(OperatorError, match="pin differs"):
        artifacts.inspect_cache(tmp_path, recipe)


@pytest.mark.parametrize("profile,identity,kv", [("chat", "jeeves", 229376), ("coding", "jeeves-reviewer", 57344)])
def test_guarded_normalization_replaces_generic_cli_framing(profile, identity, kv):
    original = {"model_id": "generic-fixture", "config": {"extra_args": ["--conversation"], "output_framing": "llama_completion_eog"}}
    value = artifacts.normalize_deployment(original, profile)
    assert value["model_id"] == identity
    assert value["config"]["extra_args"] == []
    assert value["config"]["output_framing"] == "raw"
    assert value["config"]["context_size"] == 4096
    assert value["config"]["kv_bytes_per_token"] == kv
    assert original["config"]["extra_args"] == ["--conversation"]


def test_semantic_manifest_uses_exact_existing_closed_schema():
    catalog = json.loads(Path("machine/ai_local_embedding_provisioning.json").read_text())
    manifest = artifacts.embedding_manifest(catalog)
    assert set(manifest) == {"schema", "profile", "model_path", "tokenizer_path", "model_sha256", "tokenizer_sha256"}
    assert manifest["profile"] == "minilm-l6-v2-onnx-v1"
    assert manifest["model_path"] == "/app/local-embeddings/model.onnx"


@pytest.mark.parametrize("value", [
    {"email": "fixture@example.invalid", "password": "short"},
    {"email": "Fixture@example.invalid", "password": "fixture-password"},
    {"email": "fixture@example.invalid", "password": "fixture-password", "tenant": "foreign"},
])
def test_private_real_account_input_is_closed(value):
    with pytest.raises(OperatorError):
        roles.account_input(json.dumps(value).encode())


def _operator(tmp_path):
    nonce = "a" * 32
    return compose.DockerOperator(Path.cwd(), tmp_path, {"nonce": nonce, "source": {"commit": "c" * 40},
        "images": {role: "sha256:" + "b" * 64 for role in compose.ROLES}, "volumes": compose.volume_names(nonce)})


def test_all_compose_operations_pass_both_envs_and_private_override(tmp_path, monkeypatch):
    operator = _operator(tmp_path)
    calls = []
    monkeypatch.setattr(compose, "run", lambda command, **kwargs: calls.append((command, kwargs)) or b"")
    operator.compose("exec", "-T", "mongo-0", "mongosh", data="fixture-js", timeout=5)
    command, kwargs = calls[0]
    assert command.count("--env-file") == 2
    assert str(tmp_path / "guarded-images.env") in command
    assert str(tmp_path / "operator.env") in command
    assert str(tmp_path / "operator.compose.json") in command
    assert kwargs["data"] == "fixture-js"
    model = compose.override_model(operator.nonce, "c" * 40, operator.volumes)
    for service in ("skeleton", "local-reviewer"):
        native = next(item for item in model["services"][service]["volumes"] if item["target"] == "/app/local-ai")
        assert native == {"type": "volume", "source": "native_assets", "target": "/app/local-ai", "read_only": True}


def test_known_job_attaches_stdin_and_retires_exact_daemon_container(tmp_path, monkeypatch):
    operator = _operator(tmp_path)
    calls = []
    found = "d" * 64
    def run(command, **kwargs):
        calls.append((command, kwargs))
        if command[:2] == ["docker", "run"]:
            envelope = json.loads(kwargs["data"])
            assert envelope["input"] == {"fixture_secret": "never-in-argv"}
            assert "never-in-argv" not in " ".join(command)
            assert "--interactive" in command
            return b'{"completed":true}'
        if "--no-trunc" in command:
            return found.encode()
        return b""
    monkeypatch.setattr(compose, "run", run)
    result = operator.job("print('fixture')", mounts=[], data={"fixture_secret": "never-in-argv"})
    assert result == {"completed": True}
    assert any(command == ["docker", "container", "rm", "--force", found] for command, _ in calls)
    filters = [command for command, _ in calls if "--no-trunc" in command][0]
    assert "label=" + compose.LABEL + "=" + operator.nonce in filters


def test_build_receipt_accepts_canonical_frontend_nginx_with_actual_uid_probe(tmp_path, monkeypatch):
    from scripts import build_guarded_images
    identity = {"commit": "c" * 40, "tree": "d" * 40}
    monkeypatch.setattr(build_guarded_images, "source_identity", lambda *_: identity)
    images = {role: {"local_image_id": "sha256:" + str(index) * 64,
        "configured_user": "nginx" if role == "frontend" else f"{compose.UIDS[role]}:{compose.UIDS[role]}",
        "probe": {"uid": compose.UIDS[role], "owned_probe_retired": True}} for index, role in enumerate(compose.ROLES, 1)}
    receipt = {"schema": "skeleton.guarded-role-image-build.v1", "phase": "built-and-import-probed", "source": identity,
        "platform": "linux/amd64", "selected_roles": list(compose.ROLES), "images": images}
    receipt_path = tmp_path / "receipt.json"
    receipt_path.write_text(json.dumps(receipt))
    env_path = tmp_path / "images.env"
    env_path.write_text("".join("SKL_GUARDED_" + role.upper() + "_IMAGE=" + images[role]["local_image_id"] + "\n" for role in compose.ROLES))
    def inspect(reference):
        role = next(role for role in compose.ROLES if images[role]["local_image_id"] == reference)
        return {"Id": reference, "Config": {"User": images[role]["configured_user"]}}
    monkeypatch.setattr(compose, "inspect_image", inspect)
    observed, ids = compose.validate_build(tmp_path, "HEAD", env_path, receipt_path)
    assert observed == identity
    assert ids["frontend"] == images["frontend"]["local_image_id"]
    receipt["images"]["frontend"]["probe"]["uid"] = 0
    receipt_path.write_text(json.dumps(receipt))
    with pytest.raises(OperatorError, match="probe"):
        compose.validate_build(tmp_path, "HEAD", env_path, receipt_path)


def test_incomplete_private_phase_holds_without_overwriting(tmp_path):
    tmp_path.chmod(0o700)
    operator = _operator(tmp_path)
    marker = tmp_path / "phase-roles-started.json"
    marker.write_text(json.dumps({"nonce": operator.nonce, "phase": "roles"}))
    marker.chmod(0o600)
    with pytest.raises(OperatorError, match="audit"):
        installer._phase(operator, "roles", lambda: pytest.fail("uncertain role keys replaced"))
    assert not (tmp_path / "phase-roles-complete.json").exists()


@pytest.mark.parametrize("bootstrap_owner", [False, True])
def test_fresh_role_tree_uses_dns_independent_fingerprints_and_canonical_parsers(tmp_path, monkeypatch, bootstrap_owner):
    from dataclasses import asdict
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    from skeleton.persistence.source_writer_custody import SourceDeploymentBinding
    from skeleton.ai.runtime.inference.resident_gguf_batch import ResidentBatchPolicy
    from skeleton.ai.runtime.inference.reviewer_service import LocalReviewPolicy
    from skeleton.app.guarded_stack import GuardedEngineConfig, GuardedBackendRoleConfig
    from skeleton.context.instruction_policy import CHAT_EVIDENCE_POLICY
    operator = tmp_path / "operator"
    operator.mkdir(mode=0o700)
    fixture_roles = {}
    for name in ("reviewer_role", "engine_role", "backend_role"):
        fixture_roles[name] = tmp_path / name
        fixture_roles[name].mkdir(mode=0o700)
    binding = SourceDeploymentBinding("guarded-local-" + "a" * 32, 1, "guarded-local", "fixture_app", "fixture_memory", "fixture_epoch", "e" * 64).to_wire()
    identity = {"actor_id": "fixture@example.invalid", "tenant_id": "default", "context_id": "fixture-context",
        "source_authority_id": "fixture-source", "service_token": "s" * 48, "jwt_secret": "j" * 48,
        "master_secret": "m" * 48, "seal_secret": "z" * 48, "bootstrap_owner": bootstrap_owner}
    resident = asdict(ResidentBatchPolicy(1, 4096, 0, 3 * 1024**3, cpu_only=True, timeout_seconds=30, max_session_seconds=600))
    resident.pop("tuning")
    pins = {"resident_policy": resident, "models": {}}
    for profile, renderer in (("chat", "qwen3-completion-chat"), ("coding", "llama-completion-chat")):
        pins["models"][profile] = {"deployment_manifest": "/app/local-ai/" + profile + "/guarded-deployment.json",
            "deployment_manifest_sha256": "a" * 64, "server_path": "/app/local-ai/" + profile + "/runtime/llama-server",
            "server_sha256": "b" * 64, "runtime_libraries": {"libfixture.so": "c" * 64}, "rendering_profile": renderer,
            "model_digest": "d" * 64, "runtime_digest": "e" * 64, "tokenizer_digest": "f" * 64}
    documents = {"binding.json": binding, "identity.json": identity, "artifact-observation.json": pins,
        "source-principals.json": {"schema": "skeleton.guarded-source-principals.v2", "phase": "active", "binding": binding,
            "credentials": {role + "_uri": "mongodb://fixture:fixture@mongo-0:27017/?replicaSet=guarded-local" for role in ("engine", "backend")}}}
    for name, value in documents.items():
        (operator / name).write_text(json.dumps(value))
        (operator / name).chmod(0o600)
    actual_path = Path
    def remap(value):
        if value == "/run/operator":
            return operator
        if value == "/out":
            return tmp_path
        return actual_path(value)
    monkeypatch.setattr(roles, "Path", remap)
    monkeypatch.setattr(roles.os, "chown", lambda *_: None)
    from backend.core import auth_security
    monkeypatch.setitem(sys.modules, "auth_security", auth_security)
    request = {"bootstrap_owner": bootstrap_owner,
        "account": {"email": identity["actor_id"], "password": "fixture-explicit-owner-password-32"} if bootstrap_owner else None}
    receipt = roles.provision_roles(request)
    reviewer = json.loads((fixture_roles["reviewer_role"] / "reviewer.json").read_text())
    engine = json.loads((fixture_roles["engine_role"] / "engine.json").read_text())
    backend = json.loads((fixture_roles["backend_role"] / "backend.json").read_text())
    assert receipt["qualified"] is False
    assert reviewer["generator_uid"] == engine["expected_uid"] == 21028
    assert reviewer["expected_uid"] == 21027 and backend["expected_uid"] == 21029
    assert reviewer["host"] == engine["host"] == backend["host"] == "0.0.0.0"
    assert reviewer["port"] == 8463 and engine["port"] == backend["port"] == 8001
    cert = x509.load_pem_x509_certificate((fixture_roles["reviewer_role"] / "tls-cert.pem").read_bytes())
    assert cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(x509.DNSName) == ["local-reviewer"]
    client = x509.load_pem_x509_certificate((fixture_roles["engine_role"] / "tls-cert.pem").read_bytes())
    assert reviewer["policy"]["client_certificate_sha256"] == hashlib.sha256(client.public_bytes(serialization.Encoding.DER)).hexdigest()
    assert engine["reviewer"]["review_policy_sha256"] == LocalReviewPolicy.from_dict(reviewer["policy"]).digest
    assert engine["policy"]["instruction_policies"][1] == asdict(CHAT_EVIDENCE_POLICY)
    assert engine["environment"]["GF_SEAL_SECRET"] == backend["environment"]["GF_SEAL_SECRET"] == identity["seal_secret"]
    assert "SKELETON_MASTER_SECRET" not in engine["environment"]
    assert "GF_KEYHOLDER_SEED" not in engine["environment"]
    from backend.core.core_v1.keys import ACTIVE_ENV, KEYS_ENV, EnvKeyProvider
    private = backend["environment"]
    assert EnvKeyProvider(private).active_key_id() == private[ACTIVE_ENV]
    assert "SKELETON_BACKEND_CORE_OPERATOR" not in private
    assert "SKELETON_BACKEND_CORE_OPERATOR_TENANT" not in private
    public = json.dumps([engine, reviewer, receipt])
    for name in (KEYS_ENV, ACTIVE_ENV, "SKELETON_BACKEND_CORE_CURSOR_KEY"):
        assert name not in public and private[name] not in public
    assert identity["seal_secret"] not in json.dumps(reviewer)
    assert identity["seal_secret"] not in json.dumps(receipt)
    assert "GAMEFORGE_JWT_SECRET" not in engine["environment"]
    assert "GAMEFORGE_SEED_ADMIN_EMAIL" not in engine["environment"]
    assert "GAMEFORGE_SEED_ADMIN_PASSWORD" not in engine["environment"]
    assert receipt["bootstrap_owner_requested"] is bootstrap_owner
    assert "fixture-explicit-owner-password-32" not in json.dumps(receipt)
    if bootstrap_owner:
        assert backend["environment"]["GAMEFORGE_SEED_ADMIN_EMAIL"] == identity["actor_id"]
        assert backend["environment"]["GAMEFORGE_SEED_ADMIN_PASSWORD"] == request["account"]["password"]
    else:
        assert "GAMEFORGE_SEED_ADMIN_EMAIL" not in backend["environment"]
        assert "GAMEFORGE_SEED_ADMIN_PASSWORD" not in backend["environment"]
    assert (operator / "ca-key.pem").is_file()
    ca = x509.load_pem_x509_certificate((operator / "ca.pem").read_bytes())
    from cryptography.x509.oid import NameOID
    ca_label = ca.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value
    assert ca_label == "Skeleton local CA " + hashlib.sha256(binding["deployment_id"].encode()).hexdigest()[:40]
    assert len(ca_label.encode("utf-8")) <= 64
    for directory in fixture_roles.values():
        assert not (directory / "ca-key.pem").exists()
        assert all(path.stat().st_mode & 0o777 == 0o600 for path in directory.iterdir())
    monkeypatch.setattr(roles.os, "geteuid", lambda: 21028)
    assert GuardedEngineConfig.from_dict(engine).to_dict()["startup_scope"]["actor_id"] == identity["actor_id"]
    monkeypatch.setattr(roles.os, "geteuid", lambda: 21029)
    assert GuardedBackendRoleConfig.from_dict(backend).to_dict()["profile"] == "full-guarded-local"
    with pytest.raises(OperatorError, match="existing keys"):
        roles.provision_roles(request)


def test_operator_coordination_lock_excludes_concurrent_same_install(tmp_path):
    from scripts.guarded_operator import installation_lock
    tmp_path.chmod(0o700)
    with installation_lock(tmp_path, "a" * 32):
        with pytest.raises(OperatorError, match="active operator"):
            with installation_lock(tmp_path, "a" * 32):
                pytest.fail("concurrent operator entered")
    with installation_lock(tmp_path, "a" * 32):
        pass
    with pytest.raises(OperatorError, match="identity differs"):
        with installation_lock(tmp_path, "b" * 32):
            pytest.fail("foreign operator identity entered")


def test_linux_godot_archive_pin_is_canonical_and_rejects_wrong_bytes(tmp_path):
    canonical = Path("scripts/windows/SkeletonFirstInstall.psm1").read_text()
    assert artifacts.GODOT_SHA512 in canonical
    assert artifacts.GODOT_ARCHIVE in canonical
    assert artifacts.GODOT_BINARY.endswith("linux.x86_64")
    (tmp_path / artifacts.GODOT_ARCHIVE).write_bytes(b"fixture wrong archive, never a real tool")
    with pytest.raises(OperatorError, match="canonical Windows installer SHA512 pin"):
        artifacts.inspect_godot_cache(tmp_path)


def test_operator_instruction_bytes_match_canonical_application_policy():
    source = Path("backend/routes/ai.py").read_bytes()
    installer._policy_bytes(source)
    changed = source.replace(b'policy_id="backend.ai.chat.jeeves"', b'policy_id="foreign.policy"')
    with pytest.raises(OperatorError, match="policy bytes"):
        installer._policy_bytes(changed)


def test_explicit_owner_uses_existing_strong_paired_credential_policy():
    from backend.core.auth_security import resolve_seed_admin
    account = {"email": "fixture@example.invalid", "password": "fixture-owner-password-strong-32"}
    assert roles.owner_seed_environment(account, False, resolver=lambda _: pytest.fail("default flag seeded an owner")) == {}
    assert roles.owner_seed_environment(account, True, resolver=resolve_seed_admin) == {
        "GAMEFORGE_SEED_ADMIN_EMAIL": account["email"], "GAMEFORGE_SEED_ADMIN_PASSWORD": account["password"]}
    with pytest.raises(OperatorError, match="existing auth owner's policy"):
        roles.owner_seed_environment(dict(account, password="8charsok"), True, resolver=resolve_seed_admin)
    with pytest.raises(OperatorError, match="boolean"):
        roles.owner_seed_environment(account, 1, resolver=resolve_seed_admin)


def test_bootstrap_owner_choice_is_create_only_and_cannot_change_on_resume(tmp_path, monkeypatch):
    from types import SimpleNamespace
    account = tmp_path / "account.json"
    account.write_text(json.dumps({"email": "fixture@example.invalid", "password": "fixture-owner-password-strong-32"}))
    account.chmod(0o600)
    args = SimpleNamespace(operator_root=tmp_path / "private-operator", account_file=account,
        repository=Path.cwd(), bootstrap_owner=True)
    source = {"commit": "c" * 40, "tree": "d" * 40}
    images = {role: "sha256:" + "b" * 64 for role in compose.ROLES}
    monkeypatch.setattr(installer, "_source_bytes", lambda *_: b"# explicit fixture public source\n")
    state = installer._new_root(args, source, images, {}, {})
    assert state["bootstrap_owner"] is True
    public_observation = (args.operator_root / "installation.json").read_text()
    assert "fixture-owner-password-strong-32" not in public_observation
    assert installer._load_root(args, source, images, {}, {}) == state
    args.bootstrap_owner = False
    with pytest.raises(OperatorError, match="identity differs"):
        installer._load_root(args, source, images, {}, {})
    args.operator_root = tmp_path / "weak-owner-must-not-create"
    args.bootstrap_owner = True
    account.write_text(json.dumps({"email": "fixture@example.invalid", "password": "8charsok"}))
    with pytest.raises(OperatorError, match="existing auth owner's policy"):
        installer._new_root(args, source, images, {}, {})
    assert not args.operator_root.exists()


def test_owner_login_reobserves_actual_admin_default_tenant_and_only_exact_signup_duplicate(monkeypatch):
    account = {"email": "fixture@example.invalid", "password": "fixture-owner-password-strong-32"}
    token = "fixture-real-route-token-" + "a" * 32
    calls = []
    responses = iter([(401, {}), (400, {"detail": "Email already registered"}),
        (200, {"access_token": token, "role": "admin"}),
        (200, {"authenticated": True, "user": {"email": account["email"], "tenant_id": "default", "role": "admin", "disabled": False}})])
    def http(origin, path, **kwargs):
        calls.append(path)
        return next(responses)
    monkeypatch.setattr(installer, "_http", http)
    assert installer._authenticate_account("http://127.0.0.1:8001", account, True) == (token, "admin")
    assert calls == ["/api/auth/login", "/api/auth/register", "/api/auth/login", "/api/auth/me"]
    for refusal in ({"detail": "different rejection"}, {"detail": "Email already registered", "extra": True}):
        replies = iter([(401, {}), (400, refusal)])
        monkeypatch.setattr(installer, "_http", lambda *_args, **_kwargs: next(replies))
        with pytest.raises(OperatorError, match="authentication/onboarding held"):
            installer._authenticate_account("http://127.0.0.1:8001", account, True)


@pytest.mark.parametrize("change", [{"role": "viewer"}, {"role": "editor"}, {"tenant_id": "foreign"}, {"email": "other@example.invalid"}, {"disabled": True}])
def test_bootstrap_owner_never_trusts_jwt_role_without_actual_me_identity(change):
    account = {"email": "fixture@example.invalid", "password": "fixture-owner-password-strong-32"}
    user = {"email": account["email"], "tenant_id": "default", "role": "admin", "disabled": False, **change}
    with pytest.raises(OperatorError, match="requested owner role"):
        installer._assert_account_identity({"authenticated": True, "user": user}, account, True)


def test_bootstrap_owner_cli_is_explicit_and_defaults_false(monkeypatch, capsys):
    monkeypatch.setattr(installer.sys, "version_info", (3, 11, 0))
    choices = []
    monkeypatch.setattr(installer, "install", lambda args: choices.append(args.bootstrap_owner) or {"qualified": False})
    arguments = ["--images-env", "fixture.env", "--build-receipt", "fixture.json", "--operator-root", "fixture-root",
        "--cache-root", "fixture-cache", "--embedding-cache-root", "fixture-embedding", "--account-file", "fixture-account.json"]
    assert installer.main(arguments) == 0
    assert installer.main([*arguments, "--bootstrap-owner"]) == 0
    assert choices == [False, True]
    assert "qualified" in capsys.readouterr().out


@pytest.mark.parametrize("target", ["ssh://remote", "tcp://remote:2375", "npipe:////host/pipe/docker",
                                     "npipe:////./pipe/", "unix:////remote/socket", None])
def test_local_host_cannot_mask_remote_or_ambiguous_docker_context(target, monkeypatch):
    monkeypatch.setenv("DOCKER_HOST", "unix:///var/run/docker.sock")
    monkeypatch.setenv("DOCKER_CONTEXT", "selected")
    commands = []

    def observe(command):
        commands.append(command)
        return [{"Endpoints": {"docker": {"Host": target}}}]

    monkeypatch.setattr(compose, "json_run", observe)
    with pytest.raises(OperatorError, match="local native Docker"):
        with compose.local_session():
            pytest.fail("must not contact the unverified daemon")
    assert commands == [["docker", "context", "inspect"]]


@pytest.mark.parametrize("endpoint", ["unix:///var/run/docker.sock", "npipe:////./pipe/dockerDesktopLinuxEngine"])
def test_session_pins_local_socket_for_every_child_only(endpoint, tmp_path, monkeypatch):
    import os
    from types import SimpleNamespace
    operator = _operator(tmp_path)
    captures = []
    monkeypatch.setenv("DOCKER_CONTEXT", "active")
    monkeypatch.setenv("COMPOSE_REMOVE_ORPHANS", "1")
    monkeypatch.setattr(compose, "_local_endpoint", lambda: endpoint)

    def capture(command, **kwargs):
        captures.append(kwargs["env"])
        return SimpleNamespace(poll=lambda: 0, returncode=0)

    monkeypatch.setattr(subprocess, "Popen", capture)
    with compose.local_session():
        monkeypatch.setenv("DOCKER_CONTEXT", "changed")
        compose.run(["docker", "info"])
        operator.compose("stop", "frontend")
    assert all(env["DOCKER_HOST"] == endpoint and "DOCKER_CONTEXT" not in env for env in captures)
    assert captures[1]["COMPOSE_REMOVE_ORPHANS"] == "0"
    assert os.environ["DOCKER_CONTEXT"] == "changed" and os.environ["COMPOSE_REMOVE_ORPHANS"] == "1"
    assert compose._LOCAL_ENDPOINT.get() is None


def test_actual_compose_render_ignores_ambient_image_volume_port_and_profile_overrides(tmp_path, monkeypatch):
    import shutil
    if not shutil.which("docker"):
        pytest.skip("requires Docker Compose CLI for daemon-free rendering")
    operator = _operator(tmp_path)
    (tmp_path / "guarded-images.env").write_bytes(installer._images_env(operator.state["images"]))
    (tmp_path / "operator.env").write_bytes(installer._operator_env(operator.state))
    (tmp_path / "operator.compose.json").write_text(json.dumps(compose.override_model(
        operator.nonce, operator.state["source"]["commit"], operator.volumes)))
    monkeypatch.setenv("SKL_GUARDED_NATIVE_DIR", "/foreign/bind")
    monkeypatch.setenv("SKL_GUARDED_BACKEND_ROLE_VOLUME", "foreign-volume")
    monkeypatch.setenv("SKL_GUARDED_BACKEND_IMAGE", "foreign-image")
    monkeypatch.setenv("COMPOSE_PROFILES", "invalid profile value")
    monkeypatch.setenv("BACKEND_PORT", "8991")
    monkeypatch.setenv("FRONTEND_PORT", "3355")
    monkeypatch.setenv("SKELETON_PORT", "8992")
    model = json.loads(operator.compose("config", "--format", "json"))
    assert set(model["services"]) == set(compose.SERVICES)
    for name, service in model["services"].items():
        expected = ("5m0s", "5m", "300s") if name in ("skeleton", "backend", "local-reviewer") else ("2m0s", "2m", "120s")
        assert service["stop_grace_period"] in expected
    backend = model["services"]["backend"]
    assert backend["image"] == operator.state["images"]["backend"]
    assert model["volumes"]["backend_role"]["name"] == operator.volumes["backend_role"]
    assert next(mount for mount in backend["volumes"] if mount["target"] == "/app/local-ai")["type"] == "volume"
    for service, port in (("backend", 8001), ("frontend", 3000), ("skeleton", 8010)):
        published = model["services"][service]["ports"][0]
        assert int(published["published"]) == port and published["host_ip"] == "127.0.0.1"
