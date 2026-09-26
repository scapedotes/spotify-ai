"""Insight routes: mood journey, sessions, drift and semantic vibe search.

These read the analyses in :mod:`spotify_ai.services.insight_service` — all of
them computed from stored plays, none of them narrated by an LLM (vibe search is
the one exception, and only because a free-text query has to be embedded into
the vibe space before it can be searched).
"""

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.db.session import get_db, sync_session_factory
from spotify_ai.services.insight_service import SESSION_GAP_MINUTES, InsightService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/insights", tags=["insights"])


@router.get("/mood-journey", summary="Month-by-month mood mix")
async def mood_journey(
    months: int = Query(18, ge=1, le=120),
) -> dict[str, Any]:
    """Return the per-month valence/energy mix, oldest first."""

    def _run() -> list[dict[str, Any]]:
        with sync_session_factory() as db:
            return InsightService.mood_journey(db, months=months)

    journey = await asyncio.to_thread(_run)
    return {"status": "ok", "months": months, "journey": journey}


@router.get("/sessions", summary="Listening sessions and their openers")
async def sessions(
    days: int = Query(90, ge=1, le=3650),
    gap_minutes: int = Query(SESSION_GAP_MINUTES, ge=5, le=240),
) -> dict[str, Any]:
    """Return session analytics: counts, averages, longest and busiest hour."""

    def _run() -> dict[str, Any]:
        with sync_session_factory() as db:
            return InsightService.sessions(db, days=days, gap_minutes=gap_minutes)

    return {"status": "ok", **await asyncio.to_thread(_run)}


@router.get("/drift", summary="Taste drift series")
async def drift(limit: int = Query(24, ge=1, le=120)) -> dict[str, Any]:
    """Return the stored drift series with the periods behind the moves."""

    def _run() -> dict[str, Any]:
        with sync_session_factory() as db:
            return InsightService.drift_series(db, limit=limit)

    return {"status": "ok", **await asyncio.to_thread(_run)}


@router.get("/vibe-search", summary="Search the semantic vibe space")
async def vibe_search(
    q: str = Query(..., min_length=2, max_length=200),
    limit: int = Query(10, ge=1, le=50),
    min_similarity: float = Query(0.0, ge=0.0, le=1.0),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Find tracks whose vibe matches free text such as "rainy night drive"."""
    try:
        return await InsightService.vibe_search(
            db, q, limit=limit, min_similarity=min_similarity
        )
    except Exception as exc:  # noqa: BLE001 — report, do not 500 the page
        logger.exception("Vibe search failed")
        return {"query": q, "status": "error", "items": [], "detail": str(exc)[:200]}
