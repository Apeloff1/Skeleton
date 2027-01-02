"""Source admission must commit before the existing engine can invoke a provider."""
from types import SimpleNamespace

import httpx
import pytest

from core.engine_client import EngineClient, EngineClientConfig, EngineProtocolError
from backend.tests.test_engine_client import _command


class Dispatch:
    canonical_source_epoch = SimpleNamespace(source_binding=object())
    def __init__(self, events, *, state='submitting', cancelled=False):
        self.events, self.state, self.cancelled = events, state, cancelled
    async def chat_dispatch_state(self, *args, **kwargs):
        self.events.append('read')
        return {'state': self.state, 'cancel_requested': self.cancelled}
    async def chat_dispatch(self, *args, **kwargs):
        assert kwargs['action'] == 'admitted'
        self.events.append('source-admitted')
        self.state = 'admitted'
        return {'state': self.state, 'cancel_requested': self.cancelled}


class Engine:
    def __init__(self, events, source, command, *, state='held'):
        self.events, self.source, self.command, self.state = events, source, command, state
        self.model_calls = 0
    async def submit(self, command, *, defer_start):
        assert command is self.command and defer_start is True
        self.events.append('engine-held')
        return {'execution_id': command.execution_request.execution_id,
                'operation_id': command.operation.operation_id, 'start_state': self.state}
    _validate_ack_identity = staticmethod(EngineClient._validate_ack_identity)
    async def start_execution(self, command):
        assert command is self.command and self.source.state == 'admitted'
        self.events.append('explicit-start')
        if self.state != 'started':
            self.model_calls += 1
        self.state = 'started'
    async def cancel(self, *args, **kwargs):
        self.events.append('cancel')


@pytest.mark.asyncio
async def test_actual_prepared_route_helper_orders_held_admitted_start_and_exact_resume(monkeypatch):
    from routes import ai
    command, events = _command(), []
    source = Dispatch(events)
    engine = Engine(events, source, command)
    monkeypatch.setattr(ai, 'conversation_authority', source)
    args = dict(thread_id='thread', message_id='message', metadata={'record_digest': 'd' * 64}, tenant_id='tenant', owner_id='owner')
    await ai._submit_prepared_engine_execution(engine, command, **args)
    assert events == ['engine-held', 'read', 'source-admitted', 'explicit-start']
    events.clear()
    await ai._submit_prepared_engine_execution(engine, command, **args)
    assert events == ['engine-held', 'read', 'explicit-start']
    assert engine.model_calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['cancelled', 'already-started-without-source', 'source-failed'])
async def test_cancelled_uncertain_or_unbound_admission_never_silently_starts(monkeypatch, case):
    from routes import ai
    command, events = _command(), []
    source = Dispatch(events, cancelled=case == 'cancelled')
    engine = Engine(events, source, command, state='started' if case == 'already-started-without-source' else 'held')
    monkeypatch.setattr(ai, 'conversation_authority', source)
    if case == 'source-failed':
        async def fail(*args, **kwargs):
            events.append('source-failed')
            raise RuntimeError('fixture source CAS failure')
        source.chat_dispatch = fail
    args = dict(thread_id='thread', message_id='message', metadata={'record_digest': 'd' * 64}, tenant_id='tenant', owner_id='owner')
    if case == 'cancelled':
        await ai._submit_prepared_engine_execution(engine, command, **args)
        assert events[-1] == 'cancel'
    else:
        with pytest.raises((EngineProtocolError, RuntimeError)):
            await ai._submit_prepared_engine_execution(engine, command, **args)
    assert 'explicit-start' not in events and engine.model_calls == 0
    assert events.count('engine-held') == 1


@pytest.mark.asyncio
async def test_real_engine_client_sends_closed_held_and_exact_start_wire_contract():
    command, calls = _command(), []
    async def transport(request):
        import json
        calls.append((request.url.path, json.loads(request.content)))
        return httpx.Response(202, json={'execution_id': command.execution_request.execution_id,
            'operation_id': command.operation.operation_id,
            'start_state': 'held' if request.url.path.endswith('/executions') else 'started'})
    client = EngineClient(EngineClientConfig(base_url='http://engine', service_token='fixture-' + 'x' * 40),
        transport=httpx.MockTransport(transport))
    await client.submit(command, defer_start=True)
    await client.start_execution(command)
    assert calls[0][1] == {'actor_id': command.operation.actor_id, 'tenant_id': command.operation.tenant_id,
        'command': command.as_dict(), 'defer_start': True}
    assert calls[1] == ('/api/v1/engine/executions/' + command.execution_request.execution_id + '/start',
        {'actor_id': command.operation.actor_id, 'tenant_id': command.operation.tenant_id,
         'submission_digest': command.submission_digest})
