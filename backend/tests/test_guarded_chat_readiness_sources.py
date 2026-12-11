"""Capability truth follows guarded source custody, not capture health alone."""
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from backend.tests.chat_runtime_fixtures import chat_runtime  # noqa: F401
from skeleton.persistence.source_writer_custody import SourceDeploymentBinding


def bound_sources(h, *, missing_epoch=False):
    h.authority._source_epoch_required = True
    h.authority.canonical_source_epoch = None if missing_epoch else SimpleNamespace(source_binding=
        SourceDeploymentBinding('readiness-test', 1, 'test-rs', 'test_app', 'test_memory', 'test_epoch', 'a' * 64))


@pytest.mark.asyncio
@pytest.mark.parametrize('guarded,capture_healthy,expected', [(True, True, False), (True, False, False),
    (False, True, True), (False, False, False)])
async def test_chat_capture_capability_does_not_promote_standalone_capture_health(
    chat_runtime, monkeypatch, guarded, capture_healthy, expected,
):
    h = chat_runtime
    from core.dragon_crawler import crawler_application
    if guarded:
        bound_sources(h)
    async def capture_readiness():
        return {'available': capture_healthy, 'code': 'ready' if capture_healthy else 'crawler_unavailable'}
    async def model_catalog(*args, **kwargs):
        return {'available': True, 'models': [{'provider_id': 'local', 'model_id': 'jeeves'}],
            'readiness': {'code': 'ready'}}
    async def ping(*args):
        return {'ok': 1}
    monkeypatch.setattr(crawler_application, 'readiness', capture_readiness)
    monkeypatch.setattr(h.route, 'model_catalog', model_catalog)
    monkeypatch.setattr(h.route, 'chat_turn_authority', SimpleNamespace(database=SimpleNamespace(command=ping)))
    result = await h.route.chat_readiness(user=h.user)
    assert result['capabilities']['crawler_context'] is expected
    assert result['checks']['crawler']['available'] is capture_healthy
    assert 'dragon_context' not in result['capabilities']


@pytest.mark.asyncio
@pytest.mark.parametrize('missing_epoch', [False, True])
async def test_guarded_captured_request_denies_before_source_or_model_submission(chat_runtime, monkeypatch, missing_epoch):
    h = chat_runtime
    bound_sources(h, missing_epoch=missing_epoch)
    async def no_materialization(**kwargs):
        pytest.fail('unsupported captured source must not be loaded or admitted')
    monkeypatch.setattr(h.route, 'context_sources', no_materialization)
    with pytest.raises(HTTPException) as denied:
        await h.route.ai_chat(h.request(crawler_context={'query': 'authorized captured material'}), user=h.user)
    assert denied.value.status_code == 422
    assert denied.value.detail == {'code': 'chat_captured_context_unavailable',
        'message': 'Captured context is unavailable in this installation; attach an authorized excerpt.'}
    assert h.engine.commands == [] and h.transcript() == ()
