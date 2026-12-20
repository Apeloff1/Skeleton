"""
╔══════════════════════════════════════════════════════════════════════════════╗
║              RAG SERVICE v15.0 - Long-Term Memory for Jeeves                 ║
║                                                                              ║
║  ChromaDB-powered Retrieval-Augmented Generation for:                        ║
║  • Learning session memory                                                   ║
║  • User progress tracking                                                    ║
║  • Concept explanations caching                                              ║
║  • Co-coding context preservation                                            ║
╚══════════════════════════════════════════════════════════════════════════════╝
"""

import hashlib
import json
import math
import os
import threading
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from .rag_state_repository import RAGStateConflict, RAGStateRepository

# Lazy import ChromaDB to handle missing dependency gracefully
_chroma_client = None
_collections: Dict[str, Any] = {}
_trusted_full_configuration = None
_full_guarded_required = False
_service_lock = threading.Lock()
_MAX_CONTEXT_PASSAGES = 64


def _context_passages(document: str) -> list[str]:
    """Bound MiniLM input without loading a second tokenizer in the backend.

    Retain a short overlap on long lines. Cut on code point boundaries, with
    preference for whitespace. No silent truncation of the original document.
    """
    data = document.encode("utf-8")
    if len(data) > 8192:
        raise ValueError("Co-coding source exceeds the projection budget")
    passages = []
    while data:
        part = data[:240].decode("utf-8", errors="ignore")
        end = len(part.encode())
        if end < len(data):
            split = max(data.rfind(b" ", 192, end), data.rfind(b"\n", 192, end))
            if split >= 0:
                end = split + 1
                part = data[:end].decode()
        if part.strip():
            passages.append(part)
        if end == len(data):
            break
        offset = end - 32
        while data[offset] & 0xC0 == 0x80:
            offset += 1
        data = data[offset:]
    if not 1 <= len(passages) <= _MAX_CONTEXT_PASSAGES:
        raise ValueError("Invalid projection passage count")
    return passages


def _passage_id(session_id: str, index: int) -> str:
    if index == 0:
        return session_id
    return "passage-" + hashlib.sha256(f"{session_id}\0{index}".encode()).hexdigest()


def require_full_guarded_rag():
    """Trusted startup latch; pending full mode never uses a legacy alias."""
    global _full_guarded_required
    _full_guarded_required = True


def _check_retrieval_lifetime():
    # Preserve the full-mode latch after drain. No consumer, including an
    # inherited alias, may write to Mongo or recreate a legacy client then.
    if _trusted_full_configuration is not None and _trusted_full_configuration["retired"]:
        from skeleton.memory.local_embeddings import LocalEmbeddingUnavailable
        raise LocalEmbeddingUnavailable("Full guarded retrieval has stopped")


def _current_guarded_mode(method):
    from functools import wraps
    @wraps(method)
    def guarded(self, *args, **kwargs):
        _check_retrieval_lifetime()
        if _full_guarded_required and self._full_guarded is not True:
            from skeleton.memory.local_embeddings import LocalEmbeddingUnavailable
            raise LocalEmbeddingUnavailable("Full guarded retrieval is required")
        return method(self, *args, **kwargs)
    return guarded


def _matches_projection(metadata: Dict, where: Dict) -> bool:
    if "$and" in where:
        return all(_matches_projection(metadata, clause) for clause in where["$and"])
    return all(metadata.get(key) == value for key, value in where.items())


def get_chroma_client(*, full_guarded: bool = False, host: str = "chroma", port: int = 8000, ssl: bool = False):
    """Get or create ChromaDB client (lazy initialization)."""
    _check_retrieval_lifetime()
    if _trusted_full_configuration is not None:
        return _trusted_full_configuration["chroma_client"]
    if _full_guarded_required and full_guarded is not True:
        from skeleton.memory.local_embeddings import LocalEmbeddingUnavailable
        raise LocalEmbeddingUnavailable("Full guarded retrieval is still preparing")
    if full_guarded:
        from skeleton.memory.rag import create_chroma_http_client
        return create_chroma_http_client(host=host, port=port, ssl=ssl)
    global _chroma_client
    
    if _chroma_client is None:
        try:
            import chromadb
            from chromadb.config import Settings
            
            persist_dir = os.getenv("CHROMA_PERSIST_DIR", "./chroma_data")
            
            _chroma_client = chromadb.Client(Settings(
                anonymized_telemetry=False,
                is_persistent=True,
                persist_directory=persist_dir
            ))
        except ImportError:
            # ChromaDB not installed - use mock
            _chroma_client = MockChromaClient()
        except Exception as e:
            print(f"ChromaDB initialization error: {e}")
            _chroma_client = MockChromaClient()
    
    return _chroma_client


class MockChromaClient:
    """Mock ChromaDB client for when ChromaDB is not available."""
    
    def __init__(self):
        self._collections: Dict[str, "MockCollection"] = {}
    
    def get_or_create_collection(self, name: str, **kwargs) -> "MockCollection":
        if name not in self._collections:
            self._collections[name] = MockCollection(name)
        return self._collections[name]
    
    def list_collections(self) -> List[str]:
        return list(self._collections.keys())


class MockCollection:
    """Mock collection for when ChromaDB is not available."""
    
    def __init__(self, name: str):
        self.name = name
        self._documents: List[Dict] = []
    
    def add(self, documents: List[str], metadatas: List[Dict], ids: List[str]):
        for doc, meta, id_ in zip(documents, metadatas, ids):
            self._documents.append({
                "id": id_,
                "document": doc,
                "metadata": meta
            })
    
    def query(self, query_texts: List[str], n_results: int = 5, where: Optional[Dict] = None):
        # Simple mock - return most recent documents
        filtered = self._documents
        if where:
            filtered = [d for d in self._documents 
                       if _matches_projection(d["metadata"], where)]
        
        results = filtered[-n_results:]
        return {
            "documents": [[d["document"] for d in results]],
            "metadatas": [[d["metadata"] for d in results]],
            "distances": [[0.1] * len(results)],
            "ids": [[d["id"] for d in results]]
        }
    
    def count(self) -> int:
        return len(self._documents)
    
    def get(self, ids: Optional[List[str]] = None, where: Optional[Dict] = None):
        if ids:
            results = [d for d in self._documents if d["id"] in ids]
        elif where:
            results = [d for d in self._documents 
                      if _matches_projection(d["metadata"], where)]
        else:
            results = self._documents
        
        return {
            "documents": [d["document"] for d in results],
            "metadatas": [d["metadata"] for d in results],
            "ids": [d["id"] for d in results]
        }
    
    def delete(self, ids: Optional[List[str]] = None, where: Optional[Dict] = None):
        if ids:
            self._documents = [d for d in self._documents if d["id"] not in ids]
        elif where:
            self._documents = [d for d in self._documents 
                             if not _matches_projection(d["metadata"], where)]


# =============================================================================
# RAG Service Class
# =============================================================================

class RAGService:
    """
    RAG Service for Jeeves long-term memory.
    
    Collections:
    - learning_sessions: User learning session history
    - concepts: Concept explanations and examples
    - user_progress: User progress and mastery data
    - cocoding_context: Co-coding session context
    - feedback: User feedback and ratings
    """
    
    # Chroma collections are retrieval projections only. Structured user
    # progress is intentionally absent: it is canonical Mongo state.
    PROJECTION_COLLECTIONS = [
        "learning_sessions",
        "concepts",
        "cocoding_context",
        "feedback",
    ]
    COLLECTIONS = PROJECTION_COLLECTIONS

    def __init__(self, state_repository: RAGStateRepository | None = None, *,
                 full_guarded: bool | None = None, embedding_provider=None,
                 source_resolver=None, chroma_client=None,
                 chroma_host: str = "chroma", chroma_port: int = 8000,
                 chroma_ssl: bool = False):
        _check_retrieval_lifetime()
        configured = _trusted_full_configuration
        if _full_guarded_required and configured is None and full_guarded is not True:
            from skeleton.memory.local_embeddings import LocalEmbeddingUnavailable
            raise LocalEmbeddingUnavailable("Full guarded retrieval is still preparing")
        if configured is not None:
            if full_guarded is False:
                raise ValueError("Installed full guarded retrieval cannot be downgraded")
            requested = {"state_repository": state_repository, "embedding_provider": embedding_provider,
                         "source_resolver": source_resolver, "chroma_client": chroma_client}
            if any(value is not None and value is not configured[key] for key, value in requested.items()):
                raise ValueError("Installed guarded retrieval owner cannot be replaced")
            state_repository = configured["state_repository"]
            embedding_provider = configured["embedding_provider"]
            source_resolver = configured["source_resolver"]
            chroma_client = configured["chroma_client"]
            full_guarded = True
        if full_guarded is None:
            full_guarded = False
        if type(full_guarded) is not bool:
            raise ValueError("full_guarded must be explicit boolean")
        self._full_guarded = full_guarded
        self._embedding_provider = embedding_provider
        self._projection_collections = {}
        if full_guarded:
            from skeleton.memory.local_embeddings import embedding_identity, LocalEmbeddingUnavailable
            if (not callable(getattr(embedding_provider, "embed", None))
                    or not callable(getattr(embedding_provider, "identity", None))
                    or embedding_provider.identity() != embedding_identity()
                    or isinstance(chroma_client, MockChromaClient)):
                raise LocalEmbeddingUnavailable("Pinned engine embeddings and real Chroma HTTP required")
            self._embedding_identity = embedding_identity()
        self.client = chroma_client if chroma_client is not None else get_chroma_client(
            full_guarded=full_guarded, host=chroma_host, port=chroma_port, ssl=chroma_ssl)
        self.state = state_repository or RAGStateRepository()
        self._source_resolver = source_resolver or self._resolve_from_mongo
        if not callable(self._source_resolver):
            raise ValueError("Canonical RAG source resolver required")
        self._projection_failures = 0
        self._init_collections()
    
    def _init_collections(self):
        """Initialize all collections."""
        global _collections
        for name in self.COLLECTIONS:
            if self._full_guarded:
                self._get_collection(name)
                continue
            full_name = f"jeeves_{name}"
            _collections[full_name] = self.client.get_or_create_collection(
                name=full_name,
                metadata={"description": f"Jeeves {name} projection"}
            )
    
    @_current_guarded_mode
    def _get_collection(self, name: str):
        """Get a rebuildable projection collection by name."""
        if self._full_guarded:
            if name not in self.PROJECTION_COLLECTIONS:
                raise ValueError("Unknown canonical RAG projection")
            if name not in self._projection_collections:
                metadata = {"description": f"Jeeves {name} projection", "hnsw:space": "cosine",
                            "embedding_identity": self._embedding_identity["digest"],
                            "embedding_dimension": self._embedding_identity["dimension"]}
                collection = self.client.get_or_create_collection(
                    name=f"jeeves_{name}_{self._embedding_identity['digest'][:16]}",
                    metadata=metadata, embedding_function=None)
                if any((collection.metadata or {}).get(key) != value for key, value in metadata.items()):
                    raise ValueError("Canonical RAG embedding index identity mismatch")
                self._projection_collections[name] = collection
            return self._projection_collections[name]
        full_name = f"jeeves_{name}"
        if full_name not in _collections:
            _collections[full_name] = self.client.get_or_create_collection(
                name=full_name,
                metadata={"description": f"Jeeves {name} projection"}
            )
        return _collections[full_name]

    def _embed(self, texts):
        from skeleton.memory.local_embeddings import embedding_identity, validate_texts, validate_vectors
        validate_texts(texts)
        if self._embedding_provider.identity() != embedding_identity():
            raise ValueError("Engine embedding identity changed")
        vectors = validate_vectors(self._embedding_provider.embed(texts), count=len(texts))
        if self._embedding_provider.identity() != embedding_identity():
            raise ValueError("Engine embedding identity changed")
        return vectors

    @_current_guarded_mode
    def _query(self, collection, *, text, limit, where=None):
        if self._full_guarded:
            if type(limit) is not int or not 1 <= limit <= 64:
                raise ValueError("Semantic retrieval limit must be 1..64")
            result = collection.query(query_embeddings=self._embed([text]), n_results=limit,
                                      where=where, include=["metadatas", "distances"])
            if (type(result) is not dict
                    or any(type(result.get(key)) is not list or len(result[key]) != 1
                           or type(result[key][0]) is not list for key in ("ids", "metadatas", "distances"))):
                raise ValueError("Semantic projection response shape invalid")
            ids, metadata, distances = (result[key][0] for key in ("ids", "metadatas", "distances"))
            if (len(ids) > limit or len(metadata) != len(ids) or len(distances) != len(ids)
                    or any(type(key) is not str or not key or len(key) > 512 for key in ids)
                    or len(set(ids)) != len(ids)
                    or any(type(value) is not dict for value in metadata)
                    or any(type(value) not in (int, float) or not 0 <= value <= 2
                           or not math.isfinite(value) for value in distances)):
                raise ValueError("Semantic projection response rows invalid")
            return result
        return collection.query(query_texts=[text], n_results=limit, where=where)

    def _resolve_from_mongo(self, kind, record_id, scope):
        if scope.get("namespace") != kind:
            return None
        if kind == "cocoding_context":
            return self.state.get_cocoding_context(record_id, user_id=scope.get("user_id"),
                                                   tenant_id=scope.get("tenant_id"))
        if kind == "concepts":
            return self.state.get_concept(record_id)
        return None

    def _resolve_hit(self, kind, record_id, scope, projected):
        row = self._source_resolver(kind, record_id, dict(scope))
        if row is None or type(row) is not dict:
            return None
        identity_field = {"cocoding_context": "session_id", "concepts": "concept_id"}.get(kind)
        if (not identity_field or row.get(identity_field) != record_id
                or row.get("namespace", kind) != kind
                or row.get("state", "active") != "active" or row.get("deleted") is True
                or row.get("tombstoned") is True
                or any(row.get(key) != value for key, value in scope.items() if key != "namespace")):
            return None
        if (type(projected) is not dict
                or projected.get("embedding_identity") != self._embedding_identity["digest"]
                or projected.get("namespace") != kind):
            return None
        content = (self._canonical_cocoding_content(row) if kind == "cocoding_context"
                   else self._canonical_concept_content(row))
        if projected.get("source_sha256") != hashlib.sha256(content.encode("utf-8")).hexdigest():
            return None
        return row

    @staticmethod
    def _utc_now() -> str:
        return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")

    @staticmethod
    def _projection_metadata(values: Dict[str, Any]) -> Dict[str, Any]:
        """Keep Chroma metadata projection-safe and payload-light."""
        allowed = (str, int, float, bool)
        projected: Dict[str, Any] = {}
        for key, value in values.items():
            if value is None:
                continue
            if isinstance(value, allowed):
                projected[str(key)] = value
            else:
                projected[str(key)] = json.dumps(
                    value,
                    sort_keys=True,
                    ensure_ascii=False,
                    default=str,
                )
        return projected

    @_current_guarded_mode
    def _project_add(
        self,
        collection_name: str,
        *,
        document: str,
        metadata: Dict[str, Any],
        record_id: str,
    ) -> bool:
        """Best-effort projection after canonical state has committed."""
        try:
            collection = self._get_collection(collection_name)
            if self._full_guarded:
                projection = self._projection_metadata(metadata)
                projection.update({"embedding_identity": self._embedding_identity["digest"],
                                   "namespace": collection_name,
                                   "source_sha256": hashlib.sha256(document.encode("utf-8")).hexdigest()})
                if collection_name == "cocoding_context":
                    from skeleton.memory.local_embeddings import MAX_BATCH
                    passages = _context_passages(document)
                    vectors = []
                    for start in range(0, len(passages), MAX_BATCH):
                        vectors.extend(self._embed(passages[start:start + MAX_BATCH]))
                    # Only vectors and digests are needed for recall. Keep private text in Mongo.
                    collection.upsert(
                        ids=[_passage_id(record_id, i) for i in range(len(passages))],
                        metadatas=[{**projection, "session_id": record_id, "passage_index": i,
                                    "passage_sha256": hashlib.sha256(text.encode()).hexdigest()}
                                   for i, text in enumerate(passages)],
                        embeddings=vectors,
                    )
                    return True
                collection.upsert(documents=[document], metadatas=[projection], ids=[record_id],
                                  embeddings=self._embed([document]))
                return True
            try:
                collection.delete(ids=[record_id])
            except Exception:
                pass
            collection.add(
                documents=[document],
                metadatas=[self._projection_metadata(metadata)],
                ids=[record_id],
            )
            return True
        except Exception:
            self._projection_failures += 1
            return False

    @staticmethod
    def _canonical_concept_content(row: Dict[str, Any]) -> str:
        content = f"{row.get('name', '')}\n\n{row.get('explanation', '')}\n\nExamples:\n"
        content += "\n".join(f"- {item}" for item in row.get("examples", []))
        return content

    @staticmethod
    def _canonical_cocoding_content(row: Dict[str, Any]) -> str:
        if row.get("project_note") is True:
            parts = [row["context"], *row["code_snippets"], *row["decisions"]]
            return "\n\n".join(parts)
        content = f"Context: {row.get('context', '')}\n\nCode:\n"
        content += "\n---\n".join(str(item) for item in row.get("code_snippets", []))
        content += "\n\nDecisions:\n"
        content += "\n".join(f"- {item}" for item in row.get("decisions", []))
        return content
    
    # =========================================================================
    # Learning Sessions
    # =========================================================================
    
    @_current_guarded_mode
    def store_learning_session(
        self,
        user_id: str,
        topic: str,
        content: str,
        duration_minutes: int,
        mastery_delta: float = 0.0,
        metadata: Optional[Dict] = None
    ) -> str:
        """Commit a learning session to Mongo, then project it to Chroma."""
        timestamp = self._utc_now()
        session_id = hashlib.sha256(
            f"{user_id}:{topic}:{timestamp}".encode()
        ).hexdigest()[:16]

        row = self.state.put_learning_session(
            session_id=session_id,
            user_id=user_id,
            topic=topic,
            content=content,
            duration_minutes=duration_minutes,
            mastery_delta=mastery_delta,
            timestamp=timestamp,
            metadata=metadata,
        )
        self._project_add(
            "learning_sessions",
            document=row["content"],
            metadata={
                "session_id": row["session_id"],
                "user_id": row["user_id"],
                "topic": row["topic"],
                "duration_minutes": row["duration_minutes"],
                "mastery_delta": row["mastery_delta"],
                "timestamp": row["timestamp"],
                "authority": "mongo",
            },
            record_id=row["session_id"],
        )
        return row["session_id"]

    @_current_guarded_mode
    def get_user_sessions(
        self,
        user_id: str,
        topic: Optional[str] = None,
        limit: int = 10
    ) -> List[Dict]:
        """Read canonical learning sessions from Mongo.

        user_id='*' is retained only as a projection-search compatibility path
        for the legacy generic memory search helper. It is retrieval, not an
        ownership/authority read.
        """
        if user_id != "*":
            rows = self.state.list_learning_sessions(
                user_id,
                topic=topic,
                limit=limit,
            )
            return [
                {
                    "content": row["content"],
                    "metadata": {
                        "session_id": row["session_id"],
                        "user_id": row["user_id"],
                        "topic": row["topic"],
                        "duration_minutes": row["duration_minutes"],
                        "mastery_delta": row["mastery_delta"],
                        "timestamp": row["timestamp"],
                        "authority": "mongo",
                        **dict(row.get("metadata") or {}),
                    },
                }
                for row in rows
            ]

        if self._full_guarded:
            raise ValueError("Unscoped learning-session vector search is unavailable")

        collection = self._get_collection("learning_sessions")
        results = collection.query(
            query_texts=["learning session"],
            n_results=limit,
        )
        sessions = []
        if results.get("documents"):
            for i, doc in enumerate(results["documents"][0]):
                meta = results.get("metadatas", [[]])[0][i] or {}
                sessions.append({"content": doc, "metadata": meta})
        return sessions

    @_current_guarded_mode
    def store_concept(
        self,
        concept_id: str,
        name: str,
        explanation: str,
        examples: List[str],
        domain: str,
        difficulty: float = 0.5
    ) -> str:
        """Commit a concept to Mongo before projecting it to Chroma."""
        row = self.state.put_concept(
            concept_id=concept_id,
            name=name,
            explanation=explanation,
            examples=examples,
            domain=domain,
            difficulty=difficulty,
            timestamp=self._utc_now(),
        )
        self._project_add(
            "concepts",
            document=self._canonical_concept_content(row),
            metadata={
                "concept_id": row["concept_id"],
                "name": row["name"],
                "domain": row["domain"],
                "difficulty": row["difficulty"],
                "example_count": len(row["examples"]),
                "timestamp": row["timestamp"],
                "authority": "mongo",
            },
            record_id=row["concept_id"],
        )
        return row["concept_id"]

    @_current_guarded_mode
    def search_concepts(
        self,
        query: str,
        domain: Optional[str] = None,
        max_difficulty: Optional[float] = None,
        limit: int = 5,
        *, tenant_id: str | None = None, namespace: str = "concepts",
    ) -> List[Dict]:
        """Retrieve via Chroma but validate concept hits against Mongo authority."""
        collection = self._get_collection("concepts")

        if self._full_guarded and (type(tenant_id) is not str or not tenant_id.strip() or namespace != "concepts"):
            raise ValueError("Current tenant and concepts namespace required")

        where_filter = {}
        if domain:
            where_filter["domain"] = domain

        try:
            if self._full_guarded:
                where_filter = {"$and": [{"tenant_id": tenant_id}, {"namespace": namespace},
                                         *([{ "domain": domain}] if domain else [])]}
            results = self._query(collection, text=query, limit=limit,
                                  where=where_filter if where_filter else None)
        except Exception:
            if self._full_guarded:
                raise
            results = {}

        ids = (results.get("ids") or [[]])[0] if results else []
        distances = (results.get("distances") or [[]])[0] if results else []
        concepts: List[Dict] = []
        for i, projected_id in enumerate(ids):
            canonical = (self._resolve_hit("concepts", str(projected_id),
                         {"tenant_id": tenant_id, "namespace": namespace},
                         (results.get("metadatas") or [[]])[0][i]) if self._full_guarded
                         else self.state.get_concept(str(projected_id)))
            if canonical is None:
                continue
            if domain and canonical["domain"] != domain:
                continue
            if (
                max_difficulty is not None
                and canonical["difficulty"] > max_difficulty
            ):
                continue
            concepts.append(
                {
                    "content": self._canonical_concept_content(canonical),
                    "metadata": {
                        "concept_id": canonical["concept_id"],
                        "name": canonical["name"],
                        "domain": canonical["domain"],
                        "difficulty": canonical["difficulty"],
                        "example_count": len(canonical["examples"]),
                        "timestamp": canonical["timestamp"],
                        "authority": "mongo",
                    },
                    "relevance": (
                        1 - distances[i]
                        if i < len(distances)
                        else 1.0
                    ),
                }
            )
            if len(concepts) >= limit:
                break

        return concepts
    
    # =========================================================================
    # User Progress
    # =========================================================================
    
    @_current_guarded_mode
    def update_user_progress(
        self,
        user_id: str,
        domain: str,
        mastery_level: float,
        concepts_learned: List[str],
        total_hours: float
    ) -> str:
        """Update authoritative user progress in Mongo only."""
        row = self.state.upsert_user_progress(
            user_id=user_id,
            domain=domain,
            mastery_level=mastery_level,
            concepts_learned=concepts_learned,
            total_hours=total_hours,
            updated_at=self._utc_now(),
        )
        return row["progress_id"]

    @_current_guarded_mode
    def get_user_progress(self, user_id: str) -> Dict[str, Any]:
        """Get authoritative user progress from Mongo."""
        rows = self.state.get_user_progress(user_id)
        progress: Dict[str, Any] = {}
        for domain, row in rows.items():
            progress[domain] = {
                "data": {
                    "mastery_level": row["mastery_level"],
                    "concepts_learned": list(row["concepts_learned"]),
                    "total_hours": row["total_hours"],
                },
                "metadata": {
                    "progress_id": row["progress_id"],
                    "user_id": row["user_id"],
                    "domain": row["domain"],
                    "mastery_level": row["mastery_level"],
                    "concept_count": row["concept_count"],
                    "total_hours": row["total_hours"],
                    "updated_at": row["updated_at"],
                    "authority": "mongo",
                },
            }
        return progress

    @_current_guarded_mode
    def store_cocoding_context(
        self,
        session_id: str,
        user_id: str,
        pipeline: str,
        context: str,
        code_snippets: List[str],
        decisions: List[str],
        *,
        tenant_id: str | None = None,
    ) -> str:
        """Commit co-coding state to Mongo before semantic projection."""
        row = self.state.put_cocoding_context(
            session_id=session_id,
            user_id=user_id,
            tenant_id=tenant_id,
            pipeline=pipeline,
            context=context,
            code_snippets=code_snippets,
            decisions=decisions,
            timestamp=self._utc_now(),
        )
        self._project_context(row)
        return row["session_id"]

    def _project_context(self, row):
        return self._project_add(
            "cocoding_context",
            document=self._canonical_cocoding_content(row),
            metadata={
                "session_id": row["session_id"],
                "user_id": row["user_id"],
                "tenant_id": row["tenant_id"],
                "pipeline": row["pipeline"],
                "project_note": row.get("project_note") is True,
                "snippet_count": len(row.get("code_snippets") or []),
                "decision_count": len(row.get("decisions") or []),
                "timestamp": row["timestamp"],
                "authority": "mongo",
            },
            record_id=row["session_id"],
        )

    def _remove_projection(self, session_id: str) -> bool:
        try:
            self._get_collection("cocoding_context").delete(
                ids=[_passage_id(session_id, i) for i in range(_MAX_CONTEXT_PASSAGES)])
            return True
        except Exception:
            self._projection_failures += 1
            return False

    @_current_guarded_mode
    def save_project_note(self, **fields) -> tuple[dict, bool]:
        if not self._full_guarded:
            raise ValueError("Project notes require full guarded retrieval")
        row = self.state.save_project_note(**fields)
        indexed = self._project_context(row)
        # A concurrent retirement can commit between the insert and Chroma's reply.
        if self.state.get_cocoding_context(
            row["session_id"], user_id=row["user_id"], tenant_id=row["tenant_id"]
        ) is None:
            self._remove_projection(row["session_id"])
            raise RAGStateConflict("Project note was retired")
        return row, indexed

    @_current_guarded_mode
    def retire_project_note(self, **fields) -> bool | None:
        if not self._full_guarded:
            raise ValueError("Project notes require full guarded retrieval")
        if not self.state.retire_project_note(**fields):
            return None
        return self._remove_projection(fields["session_id"])

    @_current_guarded_mode
    def get_relevant_context(
        self,
        user_id: str,
        query: str,
        pipeline: Optional[str] = None,
        limit: int = 3,
        *,
        tenant_id: str | None = None,
        project_notes: bool = False,
    ) -> List[Dict]:
        """Retrieve via Chroma but validate every hit against Mongo authority."""
        if not isinstance(tenant_id, str) or not tenant_id.strip() or not isinstance(user_id, str) or not user_id.strip():
            return []
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
            return []
        collection = self._get_collection("cocoding_context")
        clauses = [{"user_id": user_id}, {"tenant_id": tenant_id}]
        if pipeline:
            clauses.append({"pipeline": pipeline})
        if project_notes:
            if not self._full_guarded or not pipeline:
                raise ValueError("Guarded project scope required")
            clauses.append({"project_note": True})
        where_filter = {"$and": clauses}

        try:
            # Reserve a fixed candidate budget. Retired projections and many
            # matching passages from one source must not consume the result limit.
            if self._full_guarded and limit > 64:
                raise ValueError("Semantic retrieval limit must be 1..64")
            results = self._query(collection, text=query, limit=64 if self._full_guarded else limit,
                                  where=where_filter)
        except Exception:
            if self._full_guarded:
                raise
            results = {}

        contexts: List[Dict] = []
        ids = (results.get("ids") or [[]])[0] if results else []
        distances = (results.get("distances") or [[]])[0] if results else []

        seen: set[str] = set()
        for i, projected_id in enumerate(ids):
            passage = None
            if self._full_guarded:
                projection = results["metadatas"][0][i]
                key = projection.get("session_id", projected_id)
                index = projection.get("passage_index", 0)
                if (type(key) is not str or not key or len(key) > 512 or key in seen
                        or type(index) is not int or not 0 <= index < _MAX_CONTEXT_PASSAGES
                        or projected_id != _passage_id(key, index)
                        or projection.get("project_note", False) is not project_notes
                        or projection.get("user_id") != user_id or projection.get("tenant_id") != tenant_id):
                    continue
                canonical = self._resolve_hit("cocoding_context", key,
                    {"tenant_id": tenant_id, "user_id": user_id, "namespace": "cocoding_context"}, projection)
                if canonical is None or canonical.get("project_note", False) is not project_notes:
                    continue
                if "passage_index" in projection or project_notes:
                    parts = _context_passages(self._canonical_cocoding_content(canonical))
                    if (index >= len(parts) or projection.get("passage_sha256")
                            != hashlib.sha256(parts[index].encode()).hexdigest()):
                        continue
                    passage = parts[index]
                seen.add(key)
            else:
                canonical = self.state.get_cocoding_context(
                    str(projected_id), user_id=user_id, tenant_id=tenant_id)
            if canonical is None:
                continue
            if canonical.get("project_note", False) is not project_notes:
                continue
            if canonical.get("user_id") != user_id or canonical.get("tenant_id") != tenant_id:
                continue
            if pipeline and canonical.get("pipeline") != pipeline:
                continue
            contexts.append({
                "content": self._canonical_cocoding_content(canonical),
                **({"note": canonical, "passage": passage} if project_notes else {}),
                "metadata": {
                    "session_id": canonical["session_id"],
                    "user_id": canonical["user_id"],
                    "tenant_id": canonical["tenant_id"],
                    "pipeline": canonical["pipeline"],
                    "timestamp": canonical["timestamp"],
                    "authority": "mongo",
                },
                "relevance": 1 - (distances[i] if i < len(distances) else 0),
            })
            if len(contexts) == limit:
                break

        if contexts:
            return contexts[:limit]

        if self._full_guarded:
            return []

        rows = self.state.list_cocoding_context(
            user_id,
            pipeline=pipeline,
            limit=limit,
            tenant_id=tenant_id,
        )
        return [
            {
                "content": self._canonical_cocoding_content(row),
                "metadata": {
                    "session_id": row["session_id"],
                    "user_id": row["user_id"],
                    "tenant_id": row["tenant_id"],
                    "pipeline": row["pipeline"],
                    "timestamp": row["timestamp"],
                    "authority": "mongo",
                },
                "relevance": 0.0,
            }
            for row in rows
            if row.get("user_id") == user_id and row.get("tenant_id") == tenant_id
            and (not pipeline or row.get("pipeline") == pipeline)
        ]

    @_current_guarded_mode
    def store_feedback(
        self,
        user_id: str,
        feedback_type: str,
        content: str,
        rating: Optional[int] = None,
        context: Optional[Dict] = None
    ) -> str:
        """Commit feedback to Mongo before semantic projection."""
        timestamp = self._utc_now()
        feedback_id = hashlib.sha256(
            f"{user_id}:{feedback_type}:{timestamp}".encode()
        ).hexdigest()[:16]
        row = self.state.put_feedback(
            feedback_id=feedback_id,
            user_id=user_id,
            feedback_type=feedback_type,
            content=content,
            rating=rating,
            context=context,
            timestamp=timestamp,
        )
        self._project_add(
            "feedback",
            document=row["content"],
            metadata={
                "feedback_id": row["feedback_id"],
                "user_id": row["user_id"],
                "feedback_type": row["feedback_type"],
                "rating": row["rating"],
                "timestamp": row["timestamp"],
                "authority": "mongo",
            },
            record_id=row["feedback_id"],
        )
        return row["feedback_id"]

    @_current_guarded_mode
    def migrate_legacy_chroma_state(self) -> Dict[str, int]:
        """Idempotently import legacy Chroma-owned product state into Mongo."""
        if self._full_guarded:
            raise ValueError("Guarded source migration requires audited maintenance custody")
        migrated = {
            "learning_sessions": 0,
            "concepts": 0,
            "user_progress": 0,
            "cocoding_context": 0,
            "feedback": 0,
            "conflicts": 0,
            "skipped": 0,
        }

        def legacy_rows(name: str):
            try:
                raw = self.client.get_or_create_collection(
                    name=f"jeeves_{name}",
                    metadata={"description": f"legacy Jeeves {name}"},
                ).get()
            except Exception:
                return ()
            ids = raw.get("ids") or []
            docs = raw.get("documents") or []
            metas = raw.get("metadatas") or []
            return tuple(
                (
                    str(ids[i]),
                    str(docs[i]) if i < len(docs) and docs[i] is not None else "",
                    dict(metas[i] or {}) if i < len(metas) else {},
                )
                for i in range(len(ids))
            )

        for record_id, document, meta in legacy_rows("learning_sessions"):
            try:
                self.state.put_learning_session(
                    session_id=record_id,
                    user_id=str(meta.get("user_id") or "unknown"),
                    topic=str(meta.get("topic") or "general"),
                    content=document,
                    duration_minutes=int(meta.get("duration_minutes") or 0),
                    mastery_delta=float(meta.get("mastery_delta") or 0.0),
                    timestamp=str(meta.get("timestamp") or self._utc_now()),
                    metadata={"migrated_from": "chroma"},
                )
                migrated["learning_sessions"] += 1
            except RAGStateConflict:
                migrated["conflicts"] += 1
            except Exception:
                migrated["skipped"] += 1

        for record_id, document, meta in legacy_rows("concepts"):
            try:
                name = str(meta.get("name") or "").strip()
                domain = str(meta.get("domain") or "").strip()
                if not name or not domain:
                    migrated["skipped"] += 1
                    continue
                explanation = document
                marker = "\n\nExamples:\n"
                if document.startswith(name + "\n\n"):
                    explanation = document[len(name) + 2 :]
                if marker in explanation:
                    explanation = explanation.split(marker, 1)[0]
                self.state.put_concept(
                    concept_id=record_id,
                    name=name,
                    explanation=explanation or name,
                    examples=list(meta.get("examples") or []),
                    domain=domain,
                    difficulty=float(meta.get("difficulty", 0.5)),
                    timestamp=str(meta.get("timestamp") or self._utc_now()),
                )
                migrated["concepts"] += 1
            except RAGStateConflict:
                migrated["conflicts"] += 1
            except Exception:
                migrated["skipped"] += 1

        for _, document, meta in legacy_rows("user_progress"):
            try:
                payload = json.loads(document) if document.startswith("{") else {}
                user_id = str(meta.get("user_id") or "")
                domain = str(meta.get("domain") or "")
                if not user_id or not domain:
                    migrated["skipped"] += 1
                    continue
                self.state.upsert_user_progress(
                    user_id=user_id,
                    domain=domain,
                    mastery_level=float(
                        payload.get("mastery_level", meta.get("mastery_level", 0.0))
                    ),
                    concepts_learned=list(payload.get("concepts_learned") or []),
                    total_hours=float(
                        payload.get("total_hours", meta.get("total_hours", 0.0))
                    ),
                    updated_at=str(meta.get("updated_at") or self._utc_now()),
                )
                migrated["user_progress"] += 1
            except Exception:
                migrated["skipped"] += 1

        for _ in legacy_rows("cocoding_context"):
            # A retrieval projection cannot attest a legacy record's tenant.
            # Private co-coding state requires an independently scoped write.
            migrated["skipped"] += 1

        for record_id, document, meta in legacy_rows("feedback"):
            try:
                user_id = str(meta.get("user_id") or "")
                feedback_type = str(meta.get("feedback_type") or "general")
                if not user_id:
                    migrated["skipped"] += 1
                    continue
                self.state.put_feedback(
                    feedback_id=record_id,
                    user_id=user_id,
                    feedback_type=feedback_type,
                    content=document,
                    rating=meta.get("rating"),
                    context={"migrated_from": "chroma"},
                    timestamp=str(meta.get("timestamp") or self._utc_now()),
                )
                migrated["feedback"] += 1
            except RAGStateConflict:
                migrated["conflicts"] += 1
            except Exception:
                migrated["skipped"] += 1

        return migrated

    @_current_guarded_mode
    def rebuild_projections_from_mongo(self) -> Dict[str, int]:
        """Rebuild all user-owned semantic projections from canonical Mongo."""
        inventory = self.state.projection_inventory()
        rebuilt = {
            "learning_sessions": 0,
            "concepts": 0,
            "cocoding_context": 0,
            "feedback": 0,
            "failed": 0,
        }

        for row in inventory["learning_sessions"]:
            ok = self._project_add(
                "learning_sessions",
                document=row["content"],
                metadata={
                    "session_id": row["session_id"],
                    "user_id": row["user_id"],
                    "topic": row["topic"],
                    "duration_minutes": row["duration_minutes"],
                    "mastery_delta": row["mastery_delta"],
                    "timestamp": row["timestamp"],
                    "authority": "mongo",
                },
                record_id=row["session_id"],
            )
            rebuilt["learning_sessions" if ok else "failed"] += 1

        for row in inventory["concepts"]:
            ok = self._project_add(
                "concepts",
                document=self._canonical_concept_content(row),
                metadata={
                    "concept_id": row["concept_id"],
                    "name": row["name"],
                    "domain": row["domain"],
                    "difficulty": row["difficulty"],
                    "example_count": len(row.get("examples") or []),
                    "timestamp": row["timestamp"],
                    "authority": "mongo",
                },
                record_id=row["concept_id"],
            )
            rebuilt["concepts" if ok else "failed"] += 1

        for row in inventory["cocoding_context"]:
            if not row.get("tenant_id") or not row.get("user_id"):
                continue
            ok = self._project_context(row)
            rebuilt["cocoding_context" if ok else "failed"] += 1

        for row in inventory["feedback"]:
            ok = self._project_add(
                "feedback",
                document=row["content"],
                metadata={
                    "feedback_id": row["feedback_id"],
                    "user_id": row["user_id"],
                    "feedback_type": row["feedback_type"],
                    "rating": row.get("rating"),
                    "timestamp": row["timestamp"],
                    "authority": "mongo",
                },
                record_id=row["feedback_id"],
            )
            rebuilt["feedback" if ok else "failed"] += 1

        return rebuilt

    @_current_guarded_mode
    def get_stats(self) -> Dict[str, Any]:
        """Expose canonical authority and rebuildable projection statistics."""
        projection_counts: Dict[str, int] = {}
        total_projection_documents = 0
        for name in self.PROJECTION_COLLECTIONS:
            try:
                count = int(self._get_collection(name).count())
            except Exception:
                count = -1
            projection_counts[name] = count
            if count > 0:
                total_projection_documents += count

        authority_counts = self.state.stats()
        ready = True
        if self._full_guarded:
            try:
                from skeleton.memory.rag import CHROMA_SERVER_VERSION
                pulse = self.client.heartbeat()
                observed = self._embedding_provider.health()
                ready = (type(pulse) is int and pulse > 0 and self.client.get_version() == CHROMA_SERVER_VERSION
                         and all(count >= 0 for count in projection_counts.values())
                         and observed.get("loaded") is True
                         and observed.get("identity") == self._embedding_identity)
            except Exception:
                ready = False
        return {
            "status": "healthy" if ready else "unavailable",
            "full_guarded": self._full_guarded,
            "authority": {
                "store": "mongo",
                "collections": authority_counts,
                "total_records": sum(authority_counts.values()),
            },
            "projection": {
                "store": "chroma",
                "rebuildable": True,
                "collections": projection_counts,
                "total_documents": total_projection_documents,
                "write_failures": self._projection_failures,
                **({"transport": "http", "fallback": False,
                    "embedding_identity": dict(self._embedding_identity),
                    "deployment_qualified": False} if self._full_guarded else {}),
            },
            "collections": projection_counts,
            "total_documents": total_projection_documents,
        }


# =============================================================================
# Global Instance
# =============================================================================

# Importing trusted bootstrap declarations must not first create an embedded
# client or a mock. Production callers resolve this owner through the getter.
rag_service = None


def install_full_guarded_rag(*, embedding_provider, state_repository=None,
                             source_resolver=None, chroma_client=None,
                             chroma_host="chroma", chroma_port=8000, chroma_ssl=False):
    """Trusted lifespan installation; subsequent constructors cannot downgrade.

    This Python-only owner operation is not an HTTP/metadata/environment flag.
    The caller must also replace any pre-bootstrap consumer-held service alias.
    A failed preparation leaves the existing configuration untouched.
    """
    global _trusted_full_configuration, rag_service
    if _trusted_full_configuration is not None:
        raise ValueError("Full guarded retrieval already installed; restart to reconfigure")
    require_full_guarded_rag()
    # A contender must never borrow and later close the winning pool. Keep
    # ownership local until both health admission and publication succeed.
    owned = chroma_client is None
    if owned:
        from skeleton.memory.rag import create_chroma_http_client
        chroma_client = create_chroma_http_client(host=chroma_host, port=chroma_port, ssl=chroma_ssl)
    try:
        candidate = RAGService(full_guarded=True, embedding_provider=embedding_provider,
                               state_repository=state_repository, source_resolver=source_resolver,
                               chroma_client=chroma_client)
        if candidate.get_stats()["status"] != "healthy":
            raise ValueError("Full guarded retrieval dependencies were not observed")
        with _service_lock:
            if _trusted_full_configuration is not None:
                raise ValueError("Full guarded retrieval already installed; restart to reconfigure")
            _trusted_full_configuration = {"embedding_provider": embedding_provider,
                                           "state_repository": candidate.state,
                                           "source_resolver": candidate._source_resolver,
                                           "chroma_client": candidate.client,
                                           "owned": owned, "retired": False}
            rag_service = candidate
        return candidate
    except BaseException:
        if owned:
            chroma_client.close()
        raise


def retire_full_guarded_rag(installed):
    """Drain only the installed lifetime's pool. Reconfiguration requires restart."""
    with _service_lock:
        configured = _trusted_full_configuration
        if configured is None or installed is not rag_service or configured["retired"]:
            return
        configured["retired"] = True
    if configured["owned"]:
        configured["chroma_client"].close()


def get_rag_service():
    """Resolve the currently trusted service instead of caching an old alias."""
    global rag_service
    with _service_lock:
        _check_retrieval_lifetime()
        if _full_guarded_required and _trusted_full_configuration is None:
            from skeleton.memory.local_embeddings import LocalEmbeddingUnavailable
            raise LocalEmbeddingUnavailable("Full guarded retrieval is still preparing")
        if rag_service is None:
            candidate = RAGService()
            # A concurrent trusted latch must never publish a legacy owner.
            if _full_guarded_required and _trusted_full_configuration is None:
                from skeleton.memory.local_embeddings import LocalEmbeddingUnavailable
                raise LocalEmbeddingUnavailable("Full guarded retrieval is still preparing")
            rag_service = candidate
        return rag_service


# =============================================================================
# Convenience Functions
# =============================================================================

def store_memory(memory_type: str, content: str, metadata: Optional[Dict] = None) -> str:
    """Store a supported memory type without allowing projection-only authority.

    User-owned memory types must commit to their Mongo authority first. Unknown
    types fail closed rather than falling back to a Chroma-only write.
    """
    kind = str(memory_type).strip()
    if not kind:
        raise ValueError("memory_type is required")
    details = dict(metadata or {})

    if kind == "learning_session":
        user_id = str(details.get("user_id") or "").strip()
        if not user_id:
            raise ValueError("learning_session memory requires user_id")
        return get_rag_service().store_learning_session(
            user_id=user_id,
            topic=str(details.get("topic") or "general"),
            content=content,
            duration_minutes=int(details.get("duration_minutes") or 0),
            mastery_delta=float(details.get("mastery_delta") or 0.0),
            metadata=details.get("metadata"),
        )
    if kind == "concept":
        # Concepts are content/catalog retrieval material, not canonical
        # user-memory authority. Keep this explicit instead of treating an
        # arbitrary unknown memory type as a projection-backed concept.
        return get_rag_service().store_concept(
            concept_id=str(
                details.get("concept_id")
                or hashlib.sha256(content.encode()).hexdigest()[:8]
            ),
            name=str(details.get("name") or "Unnamed Concept"),
            explanation=content,
            examples=list(details.get("examples") or []),
            domain=str(details.get("domain") or "general"),
            difficulty=float(details.get("difficulty", 0.5)),
        )
    if kind == "feedback":
        user_id = str(details.get("user_id") or "").strip()
        if not user_id:
            raise ValueError("feedback memory requires user_id")
        return get_rag_service().store_feedback(
            user_id=user_id,
            feedback_type=str(details.get("feedback_type") or "general"),
            content=content,
            rating=details.get("rating"),
            context=details.get("context"),
        )

    raise ValueError(
        f"unsupported memory_type {kind!r}; projection-only generic memory writes are forbidden"
    )


def search_memory(query: str, memory_type: Optional[str] = None, limit: int = 5) -> List[Dict]:
    """Search memories."""
    if memory_type == "concept":
        return get_rag_service().search_concepts(query, limit=limit)
    else:
        # Generic search across learning sessions
        return get_rag_service().get_user_sessions(
            user_id="*",  # All users
            limit=limit
        )


def get_rag_stats() -> Dict[str, Any]:
    """Get RAG service statistics."""
    return get_rag_service().get_stats()
