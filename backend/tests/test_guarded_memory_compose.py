"""Route admission over the real RAG owner; transport fixtures are not qualification."""
from __future__ import annotations

import pytest
from fastapi import HTTPException

from backend.tests.test_guarded_rag_service import prepared_service, source_row, index_result
from routes import memory_engine as route
from services import rag_service as module
from skeleton.memory.local_embeddings import LocalEmbeddingUnavailable


@pytest.fixture(autouse=True)
def isolated_owner(monkeypatch):
    monkeypatch.setattr(module, '_full_guarded_required', False)
    monkeypatch.setattr(module, '_trusted_full_configuration', None)


@pytest.mark.asyncio
async def test_full_compose_uses_installed_owner_and_rechecks_actual_canonical_scope(monkeypatch):
    service, state, _, provider = prepared_service()
    row = source_row()
    state.get_cocoding_context.return_value = row
    collection = service._get_collection('cocoding_context')
    collection.query.return_value = index_result(service, row)
    monkeypatch.setattr(module, '_full_guarded_required', True)
    monkeypatch.setattr(module, 'get_rag_service', lambda: service)
    def no_constructor(*args, **kwargs):
        pytest.fail('compose must resolve the installed canonical owner')
    monkeypatch.setattr(module, 'RAGService', no_constructor)
    result = await route.compose(route.ComposeRequest(query='doctor', pipeline='python', rag_limit=2),
                                 scope={'owner_id': 'alice', 'tenant_id': 'tenant-a'})
    assert result['retrieved_count'] == 1 and 'Canonical physician explanation' in result['prompt']
    assert 'FORGED INDEX DOCUMENT' not in result['prompt']
    state.get_cocoding_context.assert_called_once_with('owned-session', user_id='alice', tenant_id='tenant-a')
    assert collection.query.call_args.kwargs['where'] == {'$and': [
        {'user_id': 'alice'}, {'tenant_id': 'tenant-a'}, {'pipeline': 'python'}]}
    provider.embed.assert_called_once_with(['doctor'])


@pytest.mark.asyncio
async def test_full_retrieval_failure_never_becomes_successful_empty_context(monkeypatch):
    service, _, _, _ = prepared_service()
    service._get_collection('cocoding_context').query.side_effect = ConnectionError('private transport location')
    monkeypatch.setattr(module, '_full_guarded_required', True)
    monkeypatch.setattr(module, 'get_rag_service', lambda: service)
    with pytest.raises(HTTPException) as denied:
        await route.compose(route.ComposeRequest(query='doctor'), scope={'owner_id': 'alice', 'tenant_id': 'tenant-a'})
    assert denied.value.status_code == 503 and denied.value.detail == 'Semantic retrieval is unavailable'


@pytest.mark.asyncio
async def test_pending_required_owner_denies_without_constructing_legacy_service(monkeypatch):
    module.require_full_guarded_rag()
    with pytest.raises(LocalEmbeddingUnavailable):
        module.get_rag_service()
    with pytest.raises(HTTPException) as denied:
        await route.compose(route.ComposeRequest(query='doctor'), scope={'owner_id': 'alice', 'tenant_id': 'tenant-a'})
    assert denied.value.status_code == 503


@pytest.mark.asyncio
async def test_ordinary_optional_profile_keeps_explicit_legacy_degradation(monkeypatch):
    def unavailable():
        raise ConnectionError('fixture only')
    monkeypatch.setattr(module, 'get_rag_service', unavailable)
    result = await route.compose(route.ComposeRequest(query='doctor'), scope={'owner_id': 'alice', 'tenant_id': 'tenant-a'})
    assert result['retrieved_count'] == 0


@pytest.mark.asyncio
async def test_explicit_rag_disable_and_foreign_owner_do_not_read_retrieval(monkeypatch):
    module.require_full_guarded_rag()
    def no_read():
        pytest.fail('no retrieval read authorized by this request')
    monkeypatch.setattr(module, 'get_rag_service', no_read)
    result = await route.compose(route.ComposeRequest(query='doctor', use_rag=False),
        scope={'owner_id': 'alice', 'tenant_id': 'tenant-a'})
    assert result['retrieved_count'] == 0
    with pytest.raises(HTTPException) as denied:
        await route.compose(route.ComposeRequest(query='doctor', user_id='foreign'),
            scope={'owner_id': 'alice', 'tenant_id': 'tenant-a'})
    assert denied.value.status_code == 403
