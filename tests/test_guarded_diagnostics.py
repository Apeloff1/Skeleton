"""Host-side diagnostic admission and public output, using isolated job doubles."""
import json
from types import SimpleNamespace

import pytest

from scripts import manage_guarded_local as manager
from scripts.guarded_operator import OperatorError


@pytest.fixture
def deployment(monkeypatch, tmp_path):
    migration = dict(schema="skeleton.guarded-install-migration-receipt.v2",
                     install_nonce="local", replica_set_id="1"*24, binding_sha256="a"*64,
                     scoped_principals_authenticated=True)
    roles = dict(schema="skeleton.guarded-operator-roles.v1", qualified=False,
                 ca_private_key_mounted_in_consumer=False)
    records = {f"phase-{key}-complete.json": dict(phase=key, nonce="local", observation=obs)
               for key, obs in (("mongo", {"migration": migration}), ("roles", roles))}
    records["replica-set-identity.json"] = dict(nonce="local", replica_set_id="1"*24)
    states = {f"mongo-{i}": dict(id=str(i)*64, Running=True, Pid=i+1, StartedAt="initial")
              for i in range(3)}
    monkeypatch.setattr(manager.installer, "_read_owned", lambda path: records[path.name])
    monkeypatch.setattr(manager, "_containers", lambda op: states)
    monkeypatch.setattr(manager.mongo, "wait_authenticated_members", lambda execute: None)
    monkeypatch.setattr(manager.mongo, "initialize_replica",
                        lambda execute, expected_replica_set_id: SimpleNamespace(
                            to_wire=lambda: {"replica_set_id": expected_replica_set_id}))
    backend = dict(schema="skeleton.guarded-role-primary.v1", code="primary_observed", role="backend",
                   binding_sha256="a"*64, primary_sha256="b"*64, principal_sha256="c"*64,
                   observation_sha256="d"*64, observed_at_ms=1234,
                   guarded_local_ai_ready=False, writes_performed=False)
    counts = dict(schema="skeleton.guarded-actor-epoch-inventory.v1", limit=4, scanned=4,
                  invalid_source_rows=0, actors=2, stable=2, missing=0, unstable=0,
                  invalid_epochs=0, truncated=False, complete=True, writes_performed=False,
                  guarded_local_ai_ready=False, migration_authorized=False,
                  writer_quiescence_verified=False)
    calls = []

    def job(code, **options):
        assert code == manager._SOURCE_DIAGNOSTIC
        calls.append(options)
        if options["data"]["role"] == "backend":
            return backend
        return {"same_primary_observed": True, "inventory": counts}

    return SimpleNamespace(root=tmp_path, nonce="local", project="isolated",
        volumes={"backend_role": "one", "engine_role": "two"},
        state={"images": {"backend": "image-b", "engine": "image-e"}}, job=job,
        calls=calls, backend=backend, counts=counts, states=states, records=records,
        roles=roles, migration=migration)


def test_scoped_roles_and_public_projection(deployment):
    deployment.counts["private"] = "sensitive"
    report = manager.diagnose(deployment, limit=4)
    assert report["status"] == "observed" and report["stable"] == report["actors"] == 2
    assert not any(report[k] for k in ("ready", "writes_performed", "guarded_local_ai_ready",
                                       "migration_authorized", "writer_quiescence_verified"))
    assert "sensitive" not in json.dumps(report) and "sha256" not in json.dumps(report)
    assert len(deployment.calls) == 2
    for job, role, volume, uid, image in (
            (deployment.calls[0], "backend", "one", 21029, "image-b"),
            (deployment.calls[1], "engine", "two", 21028, "image-e")):
        assert job["mounts"] == [(volume, "/run/skeleton", True, "volume")]
        assert job["user"] == f"{uid}:{uid}" and job["image"] == image
        assert job["network"] == "isolated_guarded"
        assert job["data"] == dict(role=role, expected_binding="a"*64, limit=4,
                                   backend=None if role == "backend" else deployment.backend)


@pytest.mark.parametrize("field", ["missing", "unstable", "invalid_epochs", "truncated", "invalid_source_rows"])
def test_review_even_when_an_inventory_is_complete(deployment, field):
    counts = deployment.counts
    if field in ("truncated", "invalid_source_rows"):
        counts.update(dict.fromkeys(("actors", "stable", "missing", "unstable", "invalid_epochs")))
        counts[field] = True if field == "truncated" else 1
    else:
        counts.update(stable=1)
        counts[field] = 1
    counts["complete"] = field in ("missing", "unstable")
    assert manager.diagnose(deployment, limit=4)["status"] == "review"


@pytest.mark.parametrize("change", [dict(scanned=5), dict(stable=True), dict(actors=3), dict(limit=7),
    dict(complete=False), dict(truncated=True), dict(invalid_source_rows=1), dict(migration_authorized=True)])
def test_reject_misleading_result(deployment, change):
    deployment.counts.update(change)
    with pytest.raises(OperatorError):
        manager.diagnose(deployment, limit=4)


@pytest.mark.parametrize("change", [dict(secret="private"), dict(principal_sha256="private"),
                                   dict(writes_performed=True), dict(binding_sha256="e"*64)])
def test_never_relay_unexpected_backend_data(deployment, change):
    deployment.backend.update(change)
    with pytest.raises(OperatorError):
        manager.diagnose(deployment, limit=4)
    assert len(deployment.calls) == 1


@pytest.mark.parametrize("target,change", [
    ("roles", dict(qualified=True)), ("roles", dict(ca_private_key_mounted_in_consumer=True)),
    ("migration", dict(replica_set_id="2"*24)), ("migration", dict(install_nonce="other")),
    ("migration", dict(scoped_principals_authenticated=False))])
def test_no_jobs_without_custody(deployment, target, change):
    getattr(deployment, target).update(change)
    with pytest.raises(OperatorError):
        manager.diagnose(deployment, limit=4)
    assert not deployment.calls


@pytest.mark.parametrize("change", [dict(id="a"*64), dict(Pid=5), dict(StartedAt="later"), dict(Paused=True)])
def test_member_change_suppresses_success(deployment, change):
    run = deployment.job
    def replace(*args, **kwargs):
        deployment.states["mongo-2"].update(change)
        return run(*args, **kwargs)
    deployment.job = replace
    with pytest.raises(OperatorError):
        manager.diagnose(deployment, limit=4)


def test_null_identity_cannot_enter_replica_initialization(deployment, monkeypatch):
    deployment.records["replica-set-identity.json"]["replica_set_id"] = None
    monkeypatch.setattr(manager.mongo, "wait_authenticated_members", lambda _: pytest.fail("no exec"))
    with pytest.raises(OperatorError):
        manager.diagnose(deployment, limit=4)


@pytest.mark.parametrize("status,code", [("observed", 0), ("review", 2), ("held", 2)])
def test_diagnostic_cli(monkeypatch, capsys, status, code):
    def manage(args):
        assert args.limit == 4 and args.command == "diagnose"
        if status == "held":
            raise OperatorError("private details")
        return {"status": status}
    monkeypatch.setattr(manager, "manage", manage)
    paths = ["--images-env", "i", "--build-receipt", "b", "--operator-root", "o"]
    assert manager.main(["diagnose", "--limit", "4", *paths]) == code
    output = capsys.readouterr().out
    assert json.loads(output)["status"] == status and "private details" not in output
    for command, limit in (("diagnose", "0"), ("diagnose", "10001"), ("start", "1")):
        with pytest.raises(SystemExit):
            manager.main([command, "--limit", limit, *paths])
