"""Physical hash drainage and fresh v2 scope proofs; native identities are fixtures."""
import asyncio
from types import SimpleNamespace
import threading
import time

import pytest

from skeleton.ai.runtime.inference import compose_activation as activation
from tests.test_execution_scoped_mongo_activation_20261127 import gate_fixture
from backend.tests.test_guarded_source_custody import real_sources  # noqa: F401


@pytest.mark.asyncio
async def test_worker_constructs_without_a_running_loop_and_checks_on_owned_thread():
    threads = []
    worker = await asyncio.to_thread(activation._ScopedNativeIdentityWorker,
                                    lambda: threads.append(threading.get_ident()))
    try:
        await worker.run()
        assert threads and threads[0] != threading.get_ident()
        assert worker._thread is None and not worker._capacity.locked()
    finally:
        await worker.close()


@pytest.mark.asyncio
async def test_cancelled_hash_keeps_capacity_and_revoke_drains_before_native_close():
    entered, release = threading.Event(), threading.Event()
    calls = []
    def check():
        calls.append(threading.get_ident())
        entered.set()
        assert release.wait(3)
    worker = activation._ScopedNativeIdentityWorker(check)
    first = asyncio.create_task(worker.run())
    while not entered.is_set():
        await asyncio.sleep(.001)
    physical = worker._thread
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    waiting = asyncio.create_task(worker.run())
    await asyncio.sleep(.02)  # The event loop remains responsive to cancellation/admission.
    assert physical.is_alive() and worker._capacity.locked() and len(calls) == 1
    native_closed = []
    async def revoke_then_close_native():
        await worker.close()
        native_closed.append(True)
    closing = asyncio.create_task(revoke_then_close_native())
    await asyncio.sleep(.01)
    assert not closing.done() and not native_closed
    closing.cancel()
    await asyncio.sleep(.01)
    assert not closing.done() and physical.is_alive()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await closing
    with pytest.raises(activation.ActivationBlocked):
        await waiting
    assert not physical.is_alive() and worker._thread is None and not native_closed
    with pytest.raises(activation.ActivationBlocked):
        await worker.run()
    await worker.close()


@pytest.mark.asyncio
async def test_identity_worker_accepts_only_eight_waiters_and_serializes_physical_checks():
    entered, release = threading.Event(), threading.Event()
    calls = []
    def check():
        calls.append(threading.get_ident())
        entered.set()
        assert release.wait(3)
    worker = activation._ScopedNativeIdentityWorker(check)
    first = asyncio.create_task(worker.run())
    while not entered.is_set():
        await asyncio.sleep(.001)
    waiters = [asyncio.create_task(worker.run()) for _ in range(8)]
    await asyncio.sleep(.01)
    try:
        assert worker._waiters == 8 and len(calls) == 1
        with pytest.raises(activation.ActivationBlocked, match='capacity'):
            await worker.run()
        release.set()
        await asyncio.gather(first, *waiters)
        assert len(calls) == 9 and worker._thread is None
    finally:
        release.set()
        await worker.close()


@pytest.mark.asyncio
async def test_uncertain_physical_drain_holds_permanently_and_can_finish_later(monkeypatch):
    entered, release = threading.Event(), threading.Event()
    def check():
        entered.set()
        assert release.wait(3)
    worker = activation._ScopedNativeIdentityWorker(check)
    call = asyncio.create_task(worker.run())
    while not entered.is_set():
        await asyncio.sleep(.001)
    monkeypatch.setattr(activation, '_SCOPED_IDENTITY_DRAIN_SECONDS', .02)
    try:
        with pytest.raises(activation.ActivationBlocked, match='drainage'):
            await worker.close()
        assert worker._thread.is_alive() and worker._capacity.locked()
        with pytest.raises(activation.ActivationBlocked):
            await worker.run()
    finally:
        release.set()
        await call
        await worker.close()


@pytest.mark.asyncio
async def test_each_boundary_performs_one_full_current_hash_off_loop(real_sources):
    gate, *_ = await gate_fixture(real_sources)
    observed = []
    gate._backend.assert_identity = lambda: observed.append(threading.get_ident())
    try:
        await gate._verify_backend_owned()
        assert len(observed) == 1 and observed[0] != threading.get_ident()
    finally:
        await gate.revoke()


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['model', 'runtime', 'tokenizer', 'session', 'pid', 'dead-child'])
async def test_native_drift_during_final_source_await_cannot_publish(real_sources, monkeypatch, change):
    gate, *_ = await gate_fixture(real_sources)
    original = gate._source_verifier.verify
    calls = 0
    async def mutate(**scope):
        nonlocal calls
        expiry = await original(**scope)
        calls += 1
        if calls == 2:
            if change in {'model', 'runtime', 'tokenizer'}:
                setattr(gate._backend, '_' + change + '_digest', '9' * 64)
            elif change == 'dead-child':
                def dead():
                    raise RuntimeError('explicit dead native fixture')
                gate._backend.check_readiness = dead
            else:
                gate._backend._custody['session_id' if change == 'session' else 'pid'] = 'changed-fixture'
        return expiry
    monkeypatch.setattr(gate._source_verifier, 'verify', mutate)
    try:
        with pytest.raises(activation.ActivationBlocked):
            await gate._probe_scope(dict(tenant_id='tenant', actor_id='owner', context_id='context'))
        assert calls == 2
    finally:
        await gate.revoke()


@pytest.mark.asyncio
@pytest.mark.parametrize('expiry', ['source', 'reviewer', 'total'])
async def test_expired_current_call_proofs_never_publish(real_sources, monkeypatch, expiry):
    gate, *_ = await gate_fixture(real_sources)
    wall, offset = [100.9], [0.0]
    real_monotonic = time.monotonic
    monkeypatch.setattr(activation, 'time', SimpleNamespace(
        time=lambda: wall[0], monotonic=lambda: real_monotonic() + offset[0]))
    source = gate._source_verifier.verify
    reviewer = gate._reviewer_verifier.verify
    calls = 0
    async def review(**scope):
        observed_expiry = await reviewer(**scope)
        if expiry == 'reviewer':
            wall[0] = 126.0
        return observed_expiry
    async def attest(**scope):
        nonlocal calls
        observed_expiry = await source(**scope)
        calls += 1
        if calls == 2:
            if expiry == 'source':
                wall[0] = 110.1  # floor(100.9)+10 expired; float+10 would wrongly allow.
            elif expiry == 'reviewer':
                wall[0] = 130.1  # Reviewer expired, while the final source proof remains fresh.
            else:
                offset[0] = 31.0
        return observed_expiry
    monkeypatch.setattr(gate._reviewer_verifier, 'verify', review)
    monkeypatch.setattr(gate._source_verifier, 'verify', attest)
    try:
        with pytest.raises(activation.ActivationBlocked, match='expired'):
            await gate._probe_scope(dict(tenant_id='tenant', actor_id='owner', context_id='context'))
    finally:
        await gate.revoke()


@pytest.mark.asyncio
async def test_final_source_challenge_does_not_hide_writer_retirement(real_sources, monkeypatch):
    gate, _, _, custodian, _ = await gate_fixture(real_sources)
    original = gate._source_verifier.verify
    calls = 0
    async def retire(**scope):
        nonlocal calls
        expiry = await original(**scope)
        calls += 1
        if calls == 2:
            await custodian.close()
        return expiry
    monkeypatch.setattr(gate._source_verifier, 'verify', retire)
    try:
        with pytest.raises(activation.ActivationBlocked):
            await gate._probe_scope(dict(tenant_id='tenant', actor_id='owner', context_id='context'))
    finally:
        await gate.revoke()


@pytest.mark.asyncio
async def test_actual_signed_expiry_can_deny_when_preestimate_is_still_fresh(real_sources, monkeypatch):
    from skeleton.persistence import source_writer_custody as protocol
    gate, *_ = await gate_fixture(real_sources)
    original = gate._source_verifier.verify
    base = int(time.time()) + .9
    wall = [base]
    monkeypatch.setattr(activation, 'time', SimpleNamespace(time=lambda: wall[0], monotonic=time.monotonic))
    observed, calls = [], 0
    async def attest(**scope):
        nonlocal calls
        calls += 1
        if calls == 1:
            return await original(**scope)
        with monkeypatch.context() as transient:
            transient.setattr(protocol, 'time', SimpleNamespace(time=lambda: base - 1))
            expiry = await original(**scope)
        observed.append(expiry)
        wall[0] = int(base) + 9.1
        return expiry
    monkeypatch.setattr(gate._source_verifier, 'verify', attest)
    try:
        with pytest.raises(activation.ActivationBlocked, match='proof expired before publication'):
            await gate._probe_scope(dict(tenant_id='tenant', actor_id='owner', context_id='context'))
        assert len(observed) == 1 and observed[0] <= wall[0] < int(base) + 10
        assert wall[0] >= base
    finally:
        await gate.revoke()


@pytest.mark.asyncio
@pytest.mark.parametrize('field', ['source', 'reviewer'])
@pytest.mark.parametrize('invalid', [None, True, 0, 2**63])
async def test_malformed_verified_expiry_cannot_publish(real_sources, monkeypatch, field, invalid):
    gate, *_ = await gate_fixture(real_sources)
    owner = gate._source_verifier if field == 'source' else gate._reviewer_verifier
    original = owner.verify
    async def corrupt(**scope):
        await original(**scope)
        return invalid
    monkeypatch.setattr(owner, 'verify', corrupt)
    try:
        with pytest.raises(activation.ActivationBlocked, match='verified ' + field + ' proof expiry unavailable'):
            await gate._probe_scope(dict(tenant_id='tenant', actor_id='owner', context_id='context'))
    finally:
        await gate.revoke()


@pytest.mark.asyncio
async def test_positive_scope_consumes_fresh_original_verified_expiries(real_sources, monkeypatch):
    gate, *_ = await gate_fixture(real_sources)
    source, reviewer = gate._source_verifier.verify, gate._reviewer_verifier.verify
    observed = {'source': [], 'reviewer': []}
    async def attest(**scope):
        expiry = await source(**scope)
        observed['source'].append(expiry)
        return expiry
    async def review(**scope):
        expiry = await reviewer(**scope)
        observed['reviewer'].append(expiry)
        return expiry
    monkeypatch.setattr(gate._source_verifier, 'verify', attest)
    monkeypatch.setattr(gate._reviewer_verifier, 'verify', review)
    try:
        epoch, _ = await gate._probe_scope(dict(tenant_id='tenant', actor_id='owner', context_id='context'))
        assert epoch == 2 and len(observed['source']) == 2 and len(observed['reviewer']) == 1
        assert all(type(value) is int and value > time.time()
                   for values in observed.values() for value in values)
    finally:
        await gate.revoke()
