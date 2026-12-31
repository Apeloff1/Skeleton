"""Daily readiness requires actual installation observations and the same live processes."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from scripts import manage_guarded_local as lifecycle
from scripts.guarded_operator import OperatorError, compose


@pytest.fixture
def installed(monkeypatch, tmp_path):
    nonce = "a" * 32
    role_receipt = dict(schema="skeleton.guarded-operator-roles.v1", qualified=False,
                        ca_private_key_mounted_in_consumer=False, bootstrap_owner_requested=True)
    migration = dict(schema="skeleton.guarded-install-migration-receipt.v2", install_nonce=nonce,
                     replica_set_id="1" * 24, binding_sha256="b" * 64,
                     scoped_principals_authenticated=True)
    activation = dict(frontend_shell_sha256="f" * 64, browser_journey_qualified=False,
                      source_first_phase="source-ready", chosen_account_authenticated_and_onboarded=True,
                      backend_ready_observed=True, engine_ready_observed=True,
                      bootstrap_owner_requested=True, bootstrap_owner_authenticated=True,
                      authenticated_role="admin", full_stack_qualified=False)
    chat = dict(phase="completed", persisted=True, replay_verified=True)
    verification = dict(authenticated_chat=chat, current_full_guarded_ready=True, full_stack_qualified=False)
    phases = dict(mongo={"migration": migration}, roles=role_receipt, activate=activation, verify=verification)
    retained = {f"phase-{phase}-complete.json": dict(nonce=nonce, phase=phase, observation=receipt)
                for phase, receipt in phases.items()}
    retained["replica-set-identity.json"] = dict(nonce=nonce, replica_set_id="1" * 24)
    for name in retained:
        (tmp_path / name).touch(mode=0o600)
    monkeypatch.setattr(lifecycle.installer, "_read_owned", lambda path: deepcopy(retained[path.name]))

    states = {service: dict(id=f"{n:064x}", Running=True, Pid=n + 100, ExitCode=0,
                            StartedAt="2026-12-31T01:00:00Z")
              for n, service in enumerate(compose.SERVICES)}
    source = dict(binding_sha256="b" * 64, session_sha256="c" * 64, status="active", writing_absent=True)
    jobs = []

    def probe(code, **options):
        jobs.append(options)
        return deepcopy(source)

    op = SimpleNamespace(
        root=tmp_path, nonce=nonce, state=dict(bootstrap_owner=True, images=dict(engine="engine")),
        volumes=dict(engine_role="isolated-engine"), project="fixture", job=probe,
        compose=lambda *args, **kwargs: pytest.fail("must not restart an active service"),
    )
    monkeypatch.setattr(lifecycle, "_containers", lambda _: deepcopy(states))
    monkeypatch.setattr(lifecycle, "_observe_replica", lambda _: dict(replica_set_id="1" * 24))
    monkeypatch.setattr(lifecycle, "_ready", lambda: True)
    monkeypatch.setattr(lifecycle.installer, "_wait_frontend",
                        lambda deadline: dict(frontend_shell_sha256="f" * 64, browser_journey_qualified=False))
    return SimpleNamespace(operator=op, states=states, source=source, jobs=jobs, phases=phases, chat=chat,
                           migration=migration, retained=retained)


@pytest.mark.parametrize("owner", [True, False])
def test_existing_login_and_owner_receipts_both_supported(installed, owner):
    installed.operator.state["bootstrap_owner"] = owner
    installed.phases["roles"]["bootstrap_owner_requested"] = owner
    installed.phases["activate"].update(bootstrap_owner_requested=owner,
                                         bootstrap_owner_authenticated=owner,
                                         authenticated_role="admin" if owner else "viewer")
    result = lifecycle.status(installed.operator)
    assert result["ready"] and not result["browser_journey_qualified"]
    assert len(installed.jobs) == 1
    assert installed.jobs[0]["mounts"] == [("isolated-engine", "/run/skeleton", True, "volume")]


@pytest.mark.parametrize("phase", ["roles", "mongo", "activate", "verify"])
def test_empty_completion_observation_cannot_admit_start_or_status(installed, phase):
    installed.phases[phase].clear()
    with pytest.raises(OperatorError):
        lifecycle._completed(installed.operator)
    assert lifecycle.status(installed.operator)["ready"] is False
    assert not installed.jobs


@pytest.mark.parametrize("phase,key,value", [
    ("roles", "bootstrap_owner_requested", False),
    ("roles", "ca_private_key_mounted_in_consumer", True),
    ("activate", "authenticated_role", "viewer"),
    ("activate", "chosen_account_authenticated_and_onboarded", 1),
    ("activate", "engine_ready_observed", False),
    ("activate", "frontend_shell_sha256", None),
    ("verify", "current_full_guarded_ready", False),
    ("verify", "full_stack_qualified", True),
    ("verify", "authenticated_chat", {"phase": "completed", "persisted": True, "replay_verified": 1}),
])
def test_phase_flags_are_checked_before_readiness(installed, phase, key, value):
    installed.phases[phase][key] = value
    with pytest.raises(OperatorError):
        lifecycle._completed(installed.operator)
    assert not installed.jobs


def test_previous_replica_receipt_denies_stale_installation(installed):
    installed.migration["replica_set_id"] = "2" * 24
    with pytest.raises(OperatorError, match="deployment"):
        lifecycle._completed(installed.operator)
    assert not installed.jobs


@pytest.mark.parametrize("change", [
    dict(binding_sha256="e" * 64), dict(session_sha256="invalid"),
    dict(writing_absent=1), dict(unexpected="private"),
])
def test_wrong_source_or_unexpected_fields_never_surface_in_receipts(installed, change):
    installed.source.update(change)
    report = lifecycle.status(installed.operator)
    assert report["ready"] is False and report["status"] == "held"
    assert "private" not in str(report)
    with pytest.raises(OperatorError, match="installed deployment"):
        lifecycle.start(installed.operator)


@pytest.mark.parametrize("service", ["mongo-1", "backend", "skeleton", "local-reviewer", "frontend"])
@pytest.mark.parametrize("when", ["frontend", "source"])
def test_restart_in_same_container_invalidates_status_and_reopen(installed, monkeypatch, service, when):
    # A reused PID still identifies a new process when StartedAt changes.
    state = installed.states[service]
    target = lifecycle.installer if when == "frontend" else installed.operator
    method = "_wait_frontend" if when == "frontend" else "job"
    original = getattr(target, method)

    def changing(*args, **kwargs):
        state["StartedAt"] = state["StartedAt"] + "-changed"
        return original(*args, **kwargs)

    monkeypatch.setattr(target, method, changing)
    result = lifecycle.status(installed.operator)
    assert result["ready"] is False and result["status"] == "held"
    assert all(result["services"].values())
    with pytest.raises(OperatorError, match="changed during admission"):
        lifecycle.start(installed.operator)


def test_readiness_loss_while_frontend_loads_holds_active_services(installed, monkeypatch):
    ready = iter([True, False, True, False])
    monkeypatch.setattr(lifecycle, "_ready", lambda: next(ready))
    assert lifecycle.status(installed.operator)["ready"] is False
    with pytest.raises(OperatorError, match="readiness changed"):
        lifecycle.start(installed.operator)
    assert not installed.jobs


def test_new_processes_must_survive_the_cold_start_shell_check(installed, monkeypatch):
    installed.source.update(status="closed")
    for state in installed.states.values():
        state.update(Running=False, Pid=0)

    def start(*args, **kwargs):
        assert args[0] == "start"
        for service in args[1:]:
            installed.states[service].update(Running=True, Pid=100, StartedAt="2026-12-31T02:00:00Z")
            if service == "backend":
                installed.source.update(status="active", session_sha256="d" * 64)

    installed.operator.compose = start
    monkeypatch.setattr(lifecycle.installer, "_wait_http", lambda *args: {})
    monkeypatch.setattr(lifecycle.installer, "_wait_frontend",
                        lambda _: installed.states["backend"].update(Pid=999) or {})
    with pytest.raises(OperatorError, match="changed during admission"):
        lifecycle.start(installed.operator)
