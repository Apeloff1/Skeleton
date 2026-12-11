"""Exact scheduler owner and physical async-task drain protocol fixtures."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from core import scheduler


class OwnedScheduler:
    def __init__(self, tasks=()):
        self.running = True
        self.paused = False
        self.shutdown_calls = 0
        self.listeners = []
        self._executors = {'default': SimpleNamespace(_pending_futures=set(tasks))}
        self.jobs = [SimpleNamespace(id=name, func=getattr(scheduler, name)) for name in (
            'lafs_online_sweep', 'legion_drill', 'fabric_snapshot', 'idle_augment',
            'studio_campaign_recovery', 'crawler_recovery', 'prood_event_recovery')]

    def get_jobs(self):
        return self.jobs

    def pause(self):
        self.paused = True

    def add_listener(self, callback, mask):
        assert mask == 2
        self.listeners.append(callback)

    def remove_listener(self, callback):
        self.listeners.remove(callback)

    def shutdown(self, *, wait):
        assert wait is False
        self.shutdown_calls += 1
        def acknowledged():
            self.running = False
            for callback in list(self.listeners):
                callback(object())
        asyncio.get_running_loop().call_soon(acknowledged)


@pytest.fixture(autouse=True)
def fresh_owner(monkeypatch):
    monkeypatch.setattr(scheduler, '_scheduler', None)
    monkeypatch.setattr(scheduler, '_scheduler_close_owner', None)
    monkeypatch.setattr(scheduler, '_scheduler_close_task', None)
    monkeypatch.setattr(scheduler, '_shutdown_event_mask', lambda: 2)


@pytest.mark.asyncio
async def test_unknown_owner_never_pauses_or_stops_foreign_scheduler(monkeypatch):
    owned, foreign = OwnedScheduler(), OwnedScheduler()
    monkeypatch.setattr(scheduler, '_scheduler', owned)
    with pytest.raises(scheduler.SchedulerDrainError, match='unknown scheduler'):
        await scheduler.close_scheduler(foreign)
    assert not owned.paused and not foreign.paused
    assert owned.shutdown_calls == foreign.shutdown_calls == 0


@pytest.mark.asyncio
async def test_repeated_cancellation_cannot_close_before_retained_job_exits(monkeypatch):
    entered, release, exited = asyncio.Event(), asyncio.Event(), asyncio.Event()
    async def physical_job():
        entered.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await release.wait()
        finally:
            exited.set()
    job = asyncio.create_task(physical_job())
    await entered.wait()
    owned = OwnedScheduler([job])
    monkeypatch.setattr(scheduler, '_scheduler', owned)
    closing = asyncio.create_task(scheduler.close_scheduler(owned))
    try:
        await asyncio.sleep(.01)
        closing.cancel()
        await asyncio.sleep(.01)
        closing.cancel()
        await asyncio.sleep(.01)
        assert owned.paused and owned.shutdown_calls == 0
        assert not closing.done() and not exited.is_set()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await closing
    assert exited.is_set() and job.done()
    assert owned.shutdown_calls == 1 and not owned.running
    assert scheduler._scheduler is None
    await scheduler.close_scheduler(owned)
    assert owned.shutdown_calls == 1


@pytest.mark.asyncio
async def test_uncertain_job_drain_retains_exact_handles_without_shutdown(monkeypatch):
    entered, release = asyncio.Event(), asyncio.Event()
    async def delayed_exit():
        entered.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await release.wait()
    job = asyncio.create_task(delayed_exit())
    await entered.wait()
    owned = OwnedScheduler([job])
    monkeypatch.setattr(scheduler, '_scheduler', owned)
    monkeypatch.setattr(scheduler, '_SCHEDULER_DRAIN_SECONDS', .02)
    try:
        with pytest.raises(scheduler.SchedulerDrainError, match='physically leave'):
            await scheduler.close_scheduler(owned)
        assert owned.paused and owned.shutdown_calls == 0 and owned.running
        assert owned._executors['default']._pending_futures == {job}
        assert not job.done()
    finally:
        release.set()
        await job


@pytest.mark.asyncio
@pytest.mark.parametrize('mutation', ['thread-future', 'foreign-function', 'extra-executor'])
async def test_unadmitted_execution_owner_is_a_hold(monkeypatch, mutation):
    owned = OwnedScheduler()
    future = asyncio.get_running_loop().create_future()
    if mutation == 'thread-future':
        owned._executors['default']._pending_futures.add(future)
    elif mutation == 'foreign-function':
        async def foreign():
            pass
        owned.jobs[0].func = foreign
    else:
        owned._executors['threadpool'] = object()
    monkeypatch.setattr(scheduler, '_scheduler', owned)
    with pytest.raises(scheduler.SchedulerDrainError):
        await scheduler.close_scheduler(owned)
    assert owned.shutdown_calls == 0
    assert scheduler._scheduler is owned
    assert not future.cancelled()
    future.cancel()


@pytest.mark.asyncio
async def test_shutdown_return_without_final_acknowledgement_is_not_success(monkeypatch):
    owned = OwnedScheduler()
    owned.shutdown = lambda **kwargs: None
    monkeypatch.setattr(scheduler, '_scheduler', owned)
    monkeypatch.setattr(scheduler, '_SCHEDULER_SHUTDOWN_SECONDS', .02)
    with pytest.raises(scheduler.SchedulerDrainError, match='acknowledgement'):
        await scheduler.close_scheduler(owned)
    assert scheduler._scheduler is owned and owned.paused


@pytest.mark.asyncio
async def test_optional_real_apscheduler_joins_actual_coroutine_jobs(monkeypatch):
    pytest.importorskip('apscheduler')
    from apscheduler.events import EVENT_SCHEDULER_SHUTDOWN
    monkeypatch.setattr(scheduler, '_shutdown_event_mask', lambda: EVENT_SCHEDULER_SHUTDOWN)
    entered, released = asyncio.Event(), asyncio.Event()
    async def bounded_job():
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            released.set()
    monkeypatch.setattr(scheduler, 'studio_campaign_recovery', bounded_job)
    async def noop():
        return None
    monkeypatch.setattr(scheduler, 'crawler_recovery', noop)
    monkeypatch.setattr(scheduler, 'prood_event_recovery', noop)
    assert scheduler.start_scheduler()
    owned = scheduler._scheduler
    await asyncio.wait_for(entered.wait(), timeout=2)
    await scheduler.close_scheduler(owned)
    assert released.is_set() and scheduler._scheduler is None and not owned.running
