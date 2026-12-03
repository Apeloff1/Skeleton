"""Durable held admission and explicit start; provider fixtures prove call counts only."""
from datetime import timedelta

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from skeleton.api.engine_routes import router, _engine_service, _engine_service_token, _engine_coordinator
from skeleton.api.engine_service import EngineExecutionService, EngineSubmissionConflict, EngineServiceError
from skeleton.api.engine_runtime import EngineExecutionCoordinator
from skeleton.skills.tool_runtime import AsyncToolRuntime
from skeleton.testing.engine_route_test_support import _service_and_command, _inventory_headers, _SERVICE_TOKEN
from skeleton.testing.test_engine_execution_coordinator import _service, _bundle, FakeProvider, FakeRegistry, _verified_execution, _wait_result


class CountingCoordinator:
    def __init__(self):
        self.starts = []
    async def ensure_started(self, command):
        self.starts.append(command.execution_request.execution_id)
    async def ensure_execution(self, execution_id):
        self.starts.append(execution_id)


def client(service, coordinator):
    app = FastAPI()
    app.include_router(router, prefix='/api/v1')
    app.dependency_overrides[_engine_service] = lambda: service
    app.dependency_overrides[_engine_service_token] = lambda: _SERVICE_TOKEN
    app.dependency_overrides[_engine_coordinator] = lambda: coordinator
    return TestClient(app)


def protected(service):
    return EngineExecutionService(service.repository, service.submissions, service.authorities, require_explicit_start=True)


def submit_body(command, **extra):
    return {'actor_id': command.operation.actor_id, 'tenant_id': command.operation.tenant_id,
            'command': command.as_dict(), **extra}


def start_body(command, **extra):
    return {'actor_id': command.operation.actor_id, 'tenant_id': command.operation.tenant_id,
            'submission_digest': command.submission_digest, **extra}


def test_protected_submit_requires_strict_deferred_mode_and_no_dispatch_before_start(tmp_path):
    service, command = _service_and_command(tmp_path)
    service = protected(service)
    co = CountingCoordinator()
    http = client(service, co)
    for value in [False, 'true', 1, None]:
        denied = http.post('/api/v1/engine/executions', headers=_inventory_headers(), json=submit_body(command, defer_start=value))
        assert denied.status_code == 422
    first = http.post('/api/v1/engine/executions', headers=_inventory_headers(), json=submit_body(command, defer_start=True))
    assert first.status_code == 202 and first.json()['start_state'] == 'held'
    second = http.post('/api/v1/engine/executions', headers=_inventory_headers(), json=submit_body(command, defer_start=True))
    assert second.json() == first.json()
    assert co.starts == []
    assert service.repository.result(command.execution_request.execution_id) is None
    row = service.submissions.get_by_execution_id(command.execution_request.execution_id)
    assert row.start_mode == 'explicit' and row.start_state == 'held'
    # A legacy caller cannot turn an existing held identity into automatic work.
    unprotected = EngineExecutionService(service.repository, service.submissions, service.authorities)
    with pytest.raises(EngineSubmissionConflict):
        unprotected.submit(command, verified_service_principal='backend-service')


def test_explicit_start_is_scope_command_bound_closed_and_exactly_idempotent(tmp_path):
    service, command = _service_and_command(tmp_path)
    service = protected(service)
    co = CountingCoordinator()
    http = client(service, co)
    ack = http.post('/api/v1/engine/executions', headers=_inventory_headers(), json=submit_body(command, defer_start=True)).json()
    path = '/api/v1/engine/executions/' + ack['execution_id'] + '/start'
    assert http.post(path, json=start_body(command)).status_code == 401
    for mutation in [{'actor_id': 'neighbor'}, {'tenant_id': 'neighbor'}, {'submission_digest': '0' * 64}]:
        assert http.post(path, headers=_inventory_headers(), json=start_body(command, **mutation)).status_code == 409
    assert http.post(path, headers=_inventory_headers(), json=start_body(command, unexpected=True)).status_code == 422
    assert service.submissions.get_by_execution_id(ack['execution_id']).start_state == 'held'
    first = http.post(path, headers=_inventory_headers(), json=start_body(command))
    replay = http.post(path, headers=_inventory_headers(), json=start_body(command))
    assert first.status_code == replay.status_code == 202
    assert first.json() == replay.json() == {**ack, 'start_state': 'started'}
    assert co.starts == [ack['execution_id'], ack['execution_id']]


@pytest.mark.asyncio
async def test_held_admission_survives_restart_and_all_wakeup_paths_without_provider_call(tmp_path):
    old = _service(tmp_path)
    service = protected(old)
    _, command = _bundle()
    service.submit(command, verified_service_principal='codedock-backend', defer_start=True)
    provider = FakeProvider()
    co = EngineExecutionCoordinator(service, provider_registry=FakeRegistry(provider), tool_runtime=AsyncToolRuntime(), verification_hook=_verified_execution)
    await co.ensure_started(command)
    await co.ensure_execution(command.execution_request.execution_id)
    assert await co.recover() == ()
    assert provider.requests == [] and not co._tasks
    await co.shutdown()
    restarted = EngineExecutionCoordinator(service, provider_registry=FakeRegistry(provider), tool_runtime=AsyncToolRuntime(), verification_hook=_verified_execution)
    try:
        assert await restarted.recover() == ()
        assert not restarted._tasks and provider.requests == []
        service.start_execution(command.execution_request.execution_id, verified_service_principal='codedock-backend',
            actor_id=command.operation.actor_id, tenant_id=command.operation.tenant_id, submission_digest=command.submission_digest)
        await restarted.ensure_execution(command.execution_request.execution_id)
        result = await _wait_result(service, command.execution_request.execution_id)
        assert result.status == 'completed' and len(provider.requests) == 1
        service.start_execution(command.execution_request.execution_id, verified_service_principal='codedock-backend',
            actor_id=command.operation.actor_id, tenant_id=command.operation.tenant_id, submission_digest=command.submission_digest)
        await restarted.ensure_execution(command.execution_request.execution_id)
        assert len(provider.requests) == 1
    finally:
        await restarted.shutdown()


@pytest.mark.asyncio
async def test_held_cancel_and_expiry_retire_without_provider_and_never_start(tmp_path):
    old = _service(tmp_path)
    service = protected(old)
    _, command = _bundle()
    service.submit(command, verified_service_principal='codedock-backend', defer_start=True)
    cancelled = service.cancel(command.execution_request.execution_id, verified_service_principal='codedock-backend', actor_id='actor-a', tenant_id='tenant-a')
    assert cancelled.execution_state == 'cancelled'
    result = service.repository.result(command.execution_request.execution_id)
    assert result.status == 'cancelled' and result.usage['model_turns'] == 0
    with pytest.raises(EngineSubmissionConflict):
        service.start_execution(command.execution_request.execution_id, verified_service_principal='codedock-backend', actor_id='actor-a', tenant_id='tenant-a', submission_digest=command.submission_digest)
    provider = FakeProvider()
    co = EngineExecutionCoordinator(service, provider_registry=FakeRegistry(provider), tool_runtime=AsyncToolRuntime())
    try:
        await co.recover()
        assert not co._tasks and provider.requests == []
    finally:
        await co.shutdown()
    other = tmp_path / 'expired'; other.mkdir()
    base = _service(other)
    expiry_service = protected(base)
    _, expiring = _bundle()
    expiry_service.submit(expiring, verified_service_principal='codedock-backend', defer_start=True)
    assert expiry_service.reconcile_held_admission(expiring, now=expiring.operation.deadline + timedelta(seconds=1))
    assert expiry_service.repository.result(expiring.execution_request.execution_id).usage['model_turns'] == 0


def test_protected_start_policy_is_read_only_and_legacy_defaults_unchanged(tmp_path):
    service, command = _service_and_command(tmp_path)
    assert service.require_explicit_start is False
    service.submit(command, verified_service_principal='backend-service')
    assert service.execution_start_allowed(command)
    require = protected(service)
    assert not require.execution_start_allowed(command)  # No mixed-version auto-recovery.
    with pytest.raises(AttributeError):
        require.require_explicit_start = False


def test_existing_submission_database_migrates_without_rewriting_command_or_ack(tmp_path):
    import sqlite3
    from skeleton.api.engine_service import SQLiteEngineSubmissionStore
    service, command = _service_and_command(tmp_path)
    ack = service.submit(command, verified_service_principal='backend-service')
    service.submissions.close()
    path = tmp_path / 'submission.sqlite3'
    with sqlite3.connect(path) as database:
        # Reconstruct the genuine previous on-disk schema around a valid
        # existing durable command; initialization must upgrade it in place.
        database.execute('ALTER TABLE engine_submission DROP COLUMN start_mode')
        database.execute('ALTER TABLE engine_submission DROP COLUMN start_state')
        assert 'start_mode' not in {row[1] for row in database.execute('PRAGMA table_info(engine_submission)')}
    reopened = SQLiteEngineSubmissionStore(path)
    try:
        stored = reopened.get_by_execution_id(command.execution_request.execution_id)
        assert stored.command.as_dict() == command.as_dict()
        assert stored.ack.as_dict() == ack.as_dict()
        assert stored.start_mode == 'automatic' and stored.start_state == 'started'
        legacy = EngineExecutionService(service.repository, reopened, service.authorities)
        assert legacy.execution_start_allowed(command)
        sealed = EngineExecutionService(service.repository, reopened, service.authorities, require_explicit_start=True)
        assert not sealed.execution_start_allowed(command)
    finally:
        reopened.close()
        service.repository.close()
