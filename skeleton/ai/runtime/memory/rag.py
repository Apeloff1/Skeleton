"""RAG stores — TF-IDF + ChromaDB — split from the memory monolith (v16.2)."""

from __future__ import annotations

import copy
import hashlib
import math
import re
from collections import defaultdict
from typing import Any, Dict, List, Optional, Tuple

from skeleton.kernel.errors import RagUnavailableError, RagQueryError

from .types import MemoryChunk, MemoryQueryResult
from .store import MemoryStore

CHROMA_CLIENT_VERSION = "1.5.9"
# Observed binary version in the existing immutable Compose image 1e0b73a1…;
# the independent thin-client pin is deliberately not a server version claim.
CHROMA_SERVER_BINARY_VERSION = "1.4.4"
# This pinned Rust release's /api/v2/version reports this distinct API value.
# It is not evidence of the binary SHA; operator custody supplies that proof.
CHROMA_SERVER_VERSION = "1.0.0"


def create_chroma_http_client(*, host: str, port: int, ssl: bool = False, headers=None):
    """Construct the pinned remote client; no in-process store or fallback."""
    if (type(host) is not str or not host or len(host) > 253
            or any(char.isspace() or char in "/\\@?#" for char in host)
            or type(port) is not int or not 1 <= port <= 65535 or type(ssl) is not bool):
        raise RagUnavailableError("Explicit Chroma HTTP endpoint required")
    if headers is not None and (type(headers) is not dict or len(headers) > 32
            or any(type(key) is not str or re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]{1,128}", key) is None
                   or type(value) is not str or len(value) > 2048
                   or any(ord(char) < 32 or ord(char) > 126 for char in value)
                   for key, value in headers.items())):
        raise RagUnavailableError("Explicit bounded Chroma HTTP headers required")
    try:
        from importlib.metadata import version
        from chromadb.api.client import Client
        from chromadb.api.fastapi import FastAPI as ChromaHTTPAPI
        from chromadb.config import Settings
        if version("chromadb-client") != CHROMA_CLIENT_VERSION:
            raise ValueError("client pin")
        import httpx

        def bound_transport(api):
            # The pinned SDK creates its own HTTP session without timeouts.
            # Client.__init__ calls these two virtual methods immediately
            # before its first auth/tenant requests, so replace each exact
            # session before any I/O. No global SDK or httpx monkeypatch.
            if type(api) is not ChromaHTTPAPI or type(api._session) is not httpx.Client:
                raise ValueError("HTTP transport identity")
            if getattr(api, "_skeleton_bounded_session", None) is api._session:
                return
            previous = api._session
            api._session = httpx.Client(
                timeout=httpx.Timeout(10.0, connect=3.0, pool=3.0),
                limits=api.http_limits,
                verify=True if api._settings.chroma_server_ssl_verify is None else api._settings.chroma_server_ssl_verify,
                headers=dict(previous.headers), trust_env=False, follow_redirects=False,
            )
            api._skeleton_bounded_session = api._session
            previous.close()

        class BoundedHTTPClient(Client):
            def get_user_identity(self):
                bound_transport(self._server)
                return super().get_user_identity()

            def _validate_tenant_database(self, tenant, database):
                # The SDK constructs a distinct admin client during startup;
                # it must be bounded too, before its first tenant lookup.
                bound_transport(self._admin_client._server)
                return super()._validate_tenant_database(tenant, database)

        settings = Settings(anonymized_telemetry=False,
            chroma_api_impl="chromadb.api.fastapi.FastAPI",
            chroma_server_host=host, chroma_server_http_port=port,
            chroma_server_ssl_enabled=ssl, chroma_server_headers=headers)
        client = BoundedHTTPClient(settings=settings)
        heartbeat = client.heartbeat()
        if type(heartbeat) is not int or heartbeat <= 0 or client.get_version() != CHROMA_SERVER_VERSION:
            raise ValueError("service identity")
        return client
    except Exception:
        # Successful constructor followed by failed heartbeat/version must
        # release its connection pools rather than leak an unreachable owner.
        if "client" in locals():
            try:
                client.close()
            except Exception:
                pass
        raise RagUnavailableError("Pinned Chroma HTTP service unavailable") from None

# =============================================================================
# RAG — RETRIEVAL-AUGMENTED GENERATION
# =============================================================================

def _clone_chunk(chunk: MemoryChunk) -> MemoryChunk:
    """Validate and detach admitted/query-visible memory data from callers."""
    if not isinstance(chunk.id, str) or not chunk.id:
        raise ValueError("chunk id must be a non-empty string")
    if not isinstance(chunk.text, str):
        raise TypeError("chunk text must be a string")
    if not isinstance(chunk.metadata, dict):
        raise TypeError("chunk metadata must be a dict")

    embedding = None
    if chunk.embedding is not None:
        if not isinstance(chunk.embedding, list):
            raise TypeError("chunk embedding must be a list when provided")
        checked_embedding: list[float] = []
        for value in chunk.embedding:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise TypeError("chunk embedding values must be numeric")
            numeric = float(value)
            if not math.isfinite(numeric):
                raise ValueError("chunk embedding values must be finite")
            checked_embedding.append(numeric)
        embedding = checked_embedding

    timestamp = chunk.timestamp
    if (
        isinstance(timestamp, bool)
        or not isinstance(timestamp, (int, float))
        or not math.isfinite(float(timestamp))
    ):
        raise ValueError("chunk timestamp must be finite numeric data")
    if not isinstance(chunk.source_tier, str) or not chunk.source_tier:
        raise ValueError("chunk source_tier must be a non-empty string")
    confidence = chunk.confidence
    if (
        isinstance(confidence, bool)
        or not isinstance(confidence, (int, float))
        or not math.isfinite(float(confidence))
    ):
        raise ValueError("chunk confidence must be finite numeric data")

    return MemoryChunk(
        id=chunk.id,
        text=chunk.text,
        metadata=copy.deepcopy(chunk.metadata),
        embedding=embedding,
        timestamp=float(timestamp),
        source_tier=chunk.source_tier,
        confidence=float(confidence),
    )


class InMemoryTFIDFStore(MemoryStore):
    """
    Fully implemented in-memory TF-IDF vector store.
    No external dependencies. Deterministic. Testable.
    """

    def __init__(self) -> None:
        self._chunks: Dict[str, MemoryChunk] = {}
        self._doc_freq: Dict[str, int] = defaultdict(int)
        self._total_docs: int = 0

    def _tokenize(self, text: str) -> List[str]:
        """Simple but effective tokenisation."""
        return re.findall(r"\b[a-zA-Z]{2,}\b", text.lower())

    def _compute_tf(self, tokens: List[str]) -> Dict[str, float]:
        """Term frequency with log normalisation."""
        freq: Dict[str, int] = defaultdict(int)
        for t in tokens:
            freq[t] += 1
        max_freq = max(freq.values()) if freq else 1
        return {t: 0.5 + 0.5 * (f / max_freq) for t, f in freq.items()}

    def _compute_idf(self) -> Dict[str, float]:
        """Inverse document frequency."""
        return {
            t: math.log((self._total_docs + 1) / (df + 1)) + 1
            for t, df in self._doc_freq.items()
        }

    def _vectorise(self, text: str, idf: Dict[str, float]) -> Dict[str, float]:
        """TF-IDF vector as sparse dict."""
        tokens = self._tokenize(text)
        tf = self._compute_tf(tokens)
        return {t: tf.get(t, 0) * idf.get(t, 0) for t in set(tokens)}

    def _cosine_similarity(
        self, v1: Dict[str, float], v2: Dict[str, float]
    ) -> float:
        """Cosine similarity between two sparse vectors."""
        dot = sum(v1.get(k, 0) * v2.get(k, 0) for k in set(v1) & set(v2))
        norm1 = math.sqrt(sum(v * v for v in v1.values()))
        norm2 = math.sqrt(sum(v * v for v in v2.values()))
        if norm1 == 0 or norm2 == 0:
            return 0.0
        return dot / (norm1 * norm2)

    def add(self, chunk: MemoryChunk) -> None:
        if not isinstance(chunk, MemoryChunk):
            raise TypeError("chunk must be MemoryChunk")
        if not isinstance(chunk.text, str) or not self._tokenize(chunk.text):
            raise ValueError("text must contain a token")

        previous = self._chunks.get(chunk.id)
        if previous is not None:
            for token in set(self._tokenize(previous.text)):
                self._doc_freq[token] -= 1
                if self._doc_freq[token] <= 0:
                    del self._doc_freq[token]
        else:
            self._total_docs += 1

        stored = _clone_chunk(chunk)
        self._chunks[stored.id] = stored
        for token in set(self._tokenize(stored.text)):
            self._doc_freq[token] += 1

    def query(
        self,
        query_text: str,
        *,
        top_k: int = 5,
        metadata_filter: Optional[Dict[str, Any]] = None,
        min_score: float = 0.0,
    ) -> List[MemoryQueryResult]:
        if isinstance(top_k, bool) or not isinstance(top_k, int):
            raise TypeError("top_k must be an integer")
        if top_k < 0:
            raise ValueError("top_k must be non-negative")
        if isinstance(min_score, bool) or not isinstance(min_score, (int, float)):
            raise TypeError("min_score must be numeric")
        if metadata_filter is not None and not isinstance(metadata_filter, dict):
            raise TypeError("metadata_filter must be a mapping")
        if top_k == 0 or not self._chunks:
            return []
        if not isinstance(query_text, str) or not query_text.strip():
            raise ValueError("query is required")
        if not self._tokenize(query_text):
            raise ValueError("query must contain a token")

        idf = self._compute_idf()
        query_vec = self._vectorise(query_text, idf)

        results: List[Tuple[float, MemoryChunk]] = []
        for chunk in self._chunks.values():
            # Metadata filtering
            if metadata_filter:
                skip = False
                for k, v in metadata_filter.items():
                    if chunk.metadata.get(k) != v:
                        skip = True
                        break
                if skip:
                    continue

            chunk_vec = self._vectorise(chunk.text, idf)
            score = self._cosine_similarity(query_vec, chunk_vec)
            if score <= 0.0 or score < min_score:
                continue
            results.append((score, chunk))

        results.sort(key=lambda item: (-item[0], item[1].id))
        return [
            MemoryQueryResult(
                chunk=_clone_chunk(chunk),
                score=score,
                rank=i + 1,
            )
            for i, (score, chunk) in enumerate(results[:top_k])
        ]

    def query_scoped(
        self,
        query_text: str,
        *,
        top_k: int = 5,
        scope: Dict[str, str],
    ) -> List[MemoryQueryResult]:
        """Apply exact metadata scope before TF-IDF scoring."""
        if not isinstance(scope, dict) or not scope:
            raise ValueError("scope must be a non-empty mapping")
        if any(
            not isinstance(key, str)
            or not key
            or not isinstance(value, str)
            or not value
            for key, value in scope.items()
        ):
            raise ValueError("scope keys and values must be non-empty strings")
        return self.query(
            query_text,
            top_k=top_k,
            metadata_filter=dict(scope),
        )

    def delete(self, chunk_id: str) -> bool:
        if chunk_id not in self._chunks:
            return False
        chunk = self._chunks.pop(chunk_id)
        tokens = set(self._tokenize(chunk.text))
        for t in tokens:
            self._doc_freq[t] -= 1
            if self._doc_freq[t] <= 0:
                del self._doc_freq[t]
        self._total_docs -= 1
        return True

    def health(self) -> Dict[str, Any]:
        return {
            "tier": "rag",
            "backend": "in_memory_tfidf",
            "chunks": len(self._chunks),
            "vocabulary": len(self._doc_freq),
            "status": "healthy",
        }


class ChromaDBStore(MemoryStore):
    """
    ChromaDB-backed store with graceful fallback to in-memory.
    Attempts import; if unavailable, raises RagUnavailableError.
    """

    def __init__(self, collection_name: str = "skeleton_memory", *,
                 full_guarded: bool = False, chroma_client=None,
                 embedding_provider=None, source_resolver=None,
                 host: str = "chroma", port: int = 8000, ssl: bool = False) -> None:
        if type(full_guarded) is not bool:
            raise ValueError("full_guarded must be explicit boolean")
        self._full_guarded = full_guarded
        self._collection_name = collection_name
        self._fallback = None if full_guarded else InMemoryTFIDFStore()
        self._client: Any = None
        self._collection: Any = None
        self._available = False
        self._embedding_provider = embedding_provider
        self._source_resolver = source_resolver
        if full_guarded:
            from .local_embeddings import embedding_identity
            if (not callable(getattr(embedding_provider, "embed", None))
                    or not callable(getattr(embedding_provider, "identity", None))
                    or not callable(getattr(embedding_provider, "health", None))
                    or embedding_provider.identity() != embedding_identity()
                    or not callable(source_resolver)):
                raise RagUnavailableError("Pinned embeddings and canonical source resolver required")
            self._embedding_identity = embedding_identity()
            self._client = chroma_client if chroma_client is not None else create_chroma_http_client(
                host=host, port=port, ssl=ssl)
            if type(collection_name) is not str or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{1,99}", collection_name):
                raise ValueError("Bounded Chroma collection name required")
            # A different embedding identity gets a fresh derived index; never
            # overwrite/merge a legacy collection with unknown vector provenance.
            self._collection_name += "_" + self._embedding_identity["digest"][:16]
            metadata = {"hnsw:space": "cosine", "embedding_identity": self._embedding_identity["digest"],
                        "embedding_dimension": self._embedding_identity["dimension"]}
            try:
                self._collection = self._client.get_or_create_collection(
                    name=self._collection_name, metadata=metadata, embedding_function=None)
                observed = self._collection.metadata or {}
                if any(observed.get(key) != value for key, value in metadata.items()):
                    raise ValueError("collection identity")
            except Exception:
                raise RagUnavailableError("Chroma embedding index identity unavailable") from None
            self._available = True
            return
        self._init_chroma()

    def _embed(self, texts: list[str]) -> list[list[float]]:
        from .local_embeddings import embedding_identity, validate_texts, validate_vectors
        validate_texts(texts)
        if self._embedding_provider.identity() != embedding_identity():
            raise RagUnavailableError("Embedding provider identity changed")
        values = validate_vectors(self._embedding_provider.embed(texts), count=len(texts))
        if self._embedding_provider.identity() != embedding_identity():
            raise RagUnavailableError("Embedding provider identity changed")
        return values

    @staticmethod
    def _guarded_scope(metadata) -> dict[str, str]:
        if (type(metadata) is not dict
                or not 2 <= len(metadata) <= 16
                or any(type(key) is not str or not key or key.startswith("$")
                       or type(value) not in (str, int, float, bool)
                       or type(value) is float and not math.isfinite(value)
                       for key, value in metadata.items())
                or any(type(metadata.get(key)) is not str or not metadata[key]
                       or metadata[key] != metadata[key].strip() or len(metadata[key]) > 512
                       for key in ("tenant_id", "namespace"))):
            raise ValueError("Current tenant and namespace required for semantic retrieval")
        return {key: metadata[key] for key in ("tenant_id", "namespace")}

    def _canonical_chunk(self, chunk_id: str, scope: dict[str, str]):
        canonical = self._source_resolver(chunk_id, dict(scope))
        if canonical is None:
            return None
        if not isinstance(canonical, MemoryChunk) or canonical.id != chunk_id:
            raise RagQueryError("Canonical retrieval binding unavailable")
        canonical = _clone_chunk(canonical)
        if (any(canonical.metadata.get(key) != value for key, value in scope.items())
                or canonical.metadata.get("state") != "active"
                or canonical.metadata.get("tombstoned") is True):
            return None
        return canonical

    def _init_chroma(self) -> None:
        try:
            import chromadb
            self._client = chromadb.Client()
            self._collection = self._client.get_or_create_collection(
                name=self._collection_name,
                metadata={"hnsw:space": "cosine"},
            )
            self._available = True
        except ImportError:
            self._available = False
        except Exception as exc:
            raise RagUnavailableError(
                "ChromaDB initialisation failed",
                context={"exception": str(exc)},
            ) from exc

    def add(self, chunk: MemoryChunk) -> None:
        if self._full_guarded:
            chunk = _clone_chunk(chunk)
            scope = self._guarded_scope(chunk.metadata)
            current = self._canonical_chunk(chunk.id, scope)
            if current is None:
                raise RagUnavailableError("Canonical memory is not active in this namespace")
            metadata = {key: value for key, value in current.metadata.items()
                        if type(value) in (str, int, float, bool)}
            metadata.update({"embedding_identity": self._embedding_identity["digest"],
                             "source_sha256": hashlib.sha256(current.text.encode("utf-8")).hexdigest()})
            self._collection.upsert(ids=[current.id], documents=[current.text], metadatas=[metadata],
                                    embeddings=self._embed([current.text]))
            return
        if self._available and self._collection:
            self._collection.add(
                ids=[chunk.id],
                documents=[chunk.text],
                metadatas=[chunk.metadata],
                embeddings=[chunk.embedding] if chunk.embedding else None,
            )
        else:
            self._fallback.add(chunk)

    def query(
        self,
        query_text: str,
        *,
        top_k: int = 5,
        metadata_filter: Optional[Dict[str, Any]] = None,
        min_score: float = 0.0,
    ) -> List[MemoryQueryResult]:
        if not isinstance(query_text, str) or not query_text.strip():
            raise ValueError("query is required")
        if isinstance(top_k, bool) or not isinstance(top_k, int) or top_k < 1:
            raise ValueError("top_k must be a positive integer")
        if isinstance(min_score, bool) or not isinstance(min_score, (int, float)) or not 0.0 <= float(min_score) <= 1.0:
            raise ValueError("min_score must be in [0, 1]")
        if self._full_guarded:
            if top_k > 64:
                raise ValueError("Semantic retrieval limit exceeds 64")
            scope = self._guarded_scope(metadata_filter)
            clauses = [{key: value} for key, value in metadata_filter.items()]
            clauses.append({"embedding_identity": self._embedding_identity["digest"]})
            try:
                raw = self._collection.query(query_embeddings=self._embed([query_text]),
                                             n_results=top_k, where={"$and": clauses},
                                             include=["metadatas", "distances"])
                ids, distances, metadatas = raw["ids"][0], raw["distances"][0], raw["metadatas"][0]
                if (not isinstance(ids, list) or len(ids) > top_k
                        or len(distances) != len(ids) or len(metadatas) != len(ids)):
                    raise ValueError("shape")
                admitted = []
                for key, distance, projected in zip(ids, distances, metadatas):
                    if (type(key) is not str or type(distance) not in (int, float)
                            or not math.isfinite(distance) or type(projected) is not dict):
                        raise ValueError("row")
                    if projected.get("embedding_identity") != self._embedding_identity["digest"]:
                        raise ValueError("embedding identity")
                    # Vector documents and metadata are never content authority.
                    current = self._canonical_chunk(key, scope)
                    if current is None or any(current.metadata.get(k) != v
                                              for k, v in metadata_filter.items()):
                        continue
                    if projected.get("source_sha256") != hashlib.sha256(current.text.encode("utf-8")).hexdigest():
                        continue
                    score = max(0.0, min(1.0, 1.0 - float(distance)))
                    if score >= min_score:
                        admitted.append(MemoryQueryResult(chunk=current, score=score, rank=len(admitted) + 1))
                return admitted
            except (RagUnavailableError, RagQueryError, ValueError):
                raise
            except Exception:
                raise RagQueryError("Guarded Chroma query unavailable") from None
        if self._available and self._collection:
            try:
                results = self._collection.query(
                    query_texts=[query_text],
                    n_results=top_k,
                    where=metadata_filter,
                )
            except Exception as exc:
                raise RagQueryError(
                    f"ChromaDB query failed: {exc}",
                    context={"query": query_text, "top_k": top_k},
                ) from exc
            ids = results.get("ids") if isinstance(results, dict) else None
            distances = results.get("distances") if isinstance(results, dict) else None
            documents = results.get("documents") if isinstance(results, dict) else None
            metadatas = results.get("metadatas") if isinstance(results, dict) else None
            if not isinstance(ids, list) or not ids or not isinstance(ids[0], list):
                raise RagQueryError("query ids are required", context={"query": query_text})
            row = ids[0]
            if (
                not isinstance(distances, list)
                or not distances
                or not isinstance(distances[0], list)
                or len(distances[0]) != len(row)
            ):
                raise RagQueryError("query distances are required", context={"query": query_text})
            if not isinstance(documents, list) or not documents or not isinstance(documents[0], list) or len(documents[0]) != len(row):
                raise RagQueryError("query documents are required", context={"query": query_text})
            if not isinstance(metadatas, list) or not metadatas or not isinstance(metadatas[0], list) or len(metadatas[0]) != len(row):
                raise RagQueryError("query metadata is required", context={"query": query_text})
            memory_results: List[MemoryQueryResult] = []
            for i, chunk_id in enumerate(row):
                distance = distances[0][i]
                if isinstance(distance, bool) or not isinstance(distance, (int, float)) or not math.isfinite(float(distance)):
                    raise RagQueryError("query distance must be finite", context={"query": query_text})
                similarity = 1.0 - float(distance)
                if similarity >= min_score:
                    chunk = MemoryChunk(
                        id=chunk_id,
                        text=documents[0][i],
                        metadata=metadatas[0][i],
                        source_tier="rag",
                        confidence=similarity,
                    )
                    memory_results.append(
                        MemoryQueryResult(chunk=chunk, score=similarity, rank=i + 1)
                    )
            return memory_results
        return self._fallback.query(
            query_text, top_k=top_k, metadata_filter=metadata_filter, min_score=min_score
        )

    def query_scoped(
        self,
        query_text: str,
        *,
        top_k: int = 5,
        scope: Dict[str, str],
    ) -> List[MemoryQueryResult]:
        """Apply Chroma/fallback metadata scope before nearest-neighbor ranking."""
        if not isinstance(scope, dict) or not scope:
            raise ValueError("scope must be a non-empty mapping")
        if any(
            not isinstance(key, str)
            or not key
            or not isinstance(value, str)
            or not value
            for key, value in scope.items()
        ):
            raise ValueError("scope keys and values must be non-empty strings")
        return self.query(
            query_text,
            top_k=top_k,
            metadata_filter=dict(scope),
        )

    def delete(self, chunk_id: str, *, scope=None) -> bool:
        if self._full_guarded:
            scope = self._guarded_scope(scope)
            try:
                self._collection.delete(ids=[chunk_id], where={"$and": [
                    {key: value} for key, value in scope.items()]})
                return True
            except Exception:
                return False
        if self._available and self._collection:
            try:
                self._collection.delete(ids=[chunk_id])
                return True
            except Exception:
                return False
        else:
            return self._fallback.delete(chunk_id)

    def health(self) -> Dict[str, Any]:
        if self._full_guarded:
            try:
                observed = self._client.heartbeat()
                embedding = self._embedding_provider.health()
                ready = (type(observed) is int and observed > 0
                         and self._client.get_version() == CHROMA_SERVER_VERSION
                         and self._embedding_provider.identity() == self._embedding_identity
                         and embedding.get("loaded") is True
                         and embedding.get("identity") == self._embedding_identity)
            except Exception:
                ready = False
            return {"tier": "rag", "backend": "chroma_http", "available": ready,
                    "status": "healthy" if ready else "unavailable", "fallback": False,
                    "embedding_identity": dict(self._embedding_identity),
                    "client_version": CHROMA_CLIENT_VERSION, "server_api_version": CHROMA_SERVER_VERSION,
                    "expected_server_binary_version": CHROMA_SERVER_BINARY_VERSION,
                    "canonical_content_revalidation_required": True,
                    "deployment_qualified": False}
        return {
            "tier": "rag",
            "backend": "chromadb" if self._available else "in_memory_tfidf_fallback",
            "available": self._available,
            "fallback_health": self._fallback.health(),
            "status": "healthy" if self._available else "degraded",
        }
