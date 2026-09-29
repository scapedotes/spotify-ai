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
from pydantic import BaseModel, Field

from spotify_ai.db.session import sync_session_factory
from spotify_ai.services.recommend_service import RecommendService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/recommend", tags=["recommend"])


class DismissRequest(BaseModel):
    """Body for POST /api/recommend/dismiss — "don't show me again"."""

    track_uri: str = Field(..., min_length=1)
    #: The live session whose list drops the track immediately; the durable
    #: ``app_feedback`` row is what covers every later one.
    session_id: str = Field("for-you", max_length=64)


@router.get("/for-you", summary="Taste-ranked picks with explanations")
async def for_you(
    limit: int = Query(12, ge=1, le=50),
    exclude_recent_days: int = Query(30, ge=0, le=3650),
    narrate: bool = Query(
        False, description="Add a one-paragraph LLM summary on the background rail"
    ),
    novelty: float | None = Query(
        None,
        ge=0.0,
        le=1.0,
        description="E-8 control: 0 = your own library, 1 = all new ground",
    ),
    diversity: float | None = Query(
        None,
        ge=0.0,
        le=1.0,
        description="E-8 control: 0 = score order, 1 = one track per artist",
    ),
    session_id: str = Query(
        "for-you",
        max_length=64,
        description="E-8: the session whose don't-show-me-again ledger applies",
    ),
) -> dict[str, Any]:
    """Return the tracks closest to the learned profile, with the reason for each.

    Ranking is deterministic and applies explicit feedback immediately, so a
    dislike recorded seconds ago already demotes that artist here.  Narration is
    opt-in because the picks do not depend on an LLM.  The two control parameters
    move the set, not just its order: *novelty* moves the fresh/familiar split and
    *diversity* moves the per-artist cap, and both resolved numbers come back in
    ``controls``.
    """

    def _run() -> dict[str, Any]:
        with sync_session_factory() as db:
            return RecommendService.for_you(
                db,
                limit=limit,
                exclude_recent_days=exclude_recent_days,
                novelty=novelty,
                diversity=diversity,
                session_id=session_id,
            )

    payload = await asyncio.to_thread(_run)
    if narrate and payload.get("items"):
        payload["narration"] = await asyncio.to_thread(
            RecommendService.narrate, payload
        )
    return payload


@router.post("/dismiss", summary="Don't show me again")
async def dismiss(body: DismissRequest) -> dict[str, Any]:
    """Hide one track from this session's list and from every later ranking.

    The write is a durable ``app_feedback`` row carrying the ``dont_show`` signal,
    which the taste engine excludes without a date window; the running process
    also records the id in the session's ledger so the list on screen drops it
    before the refetch.
    """

    def _run() -> dict[str, Any]:
        with sync_session_factory() as db:
            return RecommendService.dismiss(
                db, track_uri=body.track_uri, session_id=body.session_id
            )

    result = await asyncio.to_thread(_run)
    logger.info(
        "Dismiss %s in session %s -> %s",
        body.track_uri,
        body.session_id,
        result.get("status"),
    )
    return result


@router.get("/loop-state", summary="How feedback currently bends the ranking")
async def loop_state() -> dict[str, Any]:
    """Return the feedback state the ranker is applying (counts and ids)."""
    return await asyncio.to_thread(_loop_state)


def _loop_state() -> dict[str, Any]:
    with sync_session_factory() as db:
        return RecommendService.loop_state(db)
