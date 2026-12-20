"""Full-profile adapter fixtures never substitute for live qualification."""
from __future__ import annotations

import hashlib
from unittest.mock import MagicMock, Mock

import pytest

from services import rag_service as module
from skeleton.memory.local_embeddings import embedding_identity


@pytest.fixture(autouse=True)
def isolate_fixture_only_full_mode_selection(monkeypatch):
    monkeypatch.setattr(module, "_full_guarded_required", False)


def prepared_service(*, resolver=None):
    identity = embedding_identity()
    provider = Mock()
    provider.identity.side_effect = lambda: embedding_identity()
    provider.embed.side_effect = lambda texts: [[1.0] + [0.0] * 383 for _ in texts]
    provider.health.return_value = {"loaded": True, "identity": identity}
    client, state = MagicMock(), MagicMock()
    client.heartbeat.return_value = 1
    client.get_version.return_value = "1.0.0"
    state.stats.return_value = {"rag_cocoding_context": 1}
    collections = {}

    def collection(*, name, metadata, embedding_function):
        assert embedding_function is None
        if name not in collections:
            value = MagicMock()
            value.metadata = dict(metadata)
            value.count.return_value = 0
            value.query.return_value = {"ids": [[]], "metadatas": [[]], "distances": [[]]}
            collections[name] = value
        return collections[name]

    client.get_or_create_collection.side_effect = collection
    service = module.RAGService(state, full_guarded=True, chroma_client=client,
                                embedding_provider=provider, source_resolver=resolver)
    return service, state, client, provider


def source_row():
    return {"session_id": "owned-session", "user_id": "alice", "tenant_id": "tenant-a",
            "pipeline": "python", "context": "Canonical physician explanation",
            "code_snippets": [], "decisions": [], "timestamp": "2026-11-27T00:00:00Z"}


def index_result(service, row):
    content = service._canonical_cocoding_content(row)
    return {"ids": [[row["session_id"]]], "distances": [[0.1]], "metadatas": [[{
        "embedding_identity": embedding_identity()["digest"], "namespace": "cocoding_context",
        "source_sha256": hashlib.sha256(content.encode()).hexdigest(),
        "tenant_id": row["tenant_id"], "user_id": row["user_id"],
    }]], "documents": [["FORGED INDEX DOCUMENT"]]}


def test_full_projection_sends_explicit_engine_vectors_without_chroma_embedding_function():
    service, _, _, provider = prepared_service()
    assert service._project_add("cocoding_context", document="Canonical source", metadata={
        "tenant_id": "tenant-a", "user_id": "alice"}, record_id="owned-session")
    collection = service._get_collection("cocoding_context")
    args = collection.upsert.call_args.kwargs
    assert len(args["embeddings"][0]) == 384
    assert args["metadatas"][0]["embedding_identity"] == embedding_identity()["digest"]
    assert args["metadatas"][0]["namespace"] == "cocoding_context"
    collection.delete.assert_not_called()
    provider.embed.assert_called_once_with(["Canonical source"])


def test_full_context_rechecks_canonical_scope_and_returns_source_not_index_document():
    service, state, _, _ = prepared_service()
    row = source_row()
    state.get_cocoding_context.return_value = row
    collection = service._get_collection("cocoding_context")
    collection.query.return_value = index_result(service, row)
    hits = service.get_relevant_context("alice", "doctor", pipeline="python", tenant_id="tenant-a")
    assert len(hits) == 1
    assert "Canonical physician" in hits[0]["content"]
    assert "FORGED" not in hits[0]["content"]
    state.get_cocoding_context.assert_called_once_with("owned-session", user_id="alice", tenant_id="tenant-a")
    assert "query_texts" not in collection.query.call_args.kwargs
    assert len(collection.query.call_args.kwargs["query_embeddings"][0]) == 384


@pytest.mark.parametrize("mutation", ["removed", "retained-tombstone", "tenant", "owner", "namespace", "identity", "content"])
def test_stale_projection_never_revives_foreign_retired_or_changed_canonical_context(mutation):
    service, state, _, _ = prepared_service()
    original = source_row()
    service._get_collection("cocoding_context").query.return_value = index_result(service, original)
    current = dict(original)
    if mutation == "removed":
        current = None
    elif mutation == "retained-tombstone":
        current["state"] = "tombstoned"
    else:
        key = {"tenant": "tenant_id", "owner": "user_id", "namespace": "namespace",
               "identity": "session_id", "content": "context"}[mutation]
        current[key] = "other"
    state.get_cocoding_context.return_value = current
    assert service.get_relevant_context("alice", "doctor", tenant_id="tenant-a") == []
    state.list_cocoding_context.assert_not_called()


def test_full_context_does_not_fall_back_to_recent_mongo_rows_after_empty_vector_search():
    service, state, _, _ = prepared_service()
    assert service.get_relevant_context("alice", "doctor", tenant_id="tenant-a") == []
    state.list_cocoding_context.assert_not_called()
    with pytest.raises(ValueError):
        service.get_user_sessions("*")
    with pytest.raises(ValueError):
        service.search_concepts("doctor")
    with pytest.raises(ValueError):
        service.migrate_legacy_chroma_state()


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), True, -1, 3])
def test_full_query_refuses_invalid_distance_evidence(bad):
    service, _, _, _ = prepared_service()
    result = index_result(service, source_row())
    result["distances"] = [[bad]]
    service._get_collection("cocoding_context").query.return_value = result
    with pytest.raises(ValueError):
        service.get_relevant_context("alice", "doctor", tenant_id="tenant-a")


def test_full_stats_observe_real_dependency_failure_without_a_healthy_mock_fallback():
    service, _, client, _ = prepared_service()
    assert service.get_stats()["status"] == "healthy"
    client.heartbeat.side_effect = RuntimeError("fixture offline")
    result = service.get_stats()
    assert result["status"] == "unavailable"
    assert result["projection"]["fallback"] is False
    assert result["projection"]["deployment_qualified"] is False


def test_trusted_installation_latches_later_constructors_and_denies_downgrade(monkeypatch):
    monkeypatch.setattr(module, "_trusted_full_configuration", None)
    monkeypatch.setattr(module, "rag_service", module.rag_service)
    service, state, client, provider = prepared_service()
    installed = module.install_full_guarded_rag(embedding_provider=provider, state_repository=state,
                                               chroma_client=client)
    assert module.get_rag_service() is installed
    inherited = module.RAGService()
    assert inherited._full_guarded is True
    assert inherited.client is client
    assert inherited.state is state
    assert module.get_chroma_client() is client
    with pytest.raises(ValueError):
        module.RAGService(full_guarded=False)
    with pytest.raises(ValueError):
        module.RAGService(embedding_provider=Mock())
    with pytest.raises(ValueError):
        module.install_full_guarded_rag(embedding_provider=provider, chroma_client=client)


def test_pending_full_mode_retires_legacy_aliases_and_default_constructors_before_any_mongo_write(monkeypatch):
    from skeleton.memory.local_embeddings import LocalEmbeddingUnavailable
    state = MagicMock()
    monkeypatch.setattr(module, '_trusted_full_configuration', None)
    monkeypatch.setattr(module, '_full_guarded_required', False)
    old = module.RAGService(state, chroma_client=module.MockChromaClient())
    module.require_full_guarded_rag()
    for operation in (
        lambda: module.RAGService(),
        module.get_chroma_client,
        module.get_rag_service,
        old.get_stats,
        lambda: old.store_learning_session('alice', 'topic', 'text'),
        lambda: old.update_user_progress('alice', 'python', 0.1),
    ):
        with pytest.raises(LocalEmbeddingUnavailable):
            operation()
    state.put_learning_session.assert_not_called()
    state.update_user_progress.assert_not_called()
    # A prepared real full owner can still be constructed by trusted assembly;
    # the legacy alias never becomes that owner by changing a request field.
    prepared, _, _, _ = prepared_service()
    assert prepared._full_guarded is True and old._full_guarded is False


@pytest.mark.parametrize("owned", [True, False])
def test_retrieval_shutdown_retires_aliases_and_closes_only_owned_client(monkeypatch, owned):
    from skeleton.memory import rag
    from skeleton.memory.local_embeddings import LocalEmbeddingUnavailable
    monkeypatch.setattr(module, "_trusted_full_configuration", None)
    monkeypatch.setattr(module, "rag_service", None)
    _, state, client, provider = prepared_service()
    factory = Mock(return_value=client)
    monkeypatch.setattr(rag, "create_chroma_http_client", factory)
    owner = module.install_full_guarded_rag(
        state_repository=state, embedding_provider=provider, chroma_client=None if owned else client,
    )
    alias = module.RAGService()
    module.retire_full_guarded_rag(alias)
    assert owner.get_stats()["status"] == "healthy"
    client.close.assert_not_called()
    module.retire_full_guarded_rag(owner)
    module.retire_full_guarded_rag(owner)
    assert client.close.call_count == factory.call_count == int(owned)
    for operation in (
        module.RAGService, module.get_chroma_client, module.get_rag_service, owner.get_stats,
        lambda: alias.store_learning_session("alice", "topic", "text"),
    ):
        with pytest.raises(LocalEmbeddingUnavailable, match="stopped"):
            operation()
    state.put_learning_session.assert_not_called()
    with pytest.raises(ValueError, match="restart"):
        module.install_full_guarded_rag(embedding_provider=provider)


@pytest.mark.parametrize("failure", ["collection", "heartbeat"])
def test_retrieval_preparation_failure_releases_owned_pool_and_permits_clean_retry(monkeypatch, failure):
    from skeleton.memory import rag
    monkeypatch.setattr(module, "_trusted_full_configuration", None)
    monkeypatch.setattr(module, "rag_service", None)
    _, state, client, provider = prepared_service()
    _, _, next_client, _ = prepared_service()
    if failure == "collection":
        client.get_or_create_collection.side_effect = ValueError("fixture")
    else:
        client.heartbeat.return_value = 0
    monkeypatch.setattr(rag, "create_chroma_http_client", Mock(side_effect=[client, next_client]))
    with pytest.raises(ValueError):
        module.install_full_guarded_rag(state_repository=state, embedding_provider=provider)
    client.close.assert_called_once_with()
    assert module.rag_service is None and module._trusted_full_configuration is None
    assert module._full_guarded_required is True
    next_owner = module.install_full_guarded_rag(state_repository=state, embedding_provider=provider)
    assert next_owner.client is next_client
    module.retire_full_guarded_rag(next_owner)
    next_client.close.assert_called_once_with()
