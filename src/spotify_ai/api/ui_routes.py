"""Phase 2 UI enhancement routes.

Provides:
- GET  /api/ui/oembed          — Spotify oEmbed proxy (album art)
- POST /api/feedback/track     — record like/dislike/skip for a track
- GET  /api/memory             — list stored RAG memories (paginated)
- DELETE /api/memory/{id}       — delete a memory entry
- POST /api/recommend/feedback  — record recommendation feedback
- GET  /api/ui/recommend/tracks — seed track suggestions
"""

import logging
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.db.models import ConversationMemory, Track
from spotify_ai.db.session import get_db

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["ui"])


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


class TrackFeedback(BaseModel):
    """Body for POST /api/feedback/track."""

    track_uri: str = Field(min_length=1, max_length=512)
    action: Literal["like", "dislike", "skip"]


class MemoryItem(BaseModel):
    """A single RAG memory entry."""

    id: int
    content: str
    category: str | None = None
    created_at: datetime | None = None
    sentiment_score: float | None = None
    mood_tag: str | None = None


class MemoryListResponse(BaseModel):
    """Paginated memory list response."""

    memories: list[MemoryItem]
    total: int


class FeedbackResponse(BaseModel):
    ok: bool
    message: str


class FeedbackRequest(BaseModel):
    """Body for POST /api/recommend/feedback."""

    track_uri: str = Field(..., min_length=1)
    session_id: str = "default"
    rating: int = Field(..., ge=0, le=1)
    seed_track_uri: str | None = Field(None)


class OembedResponse(BaseModel):
    """Response from the Spotify oEmbed proxy."""

    thumbnail_url: str | None = Field(None)
    title: str | None = Field(None)
    author_name: str | None = Field(None)
    html: str | None = Field(None)


# ---------------------------------------------------------------------------
# GET /api/ui/oembed — Spotify oEmbed proxy
# ---------------------------------------------------------------------------


@router.get("/ui/oembed", response_model=OembedResponse)
async def oembed_proxy(
    request: Request,
    url: str = Query(..., min_length=1, description="Spotify track URL or URI"),
) -> dict[str, Any]:
    """Proxy the Spotify oEmbed API to fetch album art."""
    if url.startswith("spotify:"):
        parts = url.split(":")
        if len(parts) == 3 and parts[1] == "track":
            url = f"https://open.spotify.com/track/{parts[2]}"
        else:
            raise HTTPException(status_code=400, detail=f"Invalid Spotify URI: {url}")

    import httpx2

    oembed_url = f"https://open.spotify.com/oembed?url={url}"
    try:
        async with httpx2.AsyncClient(timeout=10) as client:
            resp = await client.get(oembed_url)
            resp.raise_for_status()
            data = resp.json()
            return {
                "thumbnail_url": data.get("thumbnail_url"),
                "title": data.get("title"),
                "author_name": data.get("author_name"),
                "html": data.get("html"),
            }
    except Exception as exc:
        log.error("oEmbed proxy error for %s: %s", url, exc)
        return {"thumbnail_url": None, "title": None, "author_name": None, "html": None}


# ---------------------------------------------------------------------------
# POST /api/feedback/track
# ---------------------------------------------------------------------------


@router.post("/feedback/track", response_model=FeedbackResponse)
async def track_feedback(
    body: TrackFeedback, db: AsyncSession = Depends(get_db)
) -> FeedbackResponse:
    """Record a taste signal on a track and adjust its derived skip ratio.

    The signal itself is durable (``app_feedback``); ``historical_skip_ratio`` is
    kept as a cheap derived counter for the recommender's tolerance engine.
    """
    action_delta: dict[str, float] = {"like": -0.05, "dislike": 0.15, "skip": 0.08}
    delta = action_delta[body.action]

    result = await db.execute(select(Track).where(Track.spotify_uri == body.track_uri))
    track = result.scalar_one_or_none()
    if track is None:
        raise HTTPException(status_code=404, detail="Track not found")

    current: float = track.historical_skip_ratio or 0.0
    new_ratio = max(0.0, min(1.0, current + delta))
    track.historical_skip_ratio = new_ratio

    from spotify_ai.services.feedback_service import FeedbackService

    recorded = await FeedbackService.record(
        db,
        body.action,
        track_id=track.id,
        artist_id=track.artist_id,
        source="ui",
        context={"surface": "track_feedback", "skip_ratio_before": current},
    )

    log.info(
        "Feedback: %s on %s | skip_ratio %.3f -> %.3f | persisted=%s",
        body.action,
        body.track_uri,
        current,
        new_ratio,
        recorded["ok"],
    )
    return FeedbackResponse(
        ok=bool(recorded["ok"]),
        message=(
            f"{body.action} recorded (weight {recorded['weight']:+.2f}) — "
            f"skip_ratio updated to {new_ratio:.3f}"
        ),
    )


# ---------------------------------------------------------------------------
# GET /api/memory
# ---------------------------------------------------------------------------


@router.get("/memory", response_model=MemoryListResponse)
async def list_memories(
    db: AsyncSession = Depends(get_db),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    search: str | None = Query(default=None),
) -> MemoryListResponse:
    """Return conversation_memory rows, newest first."""
    base_q = select(ConversationMemory)
    if search:
        base_q = base_q.where(ConversationMemory.memory_text.ilike(f"%{search}%"))

    count_q = select(func.count()).select_from(base_q.subquery())
    total_result = await db.execute(count_q)
    total = total_result.scalar() or 0

    stmt = (
        base_q.order_by(ConversationMemory.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    result = await db.execute(stmt)
    rows = result.scalars().all()

    return MemoryListResponse(
        total=total,
        memories=[
            MemoryItem(
                id=r.id,
                content=r.memory_text,
                category=r.memory_type,
                created_at=r.created_at,
                sentiment_score=r.sentiment_score,
                mood_tag=r.mood_tag,
            )
            for r in rows
        ],
    )


# ---------------------------------------------------------------------------
# DELETE /api/memory/{memory_id}
# ---------------------------------------------------------------------------


@router.delete("/memory/{memory_id}", response_model=FeedbackResponse)
async def delete_memory(
    memory_id: int, db: AsyncSession = Depends(get_db)
) -> FeedbackResponse:
    """Remove a single memory from the pgvector store."""
    result = await db.execute(
        delete(ConversationMemory).where(ConversationMemory.id == memory_id)
    )
    if result.rowcount == 0:
        raise HTTPException(status_code=404, detail="Memory not found")
    return FeedbackResponse(ok=True, message=f"Memory {memory_id} deleted")


# ---------------------------------------------------------------------------
# POST /api/recommend/feedback
# ---------------------------------------------------------------------------


@router.post("/recommend/feedback")
async def recommend_feedback(
    body: FeedbackRequest, db: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    """Record like/dislike on a recommended track as a durable taste signal."""
    from spotify_ai.services.feedback_service import FeedbackService

    signal = "like" if body.rating else "dislike"
    recorded = await FeedbackService.record(
        db,
        signal,
        track_uri=body.track_uri,
        source="recommend",
        context={
            "session_id": body.session_id,
            "seed_track_uri": body.seed_track_uri,
            "rating": body.rating,
        },
    )
    log.info(
        "Recommendation feedback: %s rating=%d (seed=%s) persisted=%s",
        body.track_uri,
        body.rating,
        body.seed_track_uri or "none",
        recorded["ok"],
    )

    summary = await FeedbackService.summary(db, days=90)
    from spotify_ai.services.recommend_service import RecommendService

    effect = await RecommendService.feedback_effect(
        db, track_uri=body.track_uri, signal=signal
    )
    return {
        "status": "ok" if recorded["ok"] else "unmatched",
        "track_uri": body.track_uri,
        "signal": signal,
        "weight": recorded["weight"],
        "likes": summary["per_signal"].get("like", 0),
        "dislikes": summary["per_signal"].get("dislike", 0),
        "effect": effect,
    }


# ---------------------------------------------------------------------------
# GET /api/feedback/recent + /api/feedback/summary
# ---------------------------------------------------------------------------


@router.get("/feedback/recent", summary="Recent taste signals")
async def recent_feedback(
    db: AsyncSession = Depends(get_db),
    limit: int = Query(50, ge=1, le=200),
) -> list[dict[str, Any]]:
    """Return the newest stored taste signals."""
    from spotify_ai.services.feedback_service import FeedbackService

    return await FeedbackService.recent(db, limit=limit)


@router.get("/feedback/summary", summary="Taste-signal summary")
async def feedback_summary(
    db: AsyncSession = Depends(get_db),
    days: int = Query(90, ge=1, le=3650),
) -> dict[str, Any]:
    """Aggregate signals over a window: counts plus strongest tracks and artists."""
    from spotify_ai.services.feedback_service import FeedbackService

    return await FeedbackService.summary(db, days=days)


# ---------------------------------------------------------------------------
# GET /api/ui/recommend/tracks — seed track suggestions
# ---------------------------------------------------------------------------


@router.get("/ui/recommend/tracks")
async def seed_tracks(
    request: Request,
    query: str = Query("", min_length=0, max_length=200),
    limit: int = Query(20, ge=1, le=100),
) -> list[dict[str, Any]]:
    """Return seed track suggestions from the database."""
    from sqlalchemy import text
    from spotify_ai.db.session import async_session_factory

    if query:
        sql = """
            SELECT t.spotify_uri, t.name AS track_name, a.name AS artist_name,
                   al.name AS album_name,
                   (SELECT COUNT(*) FROM listening_history lh WHERE lh.track_id = t.id) AS play_count
            FROM tracks t
            JOIN artists a ON a.id = t.artist_id
            LEFT JOIN albums al ON al.id = t.album_id
            WHERE t.name ILIKE :pattern
            ORDER BY play_count DESC
            LIMIT :limit
        """
        params: dict[str, Any] = {"pattern": f"%{query}%", "limit": limit}
    else:
        sql = """
            SELECT t.spotify_uri, t.name AS track_name, a.name AS artist_name,
                   al.name AS album_name,
                   COUNT(lh.id) AS play_count
            FROM tracks t
            JOIN artists a ON a.id = t.artist_id
            LEFT JOIN albums al ON al.id = t.album_id
            LEFT JOIN listening_history lh ON lh.track_id = t.id
            GROUP BY t.spotify_uri, t.name, a.name, al.name
            ORDER BY play_count DESC
            LIMIT :limit
        """
        params = {"limit": limit}

    async with async_session_factory() as session:
        result = await session.execute(text(sql), params)
        columns = list(result.keys())
        return [dict(zip(columns, row, strict=False)) for row in result.fetchall()]
