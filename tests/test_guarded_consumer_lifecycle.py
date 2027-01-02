"""Deployment lifecycle fixtures; no model or physical Docker qualification."""
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
import subprocess
import sys

import pytest

from scripts import manage_guarded_local as lifecycle
from scripts.guarded_operator import OperatorError, compose


@pytest.fixture
def configured(monkeypatch):
    states = {name: {'id': str(index) * 64, 'Running': True, 'Pid': 100 + index,
        'ExitCode': 0, 'OOMKilled': False, 'Error': '', 'StartedAt': '2026-12-11T00:00:00Z'}
        for index, name in enumerate(compose.SERVICES, 1)}
    calls = []
    def command(*args, **kwargs):
        calls.append(args)
        if args[0] == 'stop':
            name = args[-1]
            states[name].update(Running=False, Pid=0,
                ExitCode=143 if name in lifecycle.SUPERVISED else 0)
        if args[0] == 'start':
            for name in args[1:]:
                states[name].update(Running=True, Pid=100, ExitCode=0)
    operator = SimpleNamespace(compose=command, verify_custody=lambda: None)
    monkeypatch.setattr(lifecycle, '_containers', lambda op: deepcopy(states))
    monkeypatch.setattr(lifecycle, '_observe_replica', lambda op: {'replica_set_id': 'retained'})
    monkeypatch.setattr(lifecycle, '_ready', lambda: False)
    monkeypatch.setattr(lifecycle.installer, '_wait_http', lambda *args: {'source_ready': True})
    monkeypatch.setattr(lifecycle.installer, '_wait_frontend', lambda *args: {'browser_journey_qualified': False})
    return operator, states, calls


def source(status='active', session='a', writing_absent=True):
    return {'binding_sha256': 'b' * 64, 'session_sha256': session * 64,
        'status': status, 'writing_absent': writing_absent}


def test_real_stdlib_only_help_does_not_require_runtime_or_account():
    result = subprocess.run([sys.executable, '-S', 'scripts/manage_guarded_local.py', '--help'],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
    assert result.returncode == 0
    assert b'--operator-root' in result.stdout
    assert b'--account-file' not in result.stdout and b'--cache-root' not in result.stdout


def test_different_repository_cannot_validate_bytes_for_loaded_operator(tmp_path):
    args = SimpleNamespace(repository=tmp_path, operator_root=tmp_path / 'absent-private-root')
    with pytest.raises(OperatorError, match='executed committed repository'):
        lifecycle.manage(args)
    assert list(tmp_path.iterdir()) == []


def test_start_requires_all_completed_phases_without_regenerating(tmp_path):
    op = SimpleNamespace(root=tmp_path, nonce='a' * 32)
    with pytest.raises(OperatorError, match='completed installation'):
        lifecycle._completed(op)
    assert list(tmp_path.iterdir()) == []


def test_start_orders_sources_before_engine_and_requires_fresh_session(configured, monkeypatch):
    op, states, calls = configured
    for value in states.values():
        value.update(Running=False, Pid=0)
    observations = iter([source('closed', 'a'), source('active', 'c')])
    monkeypatch.setattr(lifecycle, '_source_observation', lambda op: next(observations))
    result = lifecycle.start(op)
    assert result['ready'] is True
    assert calls == [('start', 'mongo-0', 'mongo-1', 'mongo-2'),
        ('start', 'local-reviewer', 'chroma', 'backend'), ('start', 'skeleton'), ('start', 'frontend')]
    assert result['prior_source_session_observed']['status'] == 'closed'
    assert result['source_session_observed']['session_sha256'] != result['prior_source_session_observed']['session_sha256']


def test_start_holds_prior_active_writer_before_starting_backend(configured, monkeypatch):
    op, states, calls = configured
    states['backend'].update(Running=False, Pid=0)
    monkeypatch.setattr(lifecycle, '_source_observation', lambda op: source())
    with pytest.raises(OperatorError, match='prior source writer'):
        lifecycle.start(op)
    assert calls == [('start', 'mongo-0', 'mongo-1', 'mongo-2')]


def test_start_does_not_replace_missing_container_or_forced_exit(configured):
    op, states, calls = configured
    states['backend'].update(Running=False, Pid=0, ExitCode=137)
    with pytest.raises(OperatorError, match='uncertain prior'):
        lifecycle.start(op)
    assert calls == []
    del states['backend']
    with pytest.raises(OperatorError, match='original completed'):
        lifecycle.start(op)
    assert calls == []


def test_stop_proves_same_source_closed_before_stopping_mongo(configured, monkeypatch):
    op, states, calls = configured
    observations = iter([source('active'), source('closed')])
    monkeypatch.setattr(lifecycle, '_source_observation', lambda op: next(observations))
    result = lifecycle.stop(op)
    assert [call[-1] for call in calls] == ['frontend', 'skeleton', 'backend', 'local-reviewer', 'chroma', 'mongo-0', 'mongo-1', 'mongo-2']
    assert result['physical_containers_stopped'] is True
    assert result['internal_engine_drain_independently_qualified'] is False
    assert result['exit_codes']['backend'] == 143
    assert all(value['Running'] is False for value in states.values())


def test_stop_preserves_compose_drain_deadlines_and_waits_for_cli(configured):
    yaml = pytest.importorskip('yaml')
    services = yaml.safe_load((lifecycle.ROOT / 'docker-compose.guarded.yml').read_text(encoding='utf-8'))['services']
    operator, states, calls = configured
    original = operator.compose
    timeouts = {}

    def capture(*args, timeout):
        timeouts[args[-1]] = timeout
        original(*args, timeout=timeout)

    operator.compose = capture
    for name in compose.SERVICES:
        grace = 300 if name in ('skeleton', 'backend', 'local-reviewer') else 120
        assert services[name]['stop_grace_period'] == f'{grace}s'
        lifecycle._stop_service(operator, name, deepcopy(states))
        assert calls[-1] == ('stop', '--timeout', str(grace), name)
        assert timeouts[name] > grace


@pytest.mark.parametrize('after', [source('active'), source('closed', 'c'), source('closed', writing_absent=False)])
def test_uncertain_source_close_keeps_reviewer_and_mongo_available(configured, monkeypatch, after):
    op, states, calls = configured
    observations = iter([source(), after])
    monkeypatch.setattr(lifecycle, '_source_observation', lambda op: next(observations))
    with pytest.raises(OperatorError, match='writer did not close'):
        lifecycle.stop(op)
    assert [call[-1] for call in calls] == ['frontend', 'skeleton', 'backend']
    assert states['mongo-0']['Running'] and states['local-reviewer']['Running']


def test_partial_mongo_only_installation_stops_without_fabricated_source_closure(configured, monkeypatch):
    op, states, calls = configured
    for name in list(states):
        if not name.startswith('mongo-'):
            del states[name]
    monkeypatch.setattr(lifecycle, '_source_observation', lambda op: pytest.fail('no writer existed'))
    result = lifecycle.stop(op)
    assert result['physical_containers_stopped']
    assert result['source_session_closed'] is None
    assert [call[-1] for call in calls] == ['mongo-0', 'mongo-1', 'mongo-2']


def test_already_stopped_reports_absence_without_source_or_restart_claim(configured):
    op, states, calls = configured
    for state in states.values():
        state.update(Running=False, Pid=0)
    result = lifecycle.stop(op)
    assert result['already_stopped'] and result['source_session_closure_observed'] is False
    assert calls == []


def test_forced_stop_is_held_and_later_services_are_not_touched(configured, monkeypatch):
    op, states, calls = configured
    monkeypatch.setattr(lifecycle, '_source_observation', lambda op: source())
    original = op.compose
    def force(*args, **kwargs):
        original(*args, **kwargs)
        if args[-1] == 'skeleton':
            states['skeleton']['ExitCode'] = 137
    op.compose = force
    with pytest.raises(OperatorError, match='exact service exit'):
        lifecycle.stop(op)
    assert [call[-1] for call in calls] == ['frontend', 'skeleton']
    assert states['backend']['Running']


def test_daily_identity_admission_needs_no_download_or_account_paths(tmp_path, monkeypatch):
    import json
    nonce = 'a' * 32
    source_identity = {'commit': 'c' * 40, 'tree': 'd' * 40}
    images = {role: 'sha256:' + 'b' * 64 for role in compose.ROLES}
    state = {'schema': lifecycle.installer.SCHEMA, 'nonce': nonce, 'source': source_identity,
        'images': images, 'volumes': compose.volume_names(nonce), 'cache': {'retained': 'snapshot'},
        'embedding_cache': {'retained': 'snapshot'}, 'actor_sha256': 'e' * 64,
        'profile': 'full-guarded-local', 'readiness_qualified': False, 'bootstrap_owner': True}
    args = SimpleNamespace(repository=tmp_path, source_ref='c' * 40, images_env=tmp_path/'public-images.env',
        build_receipt=tmp_path/'build.json', operator_root=tmp_path)
    monkeypatch.setattr(compose, 'inspect_daemon', lambda: {})
    monkeypatch.setattr(compose, 'validate_build', lambda *args: (source_identity, images))
    monkeypatch.setattr(compose.DockerOperator, 'verify_custody', lambda self: {})
    monkeypatch.setattr(lifecycle.installer, '_source_bytes', lambda *args: b'public committed fixture')
    monkeypatch.setattr(lifecycle.installer, '_policy_bytes', lambda *args: None)
    for name, value in {'guarded-images.env': lifecycle.installer._images_env(images),
            'operator.env': lifecycle.installer._operator_env(state),
            'operator.compose.json': json.dumps(compose.override_model(nonce, source_identity['commit'], state['volumes'])).encode()}.items():
        path = tmp_path/name
        path.write_bytes(value)
        path.chmod(0o600)
    assert lifecycle._load_existing(args, state).nonce == nonce
    (tmp_path/'operator.env').write_bytes(b'CHANGED=1\n')
    with pytest.raises(OperatorError, match='Compose inputs changed'):
        lifecycle._load_existing(args, state)


@pytest.mark.parametrize("state", [
    {"ExitCode": 137}, {"ExitCode": False}, {"OOMKilled": True}, {"Pid": 123},
    {"Dead": True}, {"Restarting": True}, {"Error": "failed"},
])
def test_stop_cannot_clear_a_prior_forced_or_uncertain_exit(configured, state):
    operator, states, commands = configured
    for value in states.values():
        value.update(Running=False, Pid=0)
    states["backend"].update(state)
    with pytest.raises(OperatorError, match="uncertain prior"):
        lifecycle.stop(operator)
    assert commands == []


def test_stop_rechecks_earlier_exits_at_the_end_of_shutdown(configured, monkeypatch):
    operator, states, commands = configured
    observations = iter([source(), source("closed")])
    monkeypatch.setattr(lifecycle, "_source_observation", lambda op: next(observations))
    original = operator.compose

    def stop(*args, **kwargs):
        original(*args, **kwargs)
        if args[-1] == "mongo-2":
            states["frontend"].update(Running=True, Pid=876)

    operator.compose = stop
    with pytest.raises(OperatorError, match="during shutdown"):
        lifecycle.stop(operator)
    assert commands[-1][-1] == "mongo-2"


def test_repeat_start_observes_current_replica_and_writer_without_restart(configured, monkeypatch):
    operator, states, commands = configured
    monkeypatch.setattr(lifecycle, "_ready", lambda: True)
    monkeypatch.setattr(lifecycle, "_source_observation", lambda op: source())
    receipt = lifecycle.start(operator)
    assert receipt["already_started"]
    assert receipt["replica_observed"]["replica_set_id"] == "retained"
    assert receipt["source_session_observed"] == source()
    monkeypatch.setattr(lifecycle, "_source_observation", lambda op: source("closed"))
    with pytest.raises(OperatorError, match="current source custody"):
        lifecycle.start(operator)
    assert commands == []


@pytest.mark.parametrize("change", [{"id": "e" * 64}, {"Paused": True}, {"Running": False}])
def test_repeat_start_holds_on_service_drift_during_shell_wait(configured, monkeypatch, change):
    operator, states, commands = configured
    monkeypatch.setattr(lifecycle, "_ready", lambda: True)
    monkeypatch.setattr(lifecycle.installer, "_wait_frontend", lambda deadline: states["backend"].update(change) or {})
    with pytest.raises(OperatorError, match="changed during admission"):
        lifecycle.start(operator)
    assert commands == []


@pytest.mark.parametrize("held", ["phase", "replica", "source", "frontend", "none"])
def test_status_reports_service_health_separately_from_real_readiness(configured, monkeypatch, held):
    operator, states, commands = configured

    def require(step, value=None):
        if held == step:
            raise OperatorError("private reason")
        return value

    monkeypatch.setattr(lifecycle, "_completed", lambda op: require("phase"))
    monkeypatch.setattr(lifecycle, "_observe_replica", lambda op: require("replica"))
    monkeypatch.setattr(lifecycle, "_ready", lambda: True)
    monkeypatch.setattr(lifecycle, "_source_observation", lambda op: require("source", source()))
    monkeypatch.setattr(lifecycle.installer, "_wait_frontend", lambda deadline: require("frontend", {}))
    report = lifecycle.status(operator)
    assert report["ready"] is (held == "none")
    assert report["services"] == {name: True for name in states}
    assert "private reason" not in str(report)
    assert commands == []
