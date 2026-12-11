"""Physical execution custody observations for owned-conversation retirement.

These deterministic boundary tests exercise the actual coordinator, SQLite
authority and authenticated HTTP client. They do not qualify a model/runtime.
"""
from __future__ import annotations

import asyncio
import threading
from datetime import datetime, timezone

import httpx
import pytest

from backend.tests.test_engine_http_boundary import (
    _SERVICE_TOKEN, _Registry, _app, _client, _command, _context, _service,
)
from core.engine_client import (
    EngineAuthorizationError, EngineClient, EngineClientConfig,
    EngineProtocolError, EngineUnavailableError,
)
from skeleton.api.engine_runtime import EngineExecutionCoordinator, EngineExecutionCoordinatorError
from skeleton.api.engine_service import EngineExecutionService
from skeleton.kernel.runtime_supervision import RuntimeServiceLifecycle
from skeleton.testing.test_engine_execution_coordinator import FakeProvider, _verified_execution


def _now():
    return datetime.now(timezone.utc)


async def _settled(coordinator, execution_id):
    for _ in range(100):
        observed = await coordinator.observe_execution_drain(execution_id)
        if observed["drained"]:
            return observed
        await asyncio.sleep(.01)
    raise AssertionError("actual coordinator did not retire its execution")


@pytest.mark.asyncio
async def test_terminal_result_does_not_hide_a_live_owned_driver(tmp_path, monkeypatch):
    service = _service(tmp_path)
    provider = FakeProvider()
    coordinator = EngineExecutionCoordinator(service, provider_registry=_Registry(provider),
        verification_hook=_verified_execution)
    result_ready, release = asyncio.Event(), asyncio.Event()
    original = coordinator._drive

    async def hold_actual_driver(command):
        await original(command)
        result_ready.set()
        await release.wait()

    monkeypatch.setattr(coordinator, "_drive", hold_actual_driver)
    command = _command(_context(), started=_now())
    client = _client(_app(service, coordinator=coordinator))
    try:
        await client.submit(command)
        await asyncio.wait_for(result_ready.wait(), 3)
        execution_id = command.execution_request.execution_id
        status = await client.status(execution_id, actor_id="actor-a", tenant_id="tenant-a")
        assert status["execution_state"] == "completed"
        observed = await client.execution_drain(execution_id, actor_id="actor-a", tenant_id="tenant-a")
        assert observed["driver_state"] == "running" and observed["drained"] is False
        assert len(observed["terminal_result_sha256"]) == 64
        with pytest.raises(EngineUnavailableError, match="pending"):
            await client.cancel_and_observe_drain(execution_id, actor_id="actor-a", tenant_id="tenant-a",
                reason="conversation-delete", timeout_s=.03)
        assert not release.is_set()
        assert not coordinator._tasks[execution_id].cancelled()
        release.set()
        drained = await _settled(coordinator, execution_id)
        assert drained["drained"] is True and drained["driver_state"] == "idle"
        assert drained["coordinator_generation"] == observed["coordinator_generation"]
    finally:
        release.set()
        await coordinator.shutdown()


@pytest.mark.asyncio
async def test_read_observation_cannot_start_held_execution_and_cancel_held_is_drained(tmp_path):
    base = _service(tmp_path)
    service = EngineExecutionService(base.repository, base.submissions, base.authorities,
        require_explicit_start=True)
    provider = FakeProvider()
    coordinator = EngineExecutionCoordinator(service, provider_registry=_Registry(provider),
        verification_hook=_verified_execution)
    client = _client(_app(service, coordinator=coordinator))
    command = _command(_context(), started=_now())
    try:
        await client.submit(command, defer_start=True)
        observed = await client.execution_drain(command.execution_request.execution_id,
            actor_id="actor-a", tenant_id="tenant-a")
        assert observed["driver_state"] == "unknown" and observed["drained"] is False
        assert observed["terminal_result_sha256"] is None
        assert provider.requests == [] and coordinator._tasks == {}
        drained = await client.cancel_and_observe_drain(command.execution_request.execution_id,
            actor_id="actor-a", tenant_id="tenant-a", reason="conversation-delete", timeout_s=1)
        assert drained["drained"] is True and drained["execution_state"] == "cancelled"
        assert provider.requests == []
    finally:
        await coordinator.shutdown()


@pytest.mark.asyncio
async def test_cancel_acknowledgement_waits_for_actual_provider_worker_before_drain(tmp_path):
    class PhysicalProvider(FakeProvider):
        def __init__(self):
            super().__init__()
            self.entered, self.release, self.finished = threading.Event(), threading.Event(), threading.Event()

        async def generate(self, request):
            def physical_work():
                self.entered.set()
                try:
                    assert self.release.wait(5)
                finally:
                    self.finished.set()
            worker = asyncio.create_task(asyncio.to_thread(physical_work))
            cancelled = False
            while not worker.done():
                try:
                    await asyncio.shield(worker)
                except asyncio.CancelledError:
                    cancelled = True
            worker.result()
            if cancelled:
                raise asyncio.CancelledError
            return await super().generate(request)

    service = _service(tmp_path)
    provider = PhysicalProvider()
    coordinator = EngineExecutionCoordinator(service, provider_registry=_Registry(provider),
        verification_hook=_verified_execution)
    command = _command(_context(), started=_now())
    client = _client(_app(service, coordinator=coordinator))
    try:
        await client.submit(command)
        assert await asyncio.to_thread(provider.entered.wait, 2)
        execution_id = command.execution_request.execution_id
        with pytest.raises(EngineUnavailableError, match="pending"):
            await client.cancel_and_observe_drain(execution_id, actor_id="actor-a", tenant_id="tenant-a",
                reason="conversation-delete", timeout_s=.25)
        assert not provider.finished.is_set()
        assert not coordinator._tasks[execution_id].done()
        provider.release.set()
        drained = await _settled(coordinator, execution_id)
        assert provider.finished.is_set() and drained["execution_state"] == "cancelled"
    finally:
        provider.release.set()
        await coordinator.shutdown()


@pytest.mark.asyncio
async def test_retained_work_lease_prevents_drain_after_task_retires(tmp_path):
    service = _service(tmp_path)
    coordinator = EngineExecutionCoordinator(service, provider_registry=_Registry(FakeProvider()),
        verification_hook=_verified_execution)
    command = _command(_context(), started=_now())
    client = _client(_app(service, coordinator=coordinator))
    lifecycle = RuntimeServiceLifecycle("retirement-proof")
    lifecycle.mark_ready(reason="test-ready")
    try:
        await client.submit(command)
        execution_id = command.execution_request.execution_id
        await _settled(coordinator, execution_id)
        lease = lifecycle.acquire_work("engine-execution:" + execution_id)
        coordinator._pending_lifecycle_leases[lease.work_id] = lease
        observed = await client.execution_drain(execution_id, actor_id="actor-a", tenant_id="tenant-a")
        assert observed["driver_state"] == "retiring" and observed["drained"] is False
        assert lifecycle.release_work(lease)
        coordinator._pending_lifecycle_leases.pop(lease.work_id)
        assert (await client.execution_drain(execution_id, actor_id="actor-a", tenant_id="tenant-a"))["drained"]
    finally:
        coordinator._pending_lifecycle_leases.clear()
        await coordinator.shutdown()


@pytest.mark.asyncio
async def test_restarted_exclusive_coordinator_observes_terminal_without_new_provider_work(tmp_path):
    service = _service(tmp_path)
    first_provider = FakeProvider()
    first = EngineExecutionCoordinator(service, provider_registry=_Registry(first_provider),
        verification_hook=_verified_execution)
    command = _command(_context(), started=_now())
    client = _client(_app(service, coordinator=first))
    await client.submit(command)
    observed = await _settled(first, command.execution_request.execution_id)
    await first.shutdown()  # Actual physical close precedes release of the SQLite inode lock.
    provider = FakeProvider()
    second = EngineExecutionCoordinator(service, provider_registry=_Registry(provider),
        verification_hook=_verified_execution)
    try:
        restarted = await second.observe_execution_drain(command.execution_request.execution_id)
        assert restarted["drained"] and restarted["driver_state"] == "idle"
        assert restarted["terminal_result_sha256"] == observed["terminal_result_sha256"]
        assert restarted["coordinator_generation"] != observed["coordinator_generation"]
        assert provider.requests == []
    finally:
        await second.shutdown()


@pytest.mark.asyncio
async def test_foreign_scope_missing_coordinator_and_lost_database_custody_deny(tmp_path, monkeypatch):
    service = _service(tmp_path)
    coordinator = EngineExecutionCoordinator(service, provider_registry=_Registry(FakeProvider()),
        verification_hook=_verified_execution)
    command = _command(_context(), started=_now())
    client = _client(_app(service, coordinator=coordinator))
    try:
        await client.submit(command)
        execution_id = command.execution_request.execution_id
        await _settled(coordinator, execution_id)
        with pytest.raises(EngineAuthorizationError):
            await client.execution_drain(execution_id, actor_id="neighbor", tenant_id="tenant-a")
        missing = _client(_app(service, coordinator=None))
        with pytest.raises(EngineUnavailableError):
            await missing.execution_drain(execution_id, actor_id="actor-a", tenant_id="tenant-a")
        monkeypatch.setattr(coordinator, "observe_execution_drain", lambda _execution: {"drained": True})
        with pytest.raises(EngineUnavailableError):
            await client.execution_drain(execution_id, actor_id="actor-a", tenant_id="tenant-a")
        monkeypatch.delattr(coordinator, "observe_execution_drain")
        original = coordinator._database_owner.require_current
        def missing_owner():
            raise EngineExecutionCoordinatorError("fixture: lost physical custody")
        monkeypatch.setattr(coordinator._database_owner, "require_current", missing_owner)
        with pytest.raises(EngineUnavailableError):
            await client.execution_drain(execution_id, actor_id="actor-a", tenant_id="tenant-a")
        monkeypatch.setattr(coordinator._database_owner, "require_current", original)
        coordinator._supervision_faults.clear()
    finally:
        await coordinator.shutdown()


def _wire(**changes):
    return {"schema": "skeleton.engine-execution-drain.v1", "operation_id": "operation",
        "execution_id": "execution", "actor_id": "actor", "tenant_id": "tenant",
        "coordinator_generation": "a" * 64, "execution_state": "cancelled",
        "terminal_result_sha256": "b" * 64, "driver_state": "idle", "drained": True, **changes}


def _mock_client(handler):
    return EngineClient(EngineClientConfig(base_url="http://engine.test",
        service_token=_SERVICE_TOKEN, service_principal="codedock-backend", poll_interval_s=.001),
        transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", [
    {"execution_id": "foreign"}, {"actor_id": "foreign"}, {"tenant_id": "foreign"},
    {"operation_id": "foreign"}, {"coordinator_generation": "not-a-generation"},
    {"drained": 1}, {"driver_state": "running"}, {"terminal_result_sha256": None},
    {"execution_state": "provider_pending"}, {"extra": "field"},
])
async def test_client_refuses_malformed_or_foreign_drain_receipts(mutation):
    calls = []
    def handler(request):
        calls.append(request.method)
        if request.method == "POST":
            return httpx.Response(200, json={"execution_id": "execution", "operation_id": "operation",
                "cancellation_requested": True})
        return httpx.Response(200, json=_wire(**mutation))
    with pytest.raises(EngineProtocolError):
        await _mock_client(handler).cancel_and_observe_drain("execution", actor_id="actor",
            tenant_id="tenant", reason="conversation-delete", timeout_s=.1)
    assert calls.count("POST") == 1


@pytest.mark.asyncio
async def test_generation_change_or_pending_deadline_never_reissues_cancel_or_reports_drain():
    calls = []
    def handler(request):
        calls.append(request.method)
        if request.method == "POST":
            return httpx.Response(200, json={"execution_id": "execution", "operation_id": "operation",
                "cancellation_requested": True})
        generation = "a" if calls.count("GET") == 1 else "c"
        return httpx.Response(200, json=_wire(coordinator_generation=generation * 64,
            execution_state="provider_pending", terminal_result_sha256=None,
            driver_state="running", drained=False))
    with pytest.raises(EngineUnavailableError, match="changed"):
        await _mock_client(handler).cancel_and_observe_drain("execution", actor_id="actor",
            tenant_id="tenant", reason="conversation-delete", timeout_s=.1)
    assert calls.count("POST") == 1 and calls.count("GET") == 2

    calls.clear()
    def pending(request):
        calls.append(request.method)
        if request.method == "POST":
            return httpx.Response(200, json={"execution_id": "execution", "operation_id": "operation",
                "cancellation_requested": True})
        return httpx.Response(200, json=_wire(driver_state="retiring", drained=False))
    with pytest.raises(EngineUnavailableError, match="pending"):
        await _mock_client(pending).cancel_and_observe_drain("execution", actor_id="actor",
            tenant_id="tenant", reason="conversation-delete", timeout_s=.02)
    assert calls.count("POST") == 1
