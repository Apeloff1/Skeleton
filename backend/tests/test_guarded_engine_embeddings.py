"""Embedding delegation uses the existing authenticated bounded engine client."""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from core.engine_client import EngineAuthorizationError, EngineClient, EngineClientConfig, EngineProtocolError
from skeleton.memory.local_embeddings import embedding_identity


def client(handler):
    return EngineClient(EngineClientConfig(base_url="http://engine.test", service_token="t" * 48,
                                          service_principal="backend-fixture"),
                        transport=httpx.MockTransport(handler))


def result():
    return {"schema": "skeleton.local-embeddings.v1", "identity": embedding_identity(),
            "embeddings": [[1.0] + [0.0] * 383]}


def health():
    return {"schema": "skeleton.local-embedding-health.v1", "identity": embedding_identity(),
            "loaded": True, "executed_texts": 3, "execution": "local-onnx-cpu",
            "semantic_quality_certified": False}


@pytest.mark.asyncio
async def test_embedding_request_binds_exact_identity_and_existing_service_authorization():
    seen = []

    def handler(request):
        assert request.url.path == "/api/v1/engine/memory/embeddings"
        assert request.headers["authorization"] == "Bearer " + "t" * 48
        assert request.headers["x-zaibatsu-attester"] == "backend-fixture"
        assert request.headers["accept-encoding"] == "identity"
        body = json.loads(request.content)
        assert body == {"schema": "skeleton.local-embedding-request.v1", "texts": ["doctor"],
                        "expected_identity": embedding_identity()}
        seen.append(request)
        return httpx.Response(200, json=result())

    vectors = await client(handler).local_embeddings(["doctor"])
    assert len(vectors) == 1 and len(vectors[0]) == 384
    assert len(seen) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", ["dimension-type", "wrong-model", "nonunit", "unknown", "nonfinite"])
async def test_engine_reply_cannot_substitute_model_shape_or_untrusted_evidence(mutation):
    response = result()
    if mutation == "dimension-type":
        response["identity"]["dimension"] = 384.0
    elif mutation == "wrong-model":
        response["identity"]["model_sha256"] = "0" * 64
    elif mutation == "nonunit":
        response["embeddings"][0] = [0.0] * 384
    elif mutation == "unknown":
        response["provider"] = "hosted"
    else:
        response["embeddings"][0][0] = float("nan")
    with pytest.raises(EngineProtocolError):
        await client(lambda request: httpx.Response(200, text=json.dumps(response))).local_embeddings(["doctor"])


@pytest.mark.asyncio
async def test_engine_authority_denial_and_compressed_or_oversized_response_never_fallback():
    for response in (httpx.Response(403, json={}),
                     httpx.Response(200, headers={"content-encoding": "gzip"}, stream=httpx.ByteStream(b"not-gzip")),
                     httpx.Response(200, headers={"content-length": "262145"}, content=b"{}")):
        with pytest.raises((EngineProtocolError, EngineAuthorizationError)):
            await client(lambda request: response).local_embeddings(["doctor"])


@pytest.mark.asyncio
async def test_health_is_closed_and_the_sync_wrapper_requires_a_worker():
    boundary = client(lambda request: httpx.Response(200, json=health()))
    assert (await boundary.local_embedding_health())["loaded"] is True
    with pytest.raises(EngineProtocolError):
        boundary.local_embedding_health_sync()
    observed = await asyncio.to_thread(boundary.local_embedding_health_sync)
    assert observed == health()


def test_sync_embedding_wrapper_uses_the_same_validated_transport():
    vectors = client(lambda request: httpx.Response(200, json=result())).local_embeddings_sync(["doctor"])
    assert vectors == [[1.0] + [0.0] * 383]
