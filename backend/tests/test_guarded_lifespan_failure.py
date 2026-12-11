"""Execute canonical lifecycle functions with injected boot faults and real Mongo.

Extracting the functions avoids unrelated route import side effects; no model,
reviewer or installed application qualification is implied by these tests.
"""
from __future__ import annotations

import ast
import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from services import guarded_bootstrap as bootstrap
from skeleton.kernel.runtime_supervision import RuntimeServiceLifecycle, RuntimeSupervisionError, ServicePhase
from backend.tests.test_guarded_source_custody import real_sources  # noqa: F401


@pytest.fixture
def canonical():
    source = Path(__file__).resolve().parents[1] / 'server.py'
    tree = ast.parse(source.read_text())
    names = {'_owned_boot_worker', '_drain_backend_lifespan', 'lifespan'}
    selected = [node for node in tree.body if isinstance(node, ast.AsyncFunctionDef) and node.name in names]
    assert len(selected) == len(names)
    namespace = {'asyncio': asyncio, 'asynccontextmanager': asynccontextmanager, 'FastAPI': FastAPI,
        'RuntimeServiceLifecycle': RuntimeServiceLifecycle, 'RuntimeSupervisionError': RuntimeSupervisionError,
        'ServicePhase': ServicePhase, 'time': time, '_BOOT_DRAIN_SECONDS': .1,
        '_runtime_lifecycle': RuntimeServiceLifecycle('fixture-backend'),
        'client': SimpleNamespace(close=Mock()), 'logger': SimpleNamespace(info=Mock(), error=Mock())}
    exec(compile(ast.Module(body=selected, type_ignores=[]), str(source), 'exec'), namespace)
    return namespace


def application(boot):
    return SimpleNamespace(state=SimpleNamespace(_trusted_guarded_bootstrap=boot))


def failed_body(message='fixture startup failure'):
    @asynccontextmanager
    async def fail(app, tasks, threads, schedulers):
        raise OSError(message)
        yield
    return fail


@pytest.mark.asyncio
async def test_post_bootstrap_fault_closes_exact_real_session_without_rebinding(canonical, real_sources):
    _, _, _, sources, make, _ = real_sources
    sources.custodian = make()
    runtime = bootstrap.GuardedApplicationRuntime(sources=sources, rag=None)
    async def boot(app):
        await sources.start()
        return runtime
    canonical['_backend_lifespan'] = failed_body()
    app = application(boot)
    with pytest.raises(OSError, match='fixture startup failure'):
        async with canonical['lifespan'](app):
            pytest.fail('startup fault admitted requests')
    row = await sources.custodian.sessions.find_one({'_id': sources.custodian.authority_id})
    assert row['session_id'] == sources.custodian.session_id and row['status'] == 'closed'
    assert runtime.ready is False and runtime.phase == 'closed'
    assert canonical['_runtime_lifecycle'].phase is ServicePhase.STOPPED
    assert app.state._backend_lifespan_owner is None
    canonical['client'].close.assert_called_once()
    # Existing canonical start accepts a NEW session only after that real close.
    replacement = make()
    await replacement.start()
    assert replacement.session_id != row['session_id']
    current = await replacement.sessions.find_one({'_id': replacement.authority_id})
    assert current['session_id'] == replacement.session_id and current['status'] == 'active'


@pytest.mark.asyncio
async def test_repeated_cancellation_keeps_real_lease_active_until_owned_thread_exits(canonical, real_sources):
    _, _, _, sources, make, _ = real_sources
    sources.custodian = make()
    runtime = bootstrap.GuardedApplicationRuntime(sources=sources, rag=None)
    entered, release = threading.Event(), threading.Event()
    async def boot(app):
        await sources.start()
        return runtime
    @asynccontextmanager
    async def body(app, tasks, threads, schedulers):
        lease = canonical['_runtime_lifecycle'].acquire_work('owned-physical-boot', allow_starting=True)
        def work():
            entered.set()
            assert release.wait(3)
        async def operation():
            try:
                await canonical['_owned_boot_worker'](work)
            finally:
                canonical['_runtime_lifecycle'].release_work(lease)
        task = asyncio.create_task(operation())
        tasks.append(task)
        while not entered.is_set():
            await asyncio.sleep(.001)
        raise OSError('fixture failure after executor started')
        yield
    canonical['_backend_lifespan'] = body
    app = application(boot)
    async def enter():
        async with canonical['lifespan'](app):
            pytest.fail('startup fault admitted requests')
    task = asyncio.create_task(enter())
    try:
        while not entered.is_set():
            await asyncio.sleep(.001)
        await asyncio.sleep(.005)
        task.cancel()
        await asyncio.sleep(.005)
        task.cancel()
        row = await sources.custodian.sessions.find_one({'_id': sources.custodian.authority_id})
        assert row['status'] == 'active' and not task.done()
        assert canonical['_runtime_lifecycle'].inflight_work == 1
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    row = await sources.custodian.sessions.find_one({'_id': sources.custodian.authority_id})
    assert row['status'] == 'closed' and runtime.ready is False


@pytest.mark.asyncio
async def test_uncertain_owned_worker_drain_does_not_close_session_or_mongo(canonical, real_sources):
    _, _, _, sources, make, _ = real_sources
    sources.custodian = make()
    runtime = bootstrap.GuardedApplicationRuntime(sources=sources, rag=None)
    entered, release = asyncio.Event(), asyncio.Event()
    retained = []
    async def boot(app):
        await sources.start()
        return runtime
    @asynccontextmanager
    async def body(app, tasks, threads, schedulers):
        async def stubborn():
            entered.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                await release.wait()
        task = asyncio.create_task(stubborn())
        tasks.append(task); retained.append(task)
        await entered.wait()
        raise OSError('startup failed with retained worker')
        yield
    canonical['_backend_lifespan'] = body
    app = application(boot)
    try:
        with pytest.raises(RuntimeError, match='failed to quiesce'):
            async with canonical['lifespan'](app):
                pytest.fail('startup fault admitted requests')
        row = await sources.custodian.sessions.find_one({'_id': sources.custodian.authority_id})
        assert row['status'] == 'active'
        assert runtime.ready is False and runtime.phase == 'draining'
        assert runtime._close_task is None
        canonical['client'].close.assert_not_called()
        assert app.state._backend_lifespan_owner is not None
        assert canonical['_runtime_lifecycle'].phase is ServicePhase.DRAINING
    finally:
        release.set()
        await asyncio.gather(*retained)
        await runtime.close()


@pytest.mark.asyncio
async def test_invalid_bootstrap_never_closes_foreign_runtime_from_app_state(canonical):
    foreign = bootstrap.GuardedApplicationRuntime(sources=SimpleNamespace(close=Mock()), rag=None)
    async def boot(app):
        return object()
    app = application(boot)
    app.state.guarded_application_runtime = foreign
    canonical['_backend_lifespan'] = failed_body('must not enter')
    with pytest.raises(RuntimeError, match='bootstrap resource custody remains unverified'):
        async with canonical['lifespan'](app):
            pytest.fail('invalid trusted runtime admitted')
    assert foreign._closed is False and foreign._close_task is None
    foreign.sources.close.assert_not_called()
    canonical['client'].close.assert_not_called()


@pytest.mark.asyncio
async def test_kick_lease_released_when_cancelled_before_first_step(canonical):
    # Execute the actual nested scheduler with only its unrelated stage bridge
    # imports disabled. The task is cancelled before the event loop runs it.
    tree = ast.parse((Path(__file__).resolve().parents[1] / 'server.py').read_text())
    parent = next(node for node in tree.body if isinstance(node, ast.AsyncFunctionDef) and node.name == '_backend_lifespan')
    kick = next(node for node in parent.body if isinstance(node, ast.FunctionDef) and node.name == '_kick')
    scope = dict(canonical, _BOOT_REGISTRY={}, _BOOT_TASKS=[])
    exec(compile(ast.Module(body=[kick], type_ignores=[]), '<canonical-kick>', 'exec'), scope)
    task = scope['_kick'](60, 'cancelled-before-first-step', lambda: asyncio.sleep(60))
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    await asyncio.sleep(0)
    assert canonical['_runtime_lifecycle'].inflight_work == 0


@pytest.mark.asyncio
async def test_partial_source_start_cleanup_survives_repeated_caller_cancel(monkeypatch, real_sources):
    from dataclasses import replace
    from backend.tests.test_guarded_backend_bootstrap import config
    from core import guarded_sources
    _, binding, epoch, sources, make, _ = real_sources
    sources.custodian = make()
    entered, release = asyncio.Event(), asyncio.Event()
    async def failed_start():
        await sources.start()
        raise RuntimeError('failure after known source publication')
    async def close():
        entered.set()
        await release.wait()
        await sources.close()
    wrapped = SimpleNamespace(start=failed_start, close=close, custodian=sources.custodian)
    monkeypatch.setattr(guarded_sources, 'install_guarded_sources', lambda **kwargs: installed(wrapped))
    trusted = replace(config('guarded-local'), binding=binding, epoch_database=epoch._database,
        authority_id=sources.custodian.authority_id)
    task = asyncio.create_task(bootstrap.install_guarded_application(trusted))
    await entered.wait()
    task.cancel()
    await asyncio.sleep(.005)
    task.cancel()
    row = await sources.custodian.sessions.find_one({'_id': sources.custodian.authority_id})
    assert row['status'] == 'active' and not task.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    row = await sources.custodian.sessions.find_one({'_id': sources.custodian.authority_id})
    assert row['status'] == 'closed' and row['session_id'] == sources.custodian.session_id


async def installed(value):
    return value


@pytest.mark.asyncio
async def test_source_start_denial_does_not_close_foreign_real_writer(monkeypatch, real_sources):
    from dataclasses import replace
    from backend.tests.test_guarded_backend_bootstrap import config
    from core import guarded_sources
    from skeleton.persistence.source_writer_custody import SourceCustodyError
    _, binding, epoch, sources, make, _ = real_sources
    foreign = make()
    await foreign.start()
    candidate = make()
    sources.custodian = candidate
    monkeypatch.setattr(guarded_sources, 'install_guarded_sources', lambda **kwargs: installed(sources))
    trusted = replace(config('guarded-local'), binding=binding, epoch_database=epoch._database,
        authority_id=candidate.authority_id)
    with pytest.raises(SourceCustodyError, match='previous writer session'):
        await bootstrap.install_guarded_application(trusted)
    row = await foreign.sessions.find_one({'_id': foreign.authority_id})
    assert row['session_id'] == foreign.session_id and row['status'] == 'active'
    assert not foreign._closed and candidate._closed


@pytest.mark.asyncio
async def test_failed_bootstrap_with_unknown_worker_custody_keeps_mongo_open(canonical):
    async def boot(app):
        raise RuntimeError('fixture unverified physical retrieval drain')
    app = application(boot)
    with pytest.raises(RuntimeError, match='bootstrap resource custody remains unverified'):
        async with canonical['lifespan'](app):
            pytest.fail('failed bootstrap admitted requests')
    canonical['client'].close.assert_not_called()
    assert canonical['_runtime_lifecycle'].phase is ServicePhase.DRAINING
    assert app.state._backend_lifespan_owner is not None
