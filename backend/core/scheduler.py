"""
core/scheduler.py — Stage E1 background task runner (APScheduler, async).

A single process-wide AsyncIOScheduler that runs the fabric's autonomic upkeep:

  * ``lafs_online_sweep``  — periodic self-learning sweep (compounds the brain).
  * ``legion_drill``       — small periodic legion wave so competency keeps
                             rising even when no user is present ("training").
  * ``fabric_snapshot``    — force-persist the Ω-fabric + delta memory.

Intervals are read from settings (with safe defaults) and every job is wrapped
so a failure is logged to the PROOD event bus but never crashes the loop.
"""
from __future__ import annotations

import asyncio
import inspect
import time
from datetime import datetime, timezone
from typing import Dict, List, Optional

_scheduler = None          # AsyncIOScheduler singleton
_scheduler_close_owner = None
_scheduler_close_task = None
_SCHEDULER_DRAIN_SECONDS = 12
_SCHEDULER_SHUTDOWN_SECONDS = 5
_last_runs: Dict[str, dict] = {}


async def _safe(job_name: str, coro):
    t0 = time.time()
    try:
        result = await coro
        _last_runs[job_name] = {"ok": True, "ts": time.time(),
                                "ms": round((time.time() - t0) * 1000, 1),
                                "result": result}
    except Exception:  # noqa: BLE001
        _last_runs[job_name] = {"ok": False, "ts": time.time(), "error": "job_failed"}
        try:
            from gameforge.prood import event_bus
            await event_bus.publish("scheduler.job.fail", {"job": job_name, "error": "job_failed"})
        except Exception:  # noqa: BLE001
            pass


# ── jobs ───────────────────────────────────────────────────────
async def lafs_online_sweep():
    from routes.lafs import sweep_online
    return await _safe("lafs_online_sweep", sweep_online(count=3))


async def legion_drill():
    async def _drill():
        from gameforge.omega import legion_command
        # rotate a light training wave across the whole army
        return await legion_command.jeeves_mobilize_all(wave_size=120, directive="autonomic drill")
    return await _safe("legion_drill", _drill())


async def fabric_snapshot():
    async def _snap():
        from gameforge.omega.integration import omega_fabric
        await omega_fabric._persist_state(force=True)
        return {"persisted": True}
    return await _safe("fabric_snapshot", _snap())


async def studio_campaign_recovery():
    """Recover bounded, explicitly authorized campaigns in the existing scheduler."""
    from core.game_studio_learning import ensure_campaign_indexes, recover_studio_campaigns

    async def recover():
        await ensure_campaign_indexes()
        return await recover_studio_campaigns(limit=32)

    return await _safe("studio_campaign_recovery", recover())


async def prood_event_recovery():
    """Replay locally committed events even when no new publisher is active."""
    from gameforge.prood.event_sink import flush_pending_events
    # Do not publish an event about failure of this very event sink: recursion
    # would fill the outbox during a database outage.
    t0 = time.time()
    try:
        result = await flush_pending_events(limit=128)
        _last_runs["prood_event_recovery"] = {"ok": True, "ts": t0, "result": result}
    except Exception:
        _last_runs["prood_event_recovery"] = {"ok": False, "ts": t0, "error": "journal_unavailable"}


async def crawler_recovery():
    """Consume explicit finite crawler grants through the existing scheduler."""
    from core.dragon_crawler import recover_crawler_runs

    return await _safe("crawler_recovery", recover_crawler_runs(limit=16))


async def idle_augment():
    """If Jeeves has been idle > 4h, SPEND the whole free-tier budget augmenting
    his knowledge — run online-learning sweeps whose accepted sheets queue for
    jury review (compounding the wiki while nobody is watching)."""
    async def _aug():
        from gameforge.jeeves.free_tier import free_tier
        if not free_tier.should_augment_idle():
            return {"augmented": False, "idle_seconds": round(free_tier.idle_seconds(), 1)}
        from routes.lafs import sweep_online
        learned = 0
        # spend free units in batches until the window budget is exhausted
        while free_tier.free_remaining() > 0:
            free_tier.free_used += 4
            res = await sweep_online(count=4)
            learned += res.get("learned_count", 0)
            # queue newly learned sheets for jury review
            try:
                from gameforge.lafs import lafs
                for r in res.get("results", []):
                    if r.get("sheet_id"):
                        lafs.queue_for_jury(r["sheet_id"], reason="idle_augment")
            except Exception:  # noqa: BLE001
                pass
            if learned > 40:
                break
        free_tier.idle_augmentations += 1
        free_tier.touch()  # reset idle after augmenting
        return {"augmented": True, "sheets_learned": learned}
    return await _safe("idle_augment", _aug())


# ── lifecycle ──────────────────────────────────────────────────
def start_scheduler() -> bool:
    global _scheduler, _scheduler_close_owner, _scheduler_close_task
    if _scheduler is not None:
        return False
    try:
        from apscheduler.schedulers.asyncio import AsyncIOScheduler
    except Exception:  # noqa: BLE001
        return False
    sch = AsyncIOScheduler(timezone="UTC")
    # sane defaults; short enough to be demonstrable, long enough to be cheap
    sch.add_job(lafs_online_sweep, "interval", minutes=30, id="lafs_online_sweep",
                max_instances=1, coalesce=True)
    sch.add_job(legion_drill, "interval", minutes=10, id="legion_drill",
                max_instances=1, coalesce=True)
    sch.add_job(fabric_snapshot, "interval", minutes=5, id="fabric_snapshot",
                max_instances=1, coalesce=True)
    sch.add_job(idle_augment, "interval", minutes=15, id="idle_augment",
                max_instances=1, coalesce=True)
    sch.add_job(studio_campaign_recovery, "interval", seconds=30, id="studio_campaign_recovery",
                next_run_time=datetime.now(timezone.utc), max_instances=1, coalesce=True,
                misfire_grace_time=30)
    sch.add_job(crawler_recovery, "interval", seconds=10, id="crawler_recovery",
                next_run_time=datetime.now(timezone.utc), max_instances=1, coalesce=True,
                misfire_grace_time=10)
    sch.add_job(prood_event_recovery, "interval", seconds=15, id="prood_event_recovery",
                next_run_time=datetime.now(timezone.utc), max_instances=1, coalesce=True,
                misfire_grace_time=15)
    try:
        sch.start()
    except Exception:  # noqa: BLE001
        return False
    _scheduler = sch
    _scheduler_close_owner = _scheduler_close_task = None
    return True


class SchedulerDrainError(RuntimeError):
    """The exact owned scheduler and its admitted async jobs did not drain."""


def _shutdown_event_mask():
    from apscheduler.events import EVENT_SCHEDULER_SHUTDOWN
    return EVENT_SCHEDULER_SHUTDOWN


async def _close_scheduler_owned(expected_scheduler):
    global _scheduler
    if _scheduler is not expected_scheduler:
        raise SchedulerDrainError("scheduler owner changed before drain")
    known = {"prood_event_recovery": prood_event_recovery,
             "crawler_recovery": crawler_recovery,
             "studio_campaign_recovery": studio_campaign_recovery,
             "lafs_online_sweep": lafs_online_sweep,
             "legion_drill": legion_drill,
             "fabric_snapshot": fabric_snapshot,
             "idle_augment": idle_augment}
    jobs = expected_scheduler.get_jobs()
    if (len(jobs) != len(known) or {job.id for job in jobs} != set(known)
            or any(job.func is not known[job.id] or not inspect.iscoroutinefunction(job.func)
                   for job in jobs)):
        raise SchedulerDrainError("scheduler job inventory differs from the existing async owner")
    # pause() is synchronous. Its event-loop callback cannot submit another
    # job between this point and retaining the default async executor's tasks.
    expected_scheduler.pause()
    executors = expected_scheduler._executors
    if set(executors) != {"default"}:
        raise SchedulerDrainError("unadmitted scheduler executor requires operator review")
    pending = tuple(executors["default"]._pending_futures)
    loop = asyncio.get_running_loop()
    if any(not isinstance(task, asyncio.Task) or task.get_loop() is not loop for task in pending):
        raise SchedulerDrainError("scheduler physical async task custody is unavailable")
    for task in pending:
        if not task.done():
            task.cancel()
    if pending:
        _, still_running = await asyncio.wait(pending, timeout=_SCHEDULER_DRAIN_SECONDS)
        if still_running:
            # Do not call shutdown(), which clears the executor's retained
            # handles. Paused admission and the exact surviving tasks remain.
            raise SchedulerDrainError("scheduler jobs did not physically leave their async owners")
        for task in pending:
            if not task.cancelled():
                task.exception()  # Observe terminal job errors without exposing text.
    stopped = asyncio.Event()
    def observe_shutdown(_event):
        stopped.set()
    mask = _shutdown_event_mask()
    expected_scheduler.add_listener(observe_shutdown, mask)
    try:
        # AsyncIOScheduler.shutdown schedules a callback rather than awaiting
        # it. Its final event is the acknowledgement, not its immediate return.
        expected_scheduler.shutdown(wait=False)
        try:
            async with asyncio.timeout(_SCHEDULER_SHUTDOWN_SECONDS):
                await stopped.wait()
        except TimeoutError:
            raise SchedulerDrainError("scheduler shutdown acknowledgement was not observed") from None
        if expected_scheduler.running:
            raise SchedulerDrainError("scheduler remained active after shutdown acknowledgement")
    finally:
        expected_scheduler.remove_listener(observe_shutdown)
    if _scheduler is not expected_scheduler:
        raise SchedulerDrainError("scheduler owner changed during drain")
    _scheduler = None


async def close_scheduler(expected_scheduler) -> None:
    """Drain only the scheduler retained by this lifespan after successful start.

    Repeated caller cancellation never releases source custody ahead of the
    retained async job tasks. Thread executors or changed jobs are explicit holds.
    """
    global _scheduler_close_owner, _scheduler_close_task
    if expected_scheduler is None or (expected_scheduler is not _scheduler
            and expected_scheduler is not _scheduler_close_owner):
        raise SchedulerDrainError("unknown scheduler owner cannot be closed")
    if _scheduler_close_owner is None:
        _scheduler_close_owner = expected_scheduler
        _scheduler_close_task = asyncio.create_task(_close_scheduler_owned(expected_scheduler),
            name="canonical-scheduler-drain")
    if _scheduler_close_owner is not expected_scheduler or _scheduler_close_task is None:
        raise SchedulerDrainError("scheduler drain owner differs")
    cancelled = False
    while not _scheduler_close_task.done():
        try:
            await asyncio.shield(_scheduler_close_task)
        except asyncio.CancelledError:
            cancelled = True
    _scheduler_close_task.result()
    if cancelled:
        raise asyncio.CancelledError


def scheduler_status() -> Dict:
    if _scheduler is None:
        return {"running": False, "jobs": [], "last_runs": _last_runs}
    jobs = [{"id": j.id, "next_run": str(j.next_run_time)} for j in _scheduler.get_jobs()]
    return {"running": True, "jobs": jobs, "last_runs": _last_runs}


async def run_job_now(job_id: str) -> Dict:
    """Manually trigger a scheduled job (for demos / ops)."""
    mapping = {"prood_event_recovery": prood_event_recovery,
               "crawler_recovery": crawler_recovery,
               "studio_campaign_recovery": studio_campaign_recovery,
               "lafs_online_sweep": lafs_online_sweep,
               "legion_drill": legion_drill,
               "fabric_snapshot": fabric_snapshot,
               "idle_augment": idle_augment}
    fn = mapping.get(job_id)
    if not fn:
        return {"ok": False, "error": "unknown_job"}
    await fn()
    return {"ok": True, "job": job_id, "last_run": _last_runs.get(job_id)}


__all__ = ["start_scheduler", "close_scheduler", "scheduler_status", "run_job_now"]
