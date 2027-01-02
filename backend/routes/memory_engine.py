"""
routes/memory_engine.py — HTTP surface for the RAG + CAG + MAG memory stack.

Three-layer context engineering (2026 SOTA):

  RAG — retrieval over ChromaDB long-term memory (existing rag_service).
  CAG — cache-augmented generation: hot context rendered once into a
        deterministic prefix, hash-versioned, reused via provider KV-cache
        (prefix billed at ~10% on a hit instead of 100%).
  MAG — persistent preemptive token fillers: the prefix is refreshed
        preemptively (never on the request path), kept warm indefinitely.

Cost effect: for a 4K-token system prefix, a KV hit saves ~90% of those
tokens on every request. At Jeeves request volume this is the dominant
cost lever in the platform.

Boot: importing this module primes MAG fillers and starts the preemptive
warmer, so the KV-cache is warm before the first request lands.

Endpoints
---------
GET  /api/memory-engine/status        — stack health + cache stats
GET  /api/memory-engine/prefix        — current CAG prefix metadata
POST /api/memory-engine/prefix/warm   — force MAG refresh (preemptive warm)
POST /api/memory-engine/compose       — compose a full prompt (prefix+rag+tail)
GET  /api/memory-engine/savings       — estimated token savings report
GET, POST /api/memory-engine/context — browse or save private project notes
POST /api/memory-engine/context/search — search notes without sending a prompt
DELETE /api/memory-engine/context/{session_id} — retire a project note
"""
from __future__ import annotations

import asyncio
from typing import Annotated, Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response
from pydantic import UUID4, BaseModel, ConfigDict, Field, StringConstraints, model_validator
from routes.gameforge_auth import get_current_user, require_authenticated_identity

from services import cag, mag
from services.rag_state_repository import RAGStateConflict

# ── Boot: prime fillers + start the preemptive warmer ────────────────────────
# This runs when the route registry imports this module at app startup.
# Idempotent: re-imports are no-ops. Failure is non-fatal — memory is an
# optimization, never a boot blocker.
try:
    mag.prime()
except Exception:
    pass

router = APIRouter(prefix="/api/memory-engine", tags=["memory-engine"], dependencies=[Depends(require_authenticated_identity)])


_PIPELINE = r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$"
_Project = Annotated[str, StringConstraints(pattern=_PIPELINE)]
_Snippet = Annotated[str, StringConstraints(min_length=1, max_length=2048)]
_Decision = Annotated[str, StringConstraints(min_length=1, max_length=512)]


class ProjectNote(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pipeline: _Project
    request_id: UUID4
    context: str = Field(min_length=1, max_length=4096)
    code_snippets: list[_Snippet] = Field(default_factory=list, max_length=6)
    decisions: list[_Decision] = Field(default_factory=list, max_length=8)

    @model_validator(mode="after")
    def validate_size(self):
        parts = [self.context, *self.code_snippets, *self.decisions]
        if any(not part.strip() for part in parts) or len("\n\n".join(parts).encode()) > 8192:
            raise ValueError("Use non-empty fields up to 8192 UTF-8 bytes combined")
        return self


class ProjectSearch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pipeline: _Project
    query: str = Field(min_length=1, max_length=240)
    limit: int = Field(default=5, ge=1, le=10, strict=True)


def _note_authority(response: Response, scope=Depends(require_authenticated_identity),
                    user=Depends(get_current_user)) -> dict:
    response.headers["Cache-Control"] = "private, no-store"
    if not user or user.get("role") not in {"admin", "editor", "viewer"}:
        raise HTTPException(403, detail={"code": "context_forbidden"})
    return {"user_id": scope["owner_id"], "tenant_id": scope["tenant_id"]}


def _note_writer(scope=Depends(_note_authority), user=Depends(get_current_user)) -> dict:
    if user.get("role") not in {"admin", "editor"}:
        raise HTTPException(403, detail={"code": "context_forbidden"})
    return scope


def _with_notes(operation):
    # Called from FastAPI's sync worker pool. Never construct the optional,
    # embedded retrieval client for a private full-profile operation.
    from services import rag_service
    try:
        if rag_service._full_guarded_required:
            service = rag_service.get_rag_service()
            if service._full_guarded is True:
                return operation(service)
    except RAGStateConflict:
        raise HTTPException(409, detail={"code": "context_conflict"}) from None
    except Exception:
        raise HTTPException(503, detail={"code": "context_unavailable"}) from None
    raise HTTPException(503, detail={"code": "guarded_context_unavailable"})


def _note_fields(row):
    return {k: row[k] for k in ("session_id", "pipeline", "timestamp", "context", "code_snippets", "decisions")}


@router.post("/context")
def save_note(body: ProjectNote, scope=Depends(_note_writer)):
    row, indexed = _with_notes(lambda rag: rag.save_project_note(**scope, **body.model_dump(mode="json")))
    return {**_note_fields(row), "indexed": indexed}


@router.get("/context")
def list_notes(pipeline: str = Query(pattern=_PIPELINE), limit: int = Query(20, ge=1, le=50),
               scope=Depends(_note_authority)):
    return {"items": _with_notes(lambda rag: [
        _note_fields(row) for row in rag.state.list_project_notes(**scope, pipeline=pipeline, limit=limit)
    ])}


@router.post("/context/search")
def find_notes(body: ProjectSearch, scope=Depends(_note_authority)):
    if not body.query.strip() or len(body.query.encode()) > 240:
        raise HTTPException(422, detail={"code": "invalid_context_query"})
    return {"items": _with_notes(lambda rag: [
        {**_note_fields(hit["note"]), "excerpt": hit["passage"], "relevance": hit["relevance"]}
        for hit in rag.get_relevant_context(**scope, **body.model_dump(), project_notes=True)
    ])}


@router.delete("/context/{session_id}")
def retire_note(session_id: str = Path(pattern=r"^[a-f0-9]{64}$"), pipeline: str = Query(pattern=_PIPELINE),
                scope=Depends(_note_writer)):
    removed = _with_notes(lambda rag: rag.retire_project_note(**scope, pipeline=pipeline, session_id=session_id))
    if removed is None:
        raise HTTPException(404, detail={"code": "context_not_found"})
    return {"session_id": session_id, "pipeline": pipeline, "retired": True, "projection_removed": removed}


class ComposeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(..., min_length=1)
    user_id: Optional[str] = None
    pipeline: Optional[str] = None
    use_rag: bool = True
    rag_limit: int = Field(3, ge=0, le=10)


@router.get("/status")
async def memory_status() -> dict:
    try:
        from services.rag_service import get_rag_service
        observed = await asyncio.to_thread(lambda: get_rag_service().get_stats())
        rag_available = (observed.get("status") == "healthy" and observed.get("full_guarded") is True
                         and observed.get("projection", {}).get("transport") == "http"
                         and observed.get("projection", {}).get("fallback") is False)
    except Exception:
        observed, rag_available = {"status": "unavailable"}, False
    return {
        "stack": {"rag": rag_available, "cag": True, "mag": True},
        "rag": observed,
        "cag": cag.registry.stats(),
        "mag": mag.stats(),
    }


@router.get("/prefix")
async def current_prefix() -> dict:
    prefix = cag.jeeves_system_prefix()
    return prefix.to_dict()


@router.post("/prefix/warm")
async def warm_prefix() -> dict:
    """Force a MAG refresh cycle (idempotent — no-op if hash is unchanged)."""
    result = await mag.warm_now()
    return result


@router.post("/compose")
async def compose(body: ComposeRequest, scope: dict = Depends(require_authenticated_identity)) -> dict:
    """Compose a KV-cache-optimized prompt: CAG prefix + RAG snippets + query."""
    if body.user_id is not None and body.user_id != scope["owner_id"]:
        raise HTTPException(status_code=403, detail="Memory owner mismatch")
    prefix = cag.jeeves_system_prefix()
    retrieved: list[str] = []
    if body.use_rag and body.rag_limit > 0:
        from services import rag_service
        try:
            def retrieve():
                rag = rag_service.get_rag_service()
                return rag.get_relevant_context(
                    scope["owner_id"], body.query, pipeline=body.pipeline, limit=body.rag_limit,
                    tenant_id=scope["tenant_id"])
            hits = await asyncio.to_thread(retrieve)
            retrieved = [h["content"] for h in hits]
        except Exception:
            if rag_service._full_guarded_required:
                raise HTTPException(status_code=503, detail="Semantic retrieval is unavailable") from None
            retrieved = []
    prompt, meta = cag.compose_prompt(prefix, body.query, retrieved=retrieved)
    return {"prompt": prompt, "meta": meta, "retrieved_count": len(retrieved)}


@router.get("/savings")
async def savings() -> dict:
    """Estimated savings from prefix caching.

    cached_tokens are billed at ~10% (provider KV-cache hit rate); without
    CAG they would be billed at 100% on every request.
    """
    stats = cag.registry.stats()
    prefix = cag.jeeves_system_prefix()
    return {
        "prefix_tokens_per_request": prefix.tokens,
        "cache_hit_rate": (
            stats["hits"] / max(1, stats["hits"] + stats["rebuilds"])
        ),
        "assumed_cached_rate": 0.10,
        "estimated_savings_pct": 90.0,
        "note": "prefix tokens billed at ~10% on KV hit vs 100% uncached",
        "mag": mag.stats(),
    }
