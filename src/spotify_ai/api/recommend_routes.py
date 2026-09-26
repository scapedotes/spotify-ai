"""Taste-ranked recommendation routes.

``GET /api/recommend/for-you`` is the read side of the learning loop: picks come
from the stored taste profile, every pick carries its explanation, and the
response reports what the listener's own feedback did to the ranking.  The write
side (``POST /api/recommend/feedback``) lives in ``ui_routes`` and returns the
same loop accounting via :class:`~spotify_ai.services.recommend_service.RecommendService`.
"""

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, Query

from spotify_ai.db.session import sync_session_factory
from spotify_ai.services.recommend_service import RecommendService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/recommend", tags=["recommend"])


@router.get("/for-you", summary="Taste-ranked picks with explanations")
async def for_you(
    limit: int = Query(12, ge=1, le=50),
    exclude_recent_days: int = Query(30, ge=0, le=3650),
    narrate: bool = Query(
        False, description="Add a one-paragraph LLM summary on the background rail"
    ),
) -> dict[str, Any]:
    """Return the tracks closest to the learned profile, with the reason for each.

    Ranking is deterministic and applies explicit feedback immediately, so a
    dislike recorded seconds ago already demotes that artist here.  Narration is
    opt-in because the picks do not depend on an LLM.
    """

    def _run() -> dict[str, Any]:
        with sync_session_factory() as db:
            return RecommendService.for_you(
                db, limit=limit, exclude_recent_days=exclude_recent_days
            )

    payload = await asyncio.to_thread(_run)
    if narrate and payload.get("items"):
        payload["narration"] = await asyncio.to_thread(
            RecommendService.narrate, payload
        )
    return payload


@router.get("/loop-state", summary="How feedback currently bends the ranking")
async def loop_state() -> dict[str, Any]:
    """Return the feedback state the ranker is applying (counts and ids)."""
    return await asyncio.to_thread(_loop_state)


def _loop_state() -> dict[str, Any]:
    with sync_session_factory() as db:
        return RecommendService.loop_state(db)
