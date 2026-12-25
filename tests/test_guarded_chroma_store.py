"""Explicit unit fixtures test custody; they do not qualify live Chroma/model use."""
from __future__ import annotations

from dataclasses import replace
from unittest.mock import Mock

import pytest

from skeleton.kernel.errors import RagUnavailableError
from skeleton.memory.local_embeddings import embedding_identity
from skeleton.memory.rag import ChromaDBStore, create_chroma_http_client
from skeleton.memory.types import MemoryChunk


class FixtureEmbedding:
    def __init__(self):
        self.calls = []

    def identity(self):
        return embedding_identity()

    def health(self):
        return {"loaded": True, "identity": self.identity()}

    def embed(self, texts):
        self.calls.append(list(texts))
        return [[1.0] + [0.0] * 383 for _ in texts]


class FixtureCollection:
    def __init__(self, metadata):
        self.metadata = metadata
        self.rows = {}
        self.queries = []
        self.deleted = []

    def upsert(self, **kwargs):
        for key, document, meta in zip(kwargs["ids"], kwargs["documents"], kwargs["metadatas"]):
            self.rows[key] = (document, dict(meta))

    def query(self, **kwargs):
        assert "query_texts" not in kwargs
        assert len(kwargs["query_embeddings"][0]) == 384
        self.queries.append(kwargs)
        rows = list(self.rows.items())[:kwargs["n_results"]]
        return {"ids": [[key for key, _ in rows]], "distances": [[0.1] * len(rows)],
                "metadatas": [[value[1] for _, value in rows]],
                "documents": [["FORGED VECTOR CONTENT"] * len(rows)]}

    def delete(self, **kwargs):
        self.deleted.append(kwargs)


class FixtureClient:
    def __init__(self):
        self.collections = {}
        self.available = True

    def get_or_create_collection(self, *, name, metadata, embedding_function):
        assert embedding_function is None, "No implicit embedding download may be configured"
        if name not in self.collections:
            self.collections[name] = FixtureCollection(metadata)
        return self.collections[name]

    def heartbeat(self):
        if not self.available:
            raise RuntimeError("fixture offline")
        return 1

    def get_version(self):
        return "1.0.0"


def fixture_store():
    client, provider = FixtureClient(), FixtureEmbedding()
    rows = {"one": MemoryChunk("one", "Canonical current content", {
        "tenant_id": "alice", "namespace": "notes", "state": "active"})}
    resolver = Mock(side_effect=lambda key, scope: rows.get(key))
    store = ChromaDBStore("unit_source", full_guarded=True, chroma_client=client,
                          embedding_provider=provider, source_resolver=resolver)
    return store, client, provider, rows, resolver


def test_full_mode_requires_both_pinned_embedding_and_current_source_resolution():
    with pytest.raises(RagUnavailableError):
        ChromaDBStore(full_guarded=True)
    with pytest.raises(RagUnavailableError):
        ChromaDBStore(full_guarded=True, embedding_provider=FixtureEmbedding())


@pytest.mark.parametrize("endpoint", [
    {"host": "https://evil", "port": 8000}, {"host": "a@b", "port": 8000},
    {"host": "localhost", "port": True}, {"host": "localhost", "port": 65536},
])
def test_http_endpoint_is_strict_before_any_network(endpoint):
    with pytest.raises(RagUnavailableError):
        create_chroma_http_client(**endpoint)


def test_full_mode_uses_explicit_vectors_and_returns_only_current_canonical_content():
    store, client, provider, rows, resolver = fixture_store()
    store.add(rows["one"])
    resolver.reset_mock()
    hits = store.query_scoped("meaning", scope={"tenant_id": "alice", "namespace": "notes"})
    assert [hit.chunk.text for hit in hits] == ["Canonical current content"]
    resolver.assert_called_once_with("one", {"tenant_id": "alice", "namespace": "notes"})
    assert provider.calls == [["Canonical current content"], ["meaning"]]
    assert "FORGED" not in hits[0].chunk.text
    assert store._fallback is None


@pytest.mark.parametrize("mutation", ["deleted", "tombstoned", "tenant", "namespace", "changed_content"])
def test_stale_vector_hit_cannot_revive_deleted_foreign_or_changed_source(mutation):
    store, _, _, rows, _ = fixture_store()
    store.add(rows["one"])
    original = rows["one"]
    if mutation == "deleted":
        del rows["one"]
    elif mutation == "tombstoned":
        rows["one"] = replace(original, metadata={**original.metadata, "state": "tombstoned"})
    elif mutation in {"tenant", "namespace"}:
        field = "tenant_id" if mutation == "tenant" else "namespace"
        rows["one"] = replace(original, metadata={**original.metadata, field: "other"})
    else:
        rows["one"] = replace(original, text="Changed authoritative content")
    assert store.query_scoped("meaning", scope={"tenant_id": "alice", "namespace": "notes"}) == []


def test_foreign_scope_and_unscoped_queries_are_denied_without_fallback():
    store, _, _, rows, resolver = fixture_store()
    store.add(rows["one"])
    with pytest.raises(ValueError):
        store.query("meaning")
    with pytest.raises(ValueError):
        store.query("meaning", metadata_filter={"tenant_id": "alice", "namespace": "notes", "$or": []})
    assert store.query_scoped("meaning", scope={"tenant_id": "bob", "namespace": "notes"}) == []
    resolver.side_effect = RuntimeError("source owner unavailable")
    with pytest.raises(Exception):
        store.query_scoped("meaning", scope={"tenant_id": "alice", "namespace": "notes"})
    assert store._fallback is None


def test_full_health_observes_remote_failure_and_never_promotes_fallback():
    store, client, _, _, _ = fixture_store()
    assert store.health()["backend"] == "chroma_http"
    assert store.health()["available"] is True
    assert store.health()["deployment_qualified"] is False
    client.available = False
    assert store.health()["available"] is False
    assert store.health()["status"] == "unavailable"
    assert store.health()["fallback"] is False


def test_model_identity_bound_index_cannot_be_reused_with_untrusted_metadata():
    client = FixtureClient()
    client.get_or_create_collection = lambda **kwargs: FixtureCollection({"embedding_identity": "unknown"})
    with pytest.raises(RagUnavailableError):
        ChromaDBStore(full_guarded=True, chroma_client=client, embedding_provider=FixtureEmbedding(),
                      source_resolver=lambda *args: None)


def test_derived_index_delete_also_requires_explicit_tenant_namespace():
    store, _, _, _, _ = fixture_store()
    with pytest.raises(ValueError):
        store.delete("one")
    assert store.delete("one", scope={"tenant_id": "alice", "namespace": "notes"}) is True
    assert store._collection.deleted == [{"ids": ["one"], "where": {"$and": [
        {"tenant_id": "alice"}, {"namespace": "notes"}]}}]


@pytest.fixture
def wire_service():
    """A protocol fixture; real Chroma/model acceptance has a separate test."""
    import json
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.server.observed.append((self.path, self.headers.get("Authorization")))
            routes = {
                "/api/v2/auth/identity": {"user_id": "fixture-only", "tenant": "default_tenant", "databases": ["default_database"]},
                "/api/v2/tenants/default_tenant": {"name": "default_tenant"},
                "/api/v2/tenants/default_tenant/databases/default_database": {
                    "id": "00000000-0000-4000-8000-000000000001", "name": "default_database", "tenant": "default_tenant"},
                "/api/v2/heartbeat": {"nanosecond heartbeat": 1},
                "/api/v2/version": "1.0.0",
            }
            payload = json.dumps(routes[self.path]).encode()
            status, payload = self.server.overrides.get(self.path, (200, payload))
            self.send_response(status)
            if status == 307:
                self.send_header("Location", "/api/v2/version")
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.observed = []
    server.overrides = {}
    worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    worker.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        worker.join(3)


def test_constructor_auth_and_admin_first_wire_requests_are_bounded_and_ignore_proxy_environment(wire_service, monkeypatch):
    import httpx

    observed = []
    original = httpx.Client.send

    def record_actual_send(client, request, *args, **kwargs):
        observed.append((request.url.path, client.trust_env, dict(request.extensions["timeout"])))
        return original(client, request, *args, **kwargs)

    monkeypatch.setattr(httpx.Client, "send", record_actual_send)
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("NO_PROXY", "")
    client = create_chroma_http_client(host="127.0.0.1", port=wire_service.server_port,
                                       headers={"Authorization": "Bearer fixture-only"})
    try:
        assert [row[0] for row in observed] == [
            "/api/v2/auth/identity", "/api/v2/tenants/default_tenant",
            "/api/v2/tenants/default_tenant/databases/default_database",
            "/api/v2/heartbeat", "/api/v2/version",
        ]
        assert all(row[1] is False for row in observed)
        assert all(row[2] == {"connect": 3.0, "read": 10.0, "write": 10.0, "pool": 3.0} for row in observed)
        assert client._session.follow_redirects is False
        assert wire_service.observed == [(row[0], "Bearer fixture-only") for row in observed]
    finally:
        client.close()


@pytest.mark.parametrize("headers", [{"Authorization": "x\r\ny"}, {"bad\nheader": "x"},
                                     {"Token": 1}, {"Token": "x" * 2049}, ["not-a-mapping"],
                                     {"Host": "other"}, {"content-Length": "0"},
                                     {"Token": "a", "token": "b"}, {"Accept-Encoding": "gzip"}])
def test_invalid_headers_are_rejected_before_transport(headers):
    with pytest.raises(RagUnavailableError, match="headers"):
        create_chroma_http_client(host="localhost", port=8028, headers=headers)


@pytest.mark.parametrize("path,status,body", [
    ("auth/identity", 403, b'{"detail":"private"}'),
    ("auth/identity", 307, b'{}'),
    ("auth/identity", 200, b'{"user_id":"fixture","tenant":"other","databases":["default_database"]}'),
    ("auth/identity", 200, b'{"user_id":"fixture","tenant":"default_tenant","databases":["other"]}'),
    ("tenants/default_tenant", 200, b'{"name":"other"}'),
    ("tenants/default_tenant/databases/default_database", 200, b'{"name":"other"}'),
    ("heartbeat", 200, b'{"nanosecond heartbeat":true}'),
    ("heartbeat", 200, b'{"nanosecond heartbeat":0,"nanosecond heartbeat":1}'),
    ("version", 200, b'"2.0.0"'),
    ("version", 200, b'invalid'),
])
def test_untrusted_startup_stops_at_failed_request_and_closes_pool(wire_service, monkeypatch, path, status, body):
    import httpx

    closed = []
    original = httpx.Client.close

    def record_close(client):
        original(client)
        closed.append(client.is_closed)

    monkeypatch.setattr(httpx.Client, "close", record_close)
    wire_service.overrides["/api/v2/" + path] = (status, body)
    with pytest.raises(RagUnavailableError, match="Pinned Chroma HTTP service unavailable") as failure:
        create_chroma_http_client(host="127.0.0.1", port=wire_service.server_port)
    assert "private" not in str(failure.value)
    assert wire_service.observed[-1][0] == "/api/v2/" + path
    assert closed == [True]


def test_httpx_pin_is_checked_before_transport(wire_service, monkeypatch):
    monkeypatch.setattr("skeleton.memory.chroma_http.version", lambda _name: "0.0.0")
    with pytest.raises(RagUnavailableError):
        create_chroma_http_client(host="127.0.0.1", port=wire_service.server_port)
    assert not wire_service.observed


def test_response_size_and_collection_path_are_bounded(wire_service, monkeypatch):
    client = create_chroma_http_client(host="127.0.0.1", port=wire_service.server_port)
    try:
        monkeypatch.setattr("skeleton.memory.chroma_http._MAX_RESPONSE_BYTES", 5)
        with pytest.raises(RagUnavailableError):
            client.get_version()
        with pytest.raises(ValueError):
            client.delete_collection("../other")
        assert wire_service.observed[-1][0] == "/api/v2/version"
    finally:
        client.close()
