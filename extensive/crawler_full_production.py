"""Read an approved Dragon passage from an existing local application session.

Callers of the original URL-only helper now need a signed-in session token and
an approved candidate ID from the Dragon review inbox. Await the result on the
backend event loop. New captures still use the regular Dragon pilot, its rights
acknowledgement and its worker limits. This helper never dispatches a request
to the supplied URL or stores another copy of the passage.
"""
from __future__ import annotations

import asyncio
import re
from typing import Any, Awaitable


class ExtensiveCrawler:
    """Compatibility entry point for a single, independently rechecked passage."""

    def crawl(
        self,
        url: str,
        depth: int = 1,
        *,
        token: str | None = None,
        candidate_id: str | None = None,
    ) -> Awaitable[dict[str, Any]]:
        # Reject old URL-only calls immediately, even from synchronous clients.
        # Depth is a caller ceiling. Resolving one stored passage follows zero links.
        if type(depth) is not int or not 0 <= depth <= 2:
            raise ValueError("depth must be an integer between zero and two")
        if not isinstance(url, str) or not url.startswith("https://") or len(url) > 2048:
            raise ValueError("the exact reviewed HTTPS URL is required")
        if not isinstance(token, str) or not token:
            raise PermissionError("sign in to the existing Dragon account")
        if not isinstance(candidate_id, str) or not re.fullmatch(r"[0-9a-f]{64}", candidate_id):
            raise ValueError("select a candidate in the Dragon review inbox")
        return self._reviewed_passage(url, token, candidate_id)

    @staticmethod
    async def _reviewed_passage(url: str, token: str, candidate_id: str) -> dict[str, Any]:
        # Resolve the same principal as the Academy route on every call. Neither
        # an owner name nor a caller-provided tenant can substitute for a token.
        from core.dragon_crawler import authenticated_scope
        from core.dragon_runtime import get_candidate
        from routes.gameforge_auth import get_current_user

        scope = authenticated_scope(await asyncio.to_thread(get_current_user, token))
        current = (await get_candidate(scope, candidate_id))["candidate"]
        review = current.get("review") or {}
        if (
            current.get("state") != "approved"
            or review.get("decision") != "approve_design_reference"
            or review.get("training_allowed") is not False
            or current.get("current_source_usable") is not True
            or current.get("current_source_error") is not None
            or current.get("source_url") != url
        ):
            raise PermissionError("this URL needs a current approved Dragon reference")
        return {
            "ok": True,
            "entry": {
                "status": "reviewed_reference",
                "url": current["source_url"],
                "candidate_id": current["candidate_id"],
                "review_id": review["review_id"],
                "source_ref": current["source_ref"],
                "revision_digest": current["knowledge"]["revision_digest"],
                "statement": current["statement"],
                "exact_quote": current["exact_quote"],
                "start": current["start"],
                "end": current["end"],
                "valid_until": current["valid_until"],
            },
            "network_executed": False,
            "training_allowed": False,
            "truth_verified": False,
        }
