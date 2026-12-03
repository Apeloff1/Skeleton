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
"""
from __future__ import annotations

import asyncio
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from routes.gameforge_auth import require_authenticated_identity

from services import cag, mag

# ── Boot: prime fillers + start the preemptive warmer ────────────────────────
# This runs when the route registry imports this module at app startup.
# Idempotent: re-imports are no-ops. Failure is non-fatal — memory is an
# optimization, never a boot blocker.
try:
    mag.prime()
except Exception:
    pass

router = APIRouter(prefix="/api/memory-engine", tags=["memory-engine"], dependencies=[Depends(require_authenticated_identity)])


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
