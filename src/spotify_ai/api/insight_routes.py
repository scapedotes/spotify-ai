"""Insight routes: mood journey, sessions, drift and semantic vibe search.

These read the analyses in :mod:`spotify_ai.services.insight_service` — all of
them computed from stored plays, none of them narrated by an LLM (vibe search is
the one exception, and only because a free-text query has to be embedded into
the vibe space before it can be searched).

``/sessions`` answers "how do I listen" and ``/session`` opens one of the
sessions it counted: the plays of that sitting, in order, with whatever was
played more than once inside it (roadmap C-10).
"""

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.analytics.cursor import InvalidCursor, decode_session_address
from spotify_ai.db.session import get_db, sync_session_factory
from spotify_ai.services.insight_service import (
    SESSION_GAP_CEILING,
    SESSION_GAP_FLOOR,
    InsightService,
    configured_gap_minutes,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/insights", tags=["insights"])

#: The range a caller may ask for is the definition's own
#: (:data:`spotify_ai.services.insight_service.SESSION_GAP_FLOOR` upward), reused
#: rather than restated here so the page and the API cannot validate differently.
GAP_MINUTES_FLOOR = SESSION_GAP_FLOOR
GAP_MINUTES_CEILING = SESSION_GAP_CEILING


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
    gap_minutes: int = Query(
        configured_gap_minutes(), ge=GAP_MINUTES_FLOOR, le=GAP_MINUTES_CEILING
    ),
) -> dict[str, Any]:
    """Return session analytics: counts, averages, longest and busiest hour.

    ``gap_minutes`` defaults to the deployment's threshold
    (``LISTENING_SESSION_GAP_MINUTES``, 30 by default) and can be overridden per
    request.  Each entry in ``longest_sessions`` carries the ``started_at`` that
    addresses it on ``/api/insights/session`` and on the detail page.
    """

    def _run() -> dict[str, Any]:
        with sync_session_factory() as db:
            return InsightService.sessions(db, days=days, gap_minutes=gap_minutes)

    return {"status": "ok", **await asyncio.to_thread(_run)}


@router.get("/session", summary="One session's plays, in order")
async def session_detail(
    session: str = Query(
        ...,
        description=(
            "The session's address, as /api/insights/sessions hands it out "
            "(an opaque token for its start instant)"
        ),
    ),
    days: int = Query(90, ge=1, le=3650),
    gap_minutes: int = Query(
        configured_gap_minutes(), ge=GAP_MINUTES_FLOOR, le=GAP_MINUTES_CEILING
    ),
) -> Any:
    """Return one listening session: its plays in order, and its repeats.

    The session is named by ``session`` — the address its own start instant is
    handed out as, minted by
    :func:`spotify_ai.analytics.cursor.encode_session_address` — and re-derived
    here over the same ``days`` window and ``gap_minutes`` threshold.  A window
    or gap that no longer produces that session is answered **404** with
    ``{"status": "not_found"}`` rather than with another session's tracks: a
    stale link says so.  An address this app never minted is a **422**: that is
    a caller error, not a session that went away.
    """
    try:
        started_at = decode_session_address(session)
    except InvalidCursor as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if started_at is None:
        raise HTTPException(status_code=422, detail="an empty address names nothing")

    def _run() -> dict[str, Any] | None:
        with sync_session_factory() as db:
            return InsightService.session_detail(
                db, started_at, days=days, gap_minutes=gap_minutes
            )

    detail = await asyncio.to_thread(_run)
    if detail is None:
        return JSONResponse(
            status_code=404,
            content={
                "status": "not_found",
                "session": session,
                "days": days,
                "gap_minutes": gap_minutes,
            },
        )
    return {"status": "ok", **detail}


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
