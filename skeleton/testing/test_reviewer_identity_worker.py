"""Identity scheduling/custody regressions; fixtures do not qualify model semantics.

Every evaluator and retained process below is explicitly synthetic. These tests
prove worker ownership and cancellation behavior, never trained-model quality,
real artifact identity, mTLS deployment readiness, or OS process retirement.
"""
from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace

import pytest

from skeleton.ai.runtime.inference.reviewer_service import (
    BoundedReviewWorker,
    ReviewerServiceUnavailable,
)
from skeleton.testing.test_reviewer_service import composition, evidence


async def _fixture_worker():
    _, evaluator, _, app, _ = composition()
    await app.state.review_worker.close()
    # Retained native identity is deliberately a fixture, not a real Popen.
    evaluator.model = SimpleNamespace(
        model_digest="d" * 64,
        _session=SimpleNamespace(_closed=False),
        _process=SimpleNamespace(poll=lambda: None),
    )
    return evaluator, BoundedReviewWorker(evaluator)


async def _until(predicate):
    async with asyncio.timeout(3):
        while not predicate():
            await asyncio.sleep(.001)


async def _finish(worker, tasks, *releases):
    for event in releases:
        event.set()
    for task in tasks:
        if not task.done():
            task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    async with asyncio.timeout(5):
        await worker.close()


@pytest.mark.asyncio
async def test_full_identity_work_leaves_the_event_loop_responsive():
    evaluator, worker = await _fixture_worker()
    entered, release = threading.Event(), threading.Event()

    def full_identity():
        entered.set()
        if not release.wait(4):
            raise AssertionError("synthetic full-identity fixture was not released")

    evaluator.assert_identity = full_identity
    task = asyncio.create_task(worker.assert_identity(deadline=time.monotonic() + 5))
    try:
        await _until(entered.is_set)
        heartbeats = []
        for number in range(20):
            await asyncio.sleep(0)
            heartbeats.append(number)
        assert heartbeats == list(range(20))
        assert not task.done(), "full identity checks must not run on the ASGI event loop"
        release.set()
        assert await task is True
    finally:
        await _finish(worker, [task], release)


@pytest.mark.asyncio
async def test_identity_review_and_idle_monitor_share_one_physical_slot():
    evaluator, worker = await _fixture_worker()
    entered, release = threading.Event(), threading.Event()
    activity_lock = threading.Lock()
    active = maximum_active = 0
    starts = []

    def enter(kind):
        nonlocal active, maximum_active
        with activity_lock:
            starts.append(kind)
            active += 1
            maximum_active = max(maximum_active, active)

    def leave():
        nonlocal active
        with activity_lock:
            active -= 1

    def full_identity():
        enter("identity")
        entered.set()
        try:
            if not release.wait(4):
                raise AssertionError("synthetic identity fixture was not released")
        finally:
            leave()

    def semantic_fixture(_envelope, _cancel, _deadline):
        enter("review")
        try:
            return True, "policy_allow"
        finally:
            leave()

    evaluator.assert_identity = full_identity
    evaluator.evaluate = semantic_fixture
    identity = asyncio.create_task(worker.assert_identity(deadline=time.monotonic() + 5))
    tasks = [identity]
    try:
        await _until(entered.is_set)
        review = asyncio.create_task(worker.review(evidence(), deadline=time.monotonic() + 5))
        tasks.append(review)
        await _until(lambda: worker._waiters == 1)
        assert starts == ["identity"] and not review.done()
        assert await asyncio.wait_for(
            worker.assert_identity(deadline=time.monotonic() + 1, idle=True), timeout=.5
        ) is False
        assert worker._waiters == 1, "an idle monitor probe must never join the caller queue"
        with pytest.raises(TimeoutError):
            await worker.assert_identity(deadline=time.monotonic() + .03)
        assert starts == ["identity"], "expired queued identity work must never dispatch"
        release.set()
        assert await identity is True
        assert await review == (True, "policy_allow")
        assert starts == ["identity", "review"]
        assert maximum_active == 1
    finally:
        await _finish(worker, tasks, release)


@pytest.mark.asyncio
async def test_identity_and_review_waiters_share_the_same_eight_request_bound():
    evaluator, worker = await _fixture_worker()
    entered, release = threading.Event(), threading.Event()
    calls = []

    def full_identity():
        calls.append("identity")
        entered.set()
        if not release.wait(4):
            raise AssertionError("synthetic identity fixture was not released")

    evaluator.assert_identity = full_identity
    active = asyncio.create_task(worker.assert_identity(deadline=time.monotonic() + 5))
    tasks = [active]
    try:
        await _until(entered.is_set)
        for index in range(8):
            coroutine = (
                worker.assert_identity(deadline=time.monotonic() + 5)
                if index % 2 == 0
                else worker.review(evidence(), deadline=time.monotonic() + 5)
            )
            tasks.append(asyncio.create_task(coroutine))
        await _until(lambda: worker._waiters == 8)
        with pytest.raises(ReviewerServiceUnavailable, match="capacity"):
            await worker.assert_identity(deadline=time.monotonic() + 1)
        with pytest.raises(ReviewerServiceUnavailable, match="capacity"):
            await worker.review(evidence(), deadline=time.monotonic() + 1)
        assert await worker.assert_identity(deadline=time.monotonic() + 1, idle=True) is False
        # Cancelling work that never acquired custody must not close the owner
        # or create replacement jobs. The physically active hash still owns it.
        for task in tasks[1:]:
            task.cancel()
        await asyncio.gather(*tasks[1:], return_exceptions=True)
        assert calls == ["identity"] and worker._closed is False
        release.set()
        assert await active is True
        assert await worker.review(evidence(), deadline=time.monotonic() + 1) == (True, "policy_allow")
    finally:
        await _finish(worker, tasks, release)


@pytest.mark.asyncio
async def test_cancelled_identity_holds_capacity_until_physical_return_and_fresh_recheck():
    evaluator, worker = await _fixture_worker()
    entered, release = threading.Event(), threading.Event()
    calls = []

    def full_identity():
        calls.append(len(calls) + 1)
        if len(calls) == 1:
            entered.set()
            if not release.wait(4):
                raise AssertionError("synthetic identity fixture was not released")

    evaluator.assert_identity = full_identity
    task = asyncio.create_task(worker.assert_identity(deadline=time.monotonic() + 5))
    try:
        await _until(entered.is_set)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert worker._closed is True and worker._active is not None
        assert await worker.cancellation_retirement() == "draining"
        with pytest.raises(ReviewerServiceUnavailable):
            await worker.review(evidence(), deadline=time.monotonic() + 1)
        assert calls == [1]
        release.set()
        await _until(lambda: worker._active is None)
        assert worker._closed is True, "physical completion alone cannot reopen admission"
        assert await worker.cancellation_retirement() == "healthy"
        assert calls == [1, 2], "healthy recovery requires a new full identity check"
        assert worker._closed is False
        assert await worker.review(evidence(), deadline=time.monotonic() + 1) == (True, "policy_allow")
    finally:
        await _finish(worker, [task], release)


@pytest.mark.asyncio
async def test_permanent_close_cannot_be_reopened_by_completed_cancellation_recovery():
    evaluator, worker = await _fixture_worker()
    entered, release = threading.Event(), threading.Event()
    calls = []

    def full_identity():
        calls.append(1)
        entered.set()
        if not release.wait(4):
            raise AssertionError("synthetic identity fixture was not released")

    evaluator.assert_identity = full_identity
    task = asyncio.create_task(worker.assert_identity(deadline=time.monotonic() + 5))
    try:
        await _until(entered.is_set)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        release.set()
        await _until(lambda: worker._active is None)
        await worker.close()
        with pytest.raises(ReviewerServiceUnavailable):
            await worker.cancellation_retirement()
        assert worker._closed is True and worker._stopping is True
        assert calls == [1], "permanent closure must not start a recovery hash"
    finally:
        await _finish(worker, [task], release)


@pytest.mark.asyncio
async def test_permanent_close_wins_a_race_with_an_inflight_fresh_recovery_hash():
    evaluator, worker = await _fixture_worker()
    original_entered, original_release = threading.Event(), threading.Event()
    recovery_entered, recovery_release = threading.Event(), threading.Event()
    calls = []

    def full_identity():
        calls.append(len(calls) + 1)
        entered, release = (
            (original_entered, original_release)
            if len(calls) == 1
            else (recovery_entered, recovery_release)
        )
        entered.set()
        if not release.wait(4):
            raise AssertionError("synthetic identity fixture was not released")

    evaluator.assert_identity = full_identity
    task = asyncio.create_task(worker.assert_identity(deadline=time.monotonic() + 5))
    tasks = [task]
    try:
        await _until(original_entered.is_set)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        original_release.set()
        await _until(lambda: worker._active is None)
        recovery = asyncio.create_task(worker.cancellation_retirement())
        tasks.append(recovery)
        await _until(recovery_entered.is_set)
        stopping = asyncio.create_task(worker.close())
        tasks.append(stopping)
        await _until(lambda: worker._stopping is True)
        recovery_release.set()
        with pytest.raises(ReviewerServiceUnavailable):
            await recovery
        # close() preserves the owned function's intentional cancellation
        # error. That conservative terminal hold must not be mistaken for a
        # successful renewal or permission to reopen the worker.
        with pytest.raises(ReviewerServiceUnavailable, match="identity request expired"):
            await stopping
        await _until(lambda: worker._active is None)
        assert worker._closed is True and worker._stopping is True
        assert calls == [1, 2]
        with pytest.raises(ReviewerServiceUnavailable):
            await worker.assert_identity(deadline=time.monotonic() + 1)
    finally:
        await _finish(worker, tasks, original_release, recovery_release)


@pytest.mark.asyncio
async def test_failed_lifespan_startup_closes_the_owned_worker_before_exit():
    _, evaluator, _, app, _ = composition()
    worker = app.state.review_worker
    entered_application = False

    def unavailable_identity():
        raise RuntimeError("synthetic artifact identity failure")

    evaluator.assert_identity = unavailable_identity
    try:
        with pytest.raises(ReviewerServiceUnavailable, match="identity unavailable"):
            async with app.router.lifespan_context(app):
                entered_application = True
        assert entered_application is False
        assert worker._stopping is True and worker._closed is True
        assert worker._active is None
        with pytest.raises(RuntimeError, match="shutdown"):
            worker._executor.submit(lambda: None)
        with pytest.raises(ReviewerServiceUnavailable):
            await worker.assert_identity(deadline=time.monotonic() + 1)
    finally:
        await worker.close()


@pytest.mark.asyncio
async def test_cancelled_lifespan_startup_retains_the_owner_until_its_hash_physically_returns():
    _, evaluator, _, app, _ = composition()
    worker = app.state.review_worker
    entered_hash, release_hash = threading.Event(), threading.Event()
    entered_application = False

    def blocking_identity():
        entered_hash.set()
        if not release_hash.wait(4):
            raise AssertionError("synthetic startup identity fixture was not released")

    evaluator.assert_identity = blocking_identity

    async def startup():
        nonlocal entered_application
        async with app.router.lifespan_context(app):
            entered_application = True

    task = asyncio.create_task(startup())
    try:
        await _until(entered_hash.is_set)
        task.cancel()
        await _until(lambda: worker._stopping is True)
        assert entered_application is False and worker._closed is True
        assert not task.done(), "cancelled startup must retain its physically active worker"
        assert worker._active is not None and not worker._active.done()
        release_hash.set()
        # The full hash observes its cancellation only after returning. Its
        # terminal shutdown failure cannot grant a renewal or ready response.
        with pytest.raises(ReviewerServiceUnavailable, match="identity request expired"):
            await task
        await _until(lambda: worker._active is None)
        assert worker._stopping is True and worker._closed is True
        assert entered_application is False
        with pytest.raises(RuntimeError, match="shutdown"):
            worker._executor.submit(lambda: None)
        with pytest.raises(ReviewerServiceUnavailable):
            await worker.assert_identity(deadline=time.monotonic() + 1)
    finally:
        await _finish(worker, [task], release_hash)


def test_terminal_physical_join_defers_interrupt_until_retained_future_and_executor_finish():
    """Scheduling fixture only: no real model, native process, or OS signal."""
    from concurrent.futures import Future

    retained = Future()
    timers = []
    shutdown_observations = []

    class InterruptedWait:
        interrupted = False

        def done(self):
            return retained.done()

        def result(self, *, timeout):
            if not self.interrupted:
                self.interrupted = True
                timer = threading.Timer(.02, lambda: retained.set_result(None))
                timers.append(timer)
                timer.start()
                raise KeyboardInterrupt("synthetic terminal-join interrupt")
            return retained.result(timeout=timeout)

    class ExecutorFixture:
        def shutdown(self, *, wait, cancel_futures):
            shutdown_observations.append((wait, cancel_futures, retained.done()))

    # Construct only the terminal ownership state, without opening an executor
    # or pretending that a synthetic evaluator is a qualified native model.
    worker = object.__new__(BoundedReviewWorker)
    worker._active = InterruptedWait()
    worker._cancel = threading.Event()
    worker._executor = ExecutorFixture()
    worker._stopping = worker._closed = False
    try:
        with pytest.raises(KeyboardInterrupt, match="synthetic terminal-join interrupt"):
            worker.finish_physical_close()
        assert retained.done()
        assert shutdown_observations == [(True, True, True)]
        assert worker._stopping is True and worker._closed is True
        assert worker._cancel.is_set()
    finally:
        for timer in timers:
            timer.join(timeout=1)
            assert not timer.is_alive()


@pytest.mark.asyncio
async def test_lease_monitor_stops_admission_while_an_owned_hash_is_physically_blocked():
    """Fake-server scheduling proof, not a native renewal/exit-75 qualification."""
    from skeleton.ai.runtime.inference.reviewer_service import _serve_until_renewal

    evaluator, worker = await _fixture_worker()
    entered, release = threading.Event(), threading.Event()
    calls = []

    def full_identity():
        calls.append(1)
        entered.set()
        if not release.wait(4):
            raise AssertionError("synthetic lease-boundary hash was not released")

    class ServerFixture:
        started = True
        should_exit = False

        async def serve(self):
            while not self.should_exit:
                await asyncio.sleep(.001)

    evaluator.assert_identity = full_identity
    task = asyncio.create_task(worker.assert_identity(deadline=time.monotonic() + 5))
    try:
        await _until(entered.is_set)
        server = ServerFixture()
        async with asyncio.timeout(1):
            # The monitor's declared renewal margin is 35 seconds. A fake
            # server intentionally has no lifespan/native process to retire.
            assert await _serve_until_renewal(
                server, worker, session_deadline=time.monotonic() + 35.03
            ) is True
        assert server.should_exit is True
        assert worker._stopping is True and worker._closed is True
        assert calls == [1], "the lease monitor must not dispatch a second hash"
        assert worker._active is not None and not worker._active.done()
        assert not task.done(), "logical renewal cannot release physical hash custody"
        release.set()
        with pytest.raises(ReviewerServiceUnavailable, match="stopped"):
            await task
        await _until(lambda: worker._active is None)
    finally:
        await _finish(worker, [task], release)
