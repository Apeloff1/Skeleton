"""Real ONNX route regressions with a fixture service grant, not full activation."""
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from skeleton.api import server
from skeleton.api.engine_authority import EngineAuthorityRegistry, EngineServiceGrant
from skeleton.memory.local_embeddings import PinnedLocalEmbeddings


@pytest.fixture
def embedding_api(monkeypatch):
    manifest = Path('/workspace/jeeves-local-embeddings/embedding.json')
    if not manifest.is_file():
        pytest.skip('explicit pinned local embedding artifact is absent')
    model = PinnedLocalEmbeddings.from_manifest(str(manifest))
    authority = EngineAuthorityRegistry([EngineServiceGrant('embedding-fixture-service',
        frozenset({'engine:memory'}), frozenset({'tenant-fixture'}), frozenset({'assistant.chat'}))])
    state = SimpleNamespace(engine_execution_service=SimpleNamespace(authorities=authority),
        _trusted_guarded_stack=SimpleNamespace(embedding_provider=model))
    monkeypatch.setattr(server, 'get_state', lambda: state)
    from skeleton.api import engine_routes
    monkeypatch.setattr(engine_routes, '_engine_service_token', lambda: 'explicit-route-fixture-token')
    app = FastAPI()
    server._install_guarded_embedding_routes(app)
    try:
        with TestClient(app) as client:
            yield client, model
    finally:
        model.close()


HEADERS = {'authorization':'Bearer explicit-route-fixture-token',
           'x-zaibatsu-attester':'embedding-fixture-service'}
PATH = '/api/v1/engine/memory/embeddings'


def test_actual_pinned_local_semantic_route_requires_auth_and_executes_model(embedding_api):
    client, model = embedding_api
    assert client.get(PATH).status_code == 401
    assert client.get(PATH, headers={**HEADERS, 'x-zaibatsu-attester':'foreign-service'}).status_code == 403
    before = client.get(PATH, headers=HEADERS).json()
    assert before['loaded'] is True and before['executed_texts'] == 0
    texts = ['A doctor treats a patient.', 'A physician provides medical care.', 'The mechanic repairs a car.']
    result = client.post(PATH, headers=HEADERS, json={'schema':'skeleton.local-embedding-request.v1',
        'expected_identity':model.identity(), 'texts':texts})
    assert result.status_code == 200
    body = result.json()
    assert set(body) == {'schema','identity','embeddings'} and body['identity'] == model.identity()
    vectors = body['embeddings']
    assert len(vectors) == 3 and all(len(vector) == 384 for vector in vectors)
    cosine = lambda a,b: sum(left*right for left,right in zip(a,b))
    assert cosine(vectors[0], vectors[1]) > cosine(vectors[0], vectors[2]) + 0.2
    assert client.get(PATH, headers=HEADERS).json()['executed_texts'] == 3


def test_route_rejects_identity_override_duplicates_and_unbounded_model_input(embedding_api):
    client, model = embedding_api
    payload = {'schema':'skeleton.local-embedding-request.v1', 'expected_identity':model.identity(), 'texts':['hello']}
    assert client.post(PATH, headers=HEADERS, json={**payload, 'expected_identity':{}}).status_code == 400
    assert client.post(PATH, headers=HEADERS, json={**payload, 'override':'remote-model'}).status_code == 400
    assert client.post(PATH, headers=HEADERS, content=b'{"schema":"first","schema":"second"}').status_code == 400
    assert client.post(PATH, headers=HEADERS, json={**payload, 'texts':['overlong ' * 300]}).status_code == 400
    assert model.health()['executed_texts'] == 0
