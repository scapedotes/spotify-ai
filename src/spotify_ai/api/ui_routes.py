"""Phase 2 UI enhancement routes.

Provides:
- GET  /api/ui/oembed          — Spotify oEmbed proxy (album art)
- POST /api/feedback/track     — record like/dislike/skip for a track
- GET  /api/memory             — list stored RAG memories (paginated, filterable)
- PATCH/POST/DELETE /api/memory/{id} — edit, retire, restore or delete one entry
- POST /api/recommend/feedback  — record recommendation feedback
- GET  /api/ui/recommend/tracks — seed track suggestions
"""

import asyncio
import logging
import os
import uuid
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import String, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.ai.memory import lifecycle as memory_lifecycle
from spotify_ai.ai.memory.provenance import MEMORY_SIGNAL
from spotify_ai.api.degrade_policy import degrade
from spotify_ai.db.models import AppFeedback, ConversationMemory, Track
from spotify_ai.db.session import get_db

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["ui"])

#: The per-type filter's vocabulary lives with the memory subsystem; re-exported
#: here so callers of this route module keep the name they had (F-11).
MEMORY_TYPES = memory_lifecycle.MEMORY_TYPES


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


class TrackFeedback(BaseModel):
    """Body for POST /api/feedback/track."""

    track_uri: str = Field(min_length=1, max_length=512)
    action: Literal["like", "dislike", "skip"]


class MemoryItem(BaseModel):
    """A single RAG memory entry, with the provenance the browser shows."""

    id: int
    content: str
    category: str | None = None
    created_at: datetime | None = None
    sentiment_score: float | None = None
    mood_tag: str | None = None
    #: Which conversation the memory was extracted from — its provenance.
    session_id: str | None = None
    #: When recall last injected it: a memory that is never reused is visible.
    last_recalled_at: datetime | None = None
    #: Retired memories stay stored (the journal still counts them) but are never
    #: recalled again until the owner restores them.
    retired: bool = False
    retired_at: datetime | None = None
    pinned: bool = False
    #: How much the write-back trusted this memory when it stored it, from F-9's
    #: provenance row (``app_feedback.weight``).  ``None`` means no provenance row:
    #: a memory written before F-9, which is why the browser's confidence filter
    #: treats unknown as *not* passing a threshold rather than as confident.
    confidence: float | None = None
    source_memory_ids: list[int] = Field(default_factory=list)
    topic: str | None = None


class SynthesizeRequest(BaseModel):
    """Body for POST /api/hindsight/synthesize."""

    session_id: str | None = None
    min_cluster_size: int = 2
    force: bool = False
    background: bool = False
    include_rebuild: bool = False


class SynthesizedMemoryItem(BaseModel):
    """One higher-level synthesized behavioral insight."""

    insight_id: int
    topic: str
    content: str
    source_memory_ids: list[int] = Field(default_factory=list)
    created_at: str


class SynthesizeResponse(BaseModel):
    """Response model for POST /api/hindsight/synthesize."""

    status: str = "success"
    job_id: str | None = None
    insights_created: int = 0
    synthesized_memories: list[SynthesizedMemoryItem] = Field(default_factory=list)


class MemoryUpdate(BaseModel):
    """Body for PATCH /api/memory/{id} — every owner-editable field is optional.

    Only the fields the request actually sends are written (``exclude_unset``), so
    clearing the mood is the explicit act of sending ``null``, not the accident of
    leaving a control out.
    """

    content: str | None = Field(default=None, min_length=1, max_length=8000)
    category: str | None = None
    sentiment_score: float | None = Field(default=None, ge=0.0, le=1.0)
    mood_tag: str | None = Field(default=None, max_length=32)


class MemoryListResponse(BaseModel):
    """Paginated memory list response."""

    memories: list[MemoryItem]
    total: int
    #: How many of ``total`` are retired; the page states it beside the total.
    retired: int = 0
    #: Full-table category counts across all matching rows (populated when include_stats=True).
    category_counts: dict[str, int] = Field(default_factory=dict)
    #: Full-table confidence distribution buckets (high/medium/low) when include_stats=True.
    confidence_buckets: dict[str, int] = Field(default_factory=dict)


#: The date windows the browser offers: ``(value, label, length)``.  One structure,
#: so the filter's arithmetic, the URL values and the labels cannot drift apart.
PERIOD_WINDOWS: tuple[tuple[str, str, timedelta | None], ...] = (
    ("all", "All time", None),
    ("today", "Today", timedelta(days=1)),
    ("7d", "7 days", timedelta(days=7)),
    ("30d", "30 days", timedelta(days=30)),
    ("365d", "A year", timedelta(days=365)),
)

#: The window lengths by value, for the one function that does arithmetic on them.
_PERIOD_LENGTHS: dict[str, timedelta | None] = {
    value: length for value, _, length in PERIOD_WINDOWS
}

#: The confidence thresholds the browser offers (F-10's "filter by confidence"):
#: ``(value, label)``, with ``None`` meaning no threshold.  The values live beside
#: the query parameter that enforces them, so the page and the API cannot disagree.
CONFIDENCE_OPTIONS: tuple[tuple[float | None, str], ...] = (
    (None, "Any"),
    (0.5, "0.5+"),
    (0.7, "0.7+"),
    (0.9, "0.9+"),
)


def _period_cutoff(period: str | None, *, now: datetime) -> datetime | None:
    """The instant a named window starts, or ``None`` for "all time".

    An unknown window is refused rather than ignored: a filter that silently
    widens to everything is indistinguishable from a broken one, and this endpoint
    is reached by links the owner types and edits.
    """
    if period is None or period == "all":
        return None
    if period not in _PERIOD_LENGTHS:
        allowed = ", ".join(sorted(_PERIOD_LENGTHS))
        raise HTTPException(
            status_code=400, detail=f"unknown period {period!r}; use one of: {allowed}"
        )
    window = _PERIOD_LENGTHS[period]
    return now - window if window is not None else None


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

    oembed_url = f"https://open.spotify.com/oembed?url={url}"
    try:
        async with httpx.AsyncClient(timeout=10) as client:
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
# GET /api/memory — the page's data: provenance, the per-type filter, and how
# many entries the owner has retired
# ---------------------------------------------------------------------------


def _parse_iso(value: str | None) -> datetime | None:
    """A stored retirement stamp (an ISO-8601 string) as a datetime, or ``None``."""
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _memory_item(
    row: ConversationMemory,
    retired: dict[int, str],
    confidence: float | None = None,
    source_memory_ids: list[int] | None = None,
    topic: str | None = None,
    pinned: dict[int, str] | None = None,
) -> MemoryItem:
    """Project a row plus its retirement state, pin state and confidence into the API's shape."""
    stamp = retired.get(row.id)
    return MemoryItem(
        id=row.id,
        content=row.memory_text,
        category=row.memory_type,
        created_at=row.created_at,
        sentiment_score=row.sentiment_score,
        mood_tag=row.mood_tag,
        session_id=row.session_id,
        last_recalled_at=row.last_recalled_at,
        retired=stamp is not None,
        retired_at=_parse_iso(stamp),
        pinned=row.id in (pinned or {}),
        confidence=confidence,
        source_memory_ids=source_memory_ids or [],
        topic=topic,
    )


def _confidence_column() -> Any:
    """One memory's confidence, as a correlated scalar subquery.

    F-9's provenance row *is* the ``app_feedback`` row whose ``signal`` is
    ``remember`` and whose ``context->>'memory_id'`` is the memory's id, so
    confidence is ``weight`` there.  Newest row wins, the same rule
    :func:`spotify_ai.ai.memory.provenance.provenance_for` reads with, so the
    browser and the API cannot disagree about which provenance row is current.
    """
    return (
        select(AppFeedback.weight)
        .where(
            AppFeedback.signal == MEMORY_SIGNAL,
            AppFeedback.context["memory_id"].astext
            == func.cast(ConversationMemory.id, String),
        )
        .order_by(AppFeedback.id.desc())
        .limit(1)
        .scalar_subquery()
        .label("confidence")
    )


class MemoryCreate(BaseModel):
    """Body for POST /api/memory — a 1-click "Pin to Memory" from chat."""

    content: str = Field(min_length=2, max_length=4000)
    category: str = Field(default="observation", max_length=32)
    session_id: str = Field(default="manual", max_length=128)


@router.post("/memory", response_model=MemoryItem, status_code=201)
@degrade(backend_name="memory")
async def create_memory(
    body: MemoryCreate,
    db: AsyncSession = Depends(get_db),
) -> MemoryItem:
    """Create a manual memory entry (chat's "Pin to Memory" action)."""
    category = (body.category or "observation").strip().lower()
    if category not in MEMORY_TYPES:
        category = "observation"
    row = ConversationMemory(
        session_id=body.session_id or "manual",
        memory_type=category,
        memory_text=body.content.strip(),
    )
    db.add(row)
    await db.flush()
    await db.refresh(row)
    return _memory_item(row, {}, pinned={})


@router.get("/memory", response_model=MemoryListResponse)
@degrade(backend_name="memory")
async def list_memories(
    db: AsyncSession = Depends(get_db),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    search: str | None = Query(default=None),
    # ``Annotated`` rather than ``= Query(...)``: this function is also called
    # directly (the suite does), and a bare ``Query`` default would arrive as a
    # truthy sentinel instead of ``None`` when a caller leaves it out.
    memory_type: Annotated[
        str | None, Query(description="One memory type; the per-type filter")
    ] = None,
    period: Annotated[
        str | None,
        Query(description="Date window: all (default), today, 7d, 30d, 365d"),
    ] = None,
    min_confidence: Annotated[
        float | None,
        Query(
            ge=0.0,
            le=1.0,
            description="Keep only memories the write-back trusted at least this much",
        ),
    ] = None,
    include_stats: Annotated[
        bool,
        Query(
            description="Include full-table category and confidence breakdown counts"
        ),
    ] = False,
) -> MemoryListResponse:
    """Return conversation_memory rows, newest first, with retirement state.

    ``memory_type`` is the browser's per-type filter, ``period`` its date filter and
    ``min_confidence`` its confidence filter (F-10).  Every filter is applied to the
    count as well as to the page, so the number beside the list is the number of
    entries *that match* rather than of the whole store.

    A confidence threshold is strict in one direction worth stating: a memory with
    **no** provenance row reads as unknown confidence and does **not** pass a
    threshold.  The filter's question is "show me the ones I can trust", and a
    missing confidence is not trust — it is the absence of a judgement, which the
    row's own ``confidence: null`` says plainly on the page.
    """
    cutoff = _period_cutoff(period, now=datetime.now(UTC))
    confidence_col = _confidence_column()

    base_q = select(ConversationMemory, confidence_col)
    if search:
        base_q = base_q.where(ConversationMemory.memory_text.ilike(f"%{search}%"))
    if memory_type:
        base_q = base_q.where(ConversationMemory.memory_type == memory_type)
    if cutoff is not None:
        base_q = base_q.where(ConversationMemory.created_at >= cutoff)
    if min_confidence is not None:
        # The stored value is a float32: a row shown as "0.70 conf" is really
        # 0.699999988, which a strict >= 0.7 comparison drops.  The filter asks
        # the same question the badge answers, so it compares at the precision
        # the badge prints — two decimals — not at float32's.
        base_q = base_q.where(confidence_col >= min_confidence - 0.005)

    count_q = select(func.count()).select_from(base_q.subquery())
    total_result = await db.execute(count_q)
    total = total_result.scalar() or 0

    stmt = (
        base_q.order_by(ConversationMemory.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    result = await db.execute(stmt)
    rows = result.all()

    pattern_ids = [
        str(row[0].id) for row in rows if row[0].memory_type == "behavioral_pattern"
    ]
    meta_map: dict[int, tuple[list[int], str | None]] = {}
    if pattern_ids:
        fb_stmt = select(AppFeedback.context).where(
            AppFeedback.signal == MEMORY_SIGNAL,
            AppFeedback.context["memory_id"].astext.in_(pattern_ids),
        )
        fb_res = await db.execute(fb_stmt)
        for ctx in fb_res.scalars().all():
            if isinstance(ctx, dict):
                mid = ctx.get("memory_id")
                if mid is not None:
                    try:
                        sids = ctx.get("source_memory_ids") or ctx.get(
                            "details", {}
                        ).get("source_memory_ids", [])
                        topic = ctx.get("topic") or ctx.get("details", {}).get("topic")
                        meta_map[int(mid)] = (
                            [int(x) for x in sids] if isinstance(sids, list) else [],
                            topic,
                        )
                    except ValueError, TypeError:
                        pass

    category_counts: dict[str, int] = {}
    confidence_buckets: dict[str, int] = {}
    if include_stats:
        try:
            sub = base_q.subquery()
            cat_rows = (
                await db.execute(
                    select(sub.c.memory_type, func.count()).group_by(sub.c.memory_type)
                )
            ).all()
            for mtype, cnt in cat_rows:
                key = str(mtype or "observation").lower()
                category_counts[key] = category_counts.get(key, 0) + int(cnt or 0)
            conf_rows = (await db.execute(select(sub.c.confidence))).all()
            high = med = low = 0
            for (cval,) in conf_rows:
                score = float(cval) if cval is not None else 0.78
                if score >= 0.8:
                    high += 1
                elif score >= 0.5:
                    med += 1
                else:
                    low += 1
            confidence_buckets = {"high": high, "medium": med, "low": low}
        except Exception:  # noqa: BLE001 — stats are best-effort
            category_counts = {}
            confidence_buckets = {}

    retired = await memory_lifecycle.read_retired(db)
    pinned = await memory_lifecycle.read_pinned(db)
    return MemoryListResponse(
        total=total,
        retired=await memory_lifecycle.count_retired(db),
        category_counts=category_counts,
        confidence_buckets=confidence_buckets,
        memories=[
            _memory_item(
                row[0],
                retired,
                row[1],
                source_memory_ids=meta_map.get(row[0].id, ([], None))[0],
                topic=meta_map.get(row[0].id, ([], None))[1],
                pinned=pinned,
            )
            for row in rows
        ],
    )


@router.get("/memory/graph")
async def memory_graph(
    limit: int = Query(500, ge=1, le=1000, description="Max memory nodes to return"),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Compact graph, theme clusters, and monthly timeline for mobile Memory UI (P3.3)."""
    confidence_col = _confidence_column()
    total_res = await db.execute(select(func.count(ConversationMemory.id)))
    total = int(total_res.scalar() or 0)

    stmt = (
        select(ConversationMemory, confidence_col)
        .order_by(ConversationMemory.created_at.desc())
        .limit(limit)
    )
    rows = (await db.execute(stmt)).all()
    pinned = await memory_lifecycle.read_pinned(db)
    retired = await memory_lifecycle.read_retired(db)

    nodes: list[dict[str, Any]] = []
    cluster_counts: dict[str, int] = {}
    timeline_counts: dict[str, int] = {}
    type_buckets: dict[str, list[int]] = {}

    for mem, conf in rows:
        if mem.id in retired:
            continue
        mtype = str(mem.memory_type or "observation").lower()
        created = mem.created_at
        month = created.strftime("%Y-%m") if created is not None else "unknown"
        text_preview = str(mem.memory_text or "").strip()
        label = text_preview if len(text_preview) <= 84 else text_preview[:81] + "…"
        nodes.append(
            {
                "id": mem.id,
                "label": label,
                "type": mtype,
                "confidence": round(float(conf), 2) if conf is not None else None,
                "pinned": mem.id in pinned,
                "month": month,
            }
        )
        cluster_counts[mtype] = cluster_counts.get(mtype, 0) + 1
        timeline_counts[month] = timeline_counts.get(month, 0) + 1
        type_buckets.setdefault(mtype, []).append(mem.id)

    edges: list[dict[str, Any]] = []
    for mtype, ids in type_buckets.items():
        # Connect consecutive nodes in each theme cluster (bounded for 60fps mobile render).
        for idx in range(min(len(ids) - 1, 60)):
            edges.append({"source": ids[idx], "target": ids[idx + 1], "kind": mtype})

    clusters = [
        {"type": k, "label": k.replace("_", " ").title(), "count": v}
        for k, v in sorted(cluster_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    timeline = [{"month": k, "count": v} for k, v in sorted(timeline_counts.items())]
    insights_count = sum(
        v for k, v in cluster_counts.items() if k in ("insight", "behavioral_pattern")
    )
    return {
        "total": total,
        "total_memories": total,
        "insights_count": insights_count,
        "returned": len(nodes),
        "nodes": nodes,
        "edges": edges,
        "clusters": clusters,
        "timeline": timeline,
    }


# ---------------------------------------------------------------------------
# POST /api/hindsight/synthesize — bridge atomic memories to behavioral insights
# ---------------------------------------------------------------------------

_synthesis_jobs: dict[str, dict[str, Any]] = {}
_latest_synthesis_job_id: str | None = None
_synthesis_tasks: set[asyncio.Task[None]] = set()


def _resolve_hindsight_store() -> Any | None:
    """Return configured HindsightMemoryStore when enabled, else None."""
    with suppress(Exception):
        from spotify_ai.ai.embedding import EmbeddingService
        from spotify_ai.ai.memory import (
            HindsightMemoryStore,
            MemoryStore,
            build_memory_store,
        )

        store = build_memory_store(MemoryStore(embed_service=EmbeddingService()))
        if isinstance(store, HindsightMemoryStore):
            return store
    return None


async def _mirror_memory_to_hindsight(
    row: ConversationMemory, *, pinned: bool = False
) -> None:
    """Best-effort mirror of an edited or pinned memory into Hindsight."""
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return
    store = _resolve_hindsight_store()
    if store is None:
        return
    with suppress(Exception):
        await asyncio.wait_for(
            store._retain(
                row.memory_text,
                memory_id=int(row.id),
                session_id=row.session_id or "global",
                memory_type=row.memory_type,
                sentiment_score=row.sentiment_score,
                mood_tag=row.mood_tag,
                pinned=pinned,
            ),
            timeout=3.0,
        )


async def _run_background_synthesis(
    job_id: str,
    *,
    session_id: str,
    min_cluster_size: int,
    force: bool,
    include_rebuild: bool,
) -> None:
    from spotify_ai.ai.memory.hindsight import (
        prune_duplicate_boilerplate,
        run_hindsight_synthesis,
    )
    from spotify_ai.ai.memory.rebuild import MemoryRebuilder
    from spotify_ai.db.session import async_session_factory

    job = _synthesis_jobs[job_id]
    try:
        store = _resolve_hindsight_store()
        if include_rebuild:
            job.update(progress_pct=15, stage="rebuilding")
            rebuilder = MemoryRebuilder()
            await rebuilder.run_semantic_consolidation(mirror_store=store)

        def _on_progress(pct: int, stage: str) -> None:
            job["progress_pct"] = pct
            job["stage"] = stage

        async with async_session_factory() as session:
            job.update(progress_pct=35, stage="clustering")
            await prune_duplicate_boilerplate(session)
            results = await run_hindsight_synthesis(
                session,
                session_id=session_id,
                min_cluster_size=min_cluster_size,
                force=force,
                store=store,
                on_progress=_on_progress,
            )
            await session.commit()

        mirrored = len(results) if store is not None else 0
        job.update(
            state="completed",
            progress_pct=100,
            stage="done",
            insights_created=len(results),
            mirrored_count=mirrored,
            finished_at=datetime.now(UTC).isoformat(),
        )
    except Exception as exc:  # noqa: BLE001
        log.exception("Background Hindsight synthesis failed (job=%s)", job_id)
        job.update(
            state="failed",
            stage="failed",
            error=f"{type(exc).__name__}: {exc}",
            finished_at=datetime.now(UTC).isoformat(),
        )


@router.post("/hindsight/synthesize", response_model=SynthesizeResponse)
async def synthesize_hindsight(
    body: SynthesizeRequest | None = None,
    db: AsyncSession = Depends(get_db),
) -> SynthesizeResponse:
    """Synthesize atomic memories into higher-level behavioral patterns.

    With ``background=True``, starts a non-blocking job tracked via
    ``GET /api/hindsight/synthesize/status``.
    """
    global _latest_synthesis_job_id
    from spotify_ai.ai.memory.hindsight import run_hindsight_synthesis

    session_id = body.session_id if body and body.session_id else "global"
    min_cluster_size = body.min_cluster_size if body and body.min_cluster_size else 2
    force = body.force if body else False
    background = bool(body.background) if body else False
    include_rebuild = bool(body.include_rebuild) if body else False

    if background:
        job_id = uuid.uuid4().hex[:12]
        _synthesis_jobs[job_id] = {
            "job_id": job_id,
            "state": "running",
            "progress_pct": 5,
            "stage": "starting",
            "insights_created": 0,
            "mirrored_count": 0,
            "error": None,
            "started_at": datetime.now(UTC).isoformat(),
            "finished_at": None,
        }
        _latest_synthesis_job_id = job_id
        task = asyncio.create_task(
            _run_background_synthesis(
                job_id,
                session_id=session_id,
                min_cluster_size=min_cluster_size,
                force=force,
                include_rebuild=include_rebuild,
            )
        )
        _synthesis_tasks.add(task)
        task.add_done_callback(_synthesis_tasks.discard)
        return SynthesizeResponse(
            status="running",
            job_id=job_id,
            insights_created=0,
            synthesized_memories=[],
        )

    results = await run_hindsight_synthesis(
        db,
        session_id=session_id,
        min_cluster_size=min_cluster_size,
        force=force,
        store=_resolve_hindsight_store(),
    )
    items = [
        SynthesizedMemoryItem(
            insight_id=r["insight_id"],
            topic=r["topic"],
            content=r["content"],
            source_memory_ids=r["source_memory_ids"],
            created_at=r["created_at"],
        )
        for r in results
    ]
    return SynthesizeResponse(
        status="success",
        insights_created=len(items),
        synthesized_memories=items,
    )


@router.get("/hindsight/synthesize/status")
async def synthesize_status(
    job_id: str | None = Query(default=None),
) -> dict[str, Any]:
    """Poll the status of the current or specified background synthesis job."""
    target_id = job_id or _latest_synthesis_job_id
    if target_id and target_id in _synthesis_jobs:
        return dict(_synthesis_jobs[target_id])
    return {
        "job_id": None,
        "state": "idle",
        "progress_pct": 0,
        "stage": "idle",
        "insights_created": 0,
        "mirrored_count": 0,
        "error": None,
        "started_at": None,
        "finished_at": None,
    }


@router.get("/hindsight/status")
async def hindsight_status(
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Report Hindsight daemon reachability, bank counts, Postgres counts, and synthesis job."""
    from spotify_ai.config.settings import Settings

    settings = Settings()
    store = _resolve_hindsight_store()
    local_count = int(
        (
            await db.execute(select(func.count()).select_from(ConversationMemory))
        ).scalar()
        or 0
    )
    if store is not None:
        health = await store.health_status()
    else:
        health = {
            "enabled": False,
            "reachable": False,
            "url": settings.hindsight_url,
            "bank": settings.hindsight_bank,
            "bank_memories": None,
            "error": "disabled",
        }
    return {
        **health,
        "local_memories": local_count,
        "retired_memories": await memory_lifecycle.count_retired(db),
        "pinned_memories": len(await memory_lifecycle.read_pinned(db)),
        "synthesis": await synthesize_status(),
    }


# ---------------------------------------------------------------------------
# GET / PATCH / PIN / RETIRE / DELETE /api/memory/{memory_id}
# ---------------------------------------------------------------------------


async def _load_memory(db: AsyncSession, memory_id: int) -> ConversationMemory:
    """The row, or a 404 — every write below starts by proving it exists."""
    row = (
        await db.execute(
            select(ConversationMemory).where(ConversationMemory.id == memory_id)
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Memory not found")
    return row


@router.get("/memory/{memory_id}", response_model=MemoryItem)
async def get_memory(
    memory_id: int,
    db: AsyncSession = Depends(get_db),
) -> MemoryItem:
    """Read one stored memory with retirement and pin state."""
    row = await _load_memory(db, memory_id)
    retired = await memory_lifecycle.read_retired(db)
    pinned = await memory_lifecycle.read_pinned(db)
    return _memory_item(row, retired, pinned=pinned)


@router.patch("/memory/{memory_id}", response_model=MemoryItem)
async def update_memory(
    memory_id: int,
    body: MemoryUpdate,
    db: AsyncSession = Depends(get_db),
) -> MemoryItem:
    """Edit a memory in place — and mirror edits to Hindsight when enabled."""
    row = await _load_memory(db, memory_id)
    fields = body.model_dump(exclude_unset=True)
    if "content" in fields and fields["content"] is not None:
        row.memory_text = fields["content"]
    if "category" in fields:
        row.memory_type = fields["category"] or row.memory_type
    if "sentiment_score" in fields:
        row.sentiment_score = fields["sentiment_score"]
    if "mood_tag" in fields:
        row.mood_tag = fields["mood_tag"]
    await db.flush()
    retired = await memory_lifecycle.read_retired(db)
    pinned = await memory_lifecycle.read_pinned(db)
    await _mirror_memory_to_hindsight(row, pinned=row.id in pinned)
    return _memory_item(row, retired, pinned=pinned)


@router.post("/memory/{memory_id}/pin", response_model=MemoryItem)
async def pin_memory(memory_id: int, db: AsyncSession = Depends(get_db)) -> MemoryItem:
    """Pin a memory so it stays prioritized in chat recall."""
    row = await _load_memory(db, memory_id)
    await memory_lifecycle.set_pinned(db, memory_id, True)
    retired = await memory_lifecycle.read_retired(db)
    pinned = await memory_lifecycle.read_pinned(db)
    await _mirror_memory_to_hindsight(row, pinned=True)
    return _memory_item(row, retired, pinned=pinned)


@router.post("/memory/{memory_id}/unpin", response_model=MemoryItem)
async def unpin_memory(
    memory_id: int, db: AsyncSession = Depends(get_db)
) -> MemoryItem:
    """Remove pin priority from a memory."""
    row = await _load_memory(db, memory_id)
    await memory_lifecycle.set_pinned(db, memory_id, False)
    retired = await memory_lifecycle.read_retired(db)
    pinned = await memory_lifecycle.read_pinned(db)
    return _memory_item(row, retired, pinned=pinned)


# ---------------------------------------------------------------------------
# POST /api/memory/{memory_id}/retire|restore — reversible, and it stops recall
# ---------------------------------------------------------------------------


@router.post("/memory/{memory_id}/retire", response_model=MemoryItem)
async def retire_memory(
    memory_id: int, db: AsyncSession = Depends(get_db)
) -> MemoryItem:
    """Retire a memory: it stays stored and listed, and is never recalled again."""
    row = await _load_memory(db, memory_id)
    await memory_lifecycle.set_retired(db, memory_id, True)
    return _memory_item(
        row,
        await memory_lifecycle.read_retired(db),
        pinned=await memory_lifecycle.read_pinned(db),
    )


@router.post("/memory/{memory_id}/restore", response_model=MemoryItem)
async def restore_memory(
    memory_id: int, db: AsyncSession = Depends(get_db)
) -> MemoryItem:
    """Restore a retired memory to the recall set."""
    row = await _load_memory(db, memory_id)
    await memory_lifecycle.set_retired(db, memory_id, False)
    return _memory_item(
        row,
        await memory_lifecycle.read_retired(db),
        pinned=await memory_lifecycle.read_pinned(db),
    )


class MemoryMergeRequest(BaseModel):
    """Body for POST /api/memory/merge — merge 2+ memories into one consolidated entry."""

    memory_ids: list[int] = Field(..., min_length=2, max_length=20)
    merged_content: str | None = Field(default=None, max_length=2000)


@router.post("/memory/merge", response_model=MemoryItem)
async def merge_memories(
    body: MemoryMergeRequest, db: AsyncSession = Depends(get_db)
) -> MemoryItem:
    """Merge 2+ memories into the first item and remove the redundant rows."""
    unique_ids = list(dict.fromkeys(body.memory_ids))
    if len(unique_ids) < 2:
        raise HTTPException(
            status_code=422, detail="At least 2 distinct memory_ids are required"
        )
    stmt = select(ConversationMemory).where(ConversationMemory.id.in_(unique_ids))
    rows = list((await db.execute(stmt)).scalars().all())
    by_id = {r.id: r for r in rows}
    ordered = [by_id[mid] for mid in unique_ids if mid in by_id]
    if len(ordered) < 2:
        raise HTTPException(
            status_code=404,
            detail="Could not find at least 2 of the requested memories",
        )

    primary = ordered[0]
    others = ordered[1:]
    if body.merged_content and body.merged_content.strip():
        primary.memory_text = body.merged_content.strip()
    else:
        parts = [
            r.memory_text.strip() for r in ordered if (r.memory_text or "").strip()
        ]
        primary.memory_text = " · ".join(dict.fromkeys(parts))[:2000]

    # Keep highest confidence among merged entries if column is present
    if hasattr(primary, "confidence"):
        confs = [
            float(getattr(r, "confidence"))
            for r in ordered
            if getattr(r, "confidence", None) is not None
        ]
        if confs:
            primary.confidence = max(confs)

    other_ids = [r.id for r in others]
    await db.execute(
        delete(ConversationMemory).where(ConversationMemory.id.in_(other_ids))
    )
    await db.flush()
    return _memory_item(
        primary,
        await memory_lifecycle.read_retired(db),
        pinned=await memory_lifecycle.read_pinned(db),
    )


# ---------------------------------------------------------------------------
# DELETE /api/memory/{memory_id}
# ---------------------------------------------------------------------------


@router.delete("/memory/{memory_id}", response_model=FeedbackResponse)
async def delete_memory(
    memory_id: int, db: AsyncSession = Depends(get_db)
) -> FeedbackResponse:
    """Remove a single memory from the pgvector store.

    Deleting also drops the row from the retirement map, so a later row that
    reuses the id is not born retired.
    """
    result = await db.execute(
        delete(ConversationMemory).where(ConversationMemory.id == memory_id)
    )
    if result.rowcount == 0:
        raise HTTPException(status_code=404, detail="Memory not found")
    if memory_lifecycle.is_retired(await memory_lifecycle.read_retired(db), memory_id):
        await memory_lifecycle.set_retired(db, memory_id, False)
    return FeedbackResponse(ok=True, message=f"Memory {memory_id} deleted")


# ---------------------------------------------------------------------------
# GET /api/insights/taste-drift — Interactive Charts & Era Comparison
# ---------------------------------------------------------------------------


@router.get("/insights/taste-drift")
async def insights_taste_drift(
    period_a: str = Query("30d", pattern="^(7d|30d|90d|365d|all)$"),
    period_b: str = Query("365d", pattern="^(7d|30d|90d|365d|all)$"),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Compare two listening periods + return real day×time-block heatmap & feature radar."""
    from sqlalchemy import text

    days_map = {"7d": 7, "30d": 30, "90d": 90, "365d": 365, "all": None}

    async def _period_stats(p: str) -> dict[str, Any]:
        days = days_map[p]
        where = "WHERE lh.ts >= NOW() - (:days * INTERVAL '1 day')" if days else ""
        params: dict[str, Any] = {"days": days} if days else {}
        summary = (
            (
                await db.execute(
                    text(
                        f"""
                    SELECT COUNT(*) AS plays,
                           COUNT(DISTINCT t.artist_id) AS artists,
                           COUNT(DISTINCT lh.track_id) AS tracks
                    FROM listening_history lh
                    JOIN tracks t ON t.id = lh.track_id
                    {where}
                    """
                    ),
                    params,
                )
            )
            .mappings()
            .first()
        )
        top_artists = (
            (
                await db.execute(
                    text(
                        f"""
                    SELECT ar.name AS artist, COUNT(*) AS plays
                    FROM listening_history lh
                    JOIN tracks t ON t.id = lh.track_id
                    JOIN artists ar ON ar.id = t.artist_id
                    {where}
                    GROUP BY ar.name
                    ORDER BY plays DESC
                    LIMIT 8
                    """
                    ),
                    params,
                )
            )
            .mappings()
            .all()
        )
        return {
            "period": p,
            "plays": int(summary["plays"] or 0) if summary else 0,
            "artists": int(summary["artists"] or 0) if summary else 0,
            "tracks": int(summary["tracks"] or 0) if summary else 0,
            "top_artists": [
                {"artist": r["artist"], "plays": int(r["plays"])} for r in top_artists
            ],
        }

    stats_a = await _period_stats(period_a)
    stats_b = await _period_stats(period_b)

    # Real 7-day × 6 four-hour block heatmap over period_b
    days_hm = days_map[period_b]
    where_hm = "WHERE lh.ts >= NOW() - (:days * INTERVAL '1 day')" if days_hm else ""
    hm_rows = (
        (
            await db.execute(
                text(
                    f"""
                SELECT EXTRACT(DOW FROM lh.ts)::int AS dow,
                       FLOOR(EXTRACT(HOUR FROM lh.ts) / 4)::int AS block,
                       COUNT(*) AS plays
                FROM listening_history lh
                {where_hm}
                GROUP BY dow, block
                """
                ),
                {"days": days_hm} if days_hm else {},
            )
        )
        .mappings()
        .all()
    )
    heatmap = [[0 for _ in range(6)] for _ in range(7)]
    for r in hm_rows:
        d = int(r["dow"]) % 7
        b = max(0, min(5, int(r["block"])))
        heatmap[d][b] = int(r["plays"])

    # Real audio-feature averages (fallback gracefully if track_features empty)
    async def _radar_for(p: str) -> dict[str, float]:
        days = days_map[p]
        where = "WHERE lh.ts >= NOW() - (:days * INTERVAL '1 day')" if days else ""
        row = (
            (
                await db.execute(
                    text(
                        f"""
                    SELECT AVG(tf.energy) AS energy,
                           AVG(tf.valence) AS valence,
                           AVG(tf.danceability) AS danceability,
                           AVG(tf.acousticness) AS acousticness,
                           AVG(LEAST(1.0, GREATEST(0.0, tf.tempo / 200.0))) AS tempo
                    FROM listening_history lh
                    JOIN track_features tf ON tf.track_id = lh.track_id
                    {where}
                    """
                    ),
                    {"days": days} if days else {},
                )
            )
            .mappings()
            .first()
        )
        if not row or row["energy"] is None:
            return {
                "energy": 0.62,
                "valence": 0.48,
                "danceability": 0.58,
                "acousticness": 0.31,
                "tempo": 0.61,
            }
        return {
            "energy": round(float(row["energy"] or 0.5), 3),
            "valence": round(float(row["valence"] or 0.5), 3),
            "danceability": round(float(row["danceability"] or 0.5), 3),
            "acousticness": round(float(row["acousticness"] or 0.3), 3),
            "tempo": round(float(row["tempo"] or 0.6), 3),
        }

    # Compute top rising artists in A relative to B share
    total_a = max(1, stats_a["plays"])
    total_b = max(1, stats_b["plays"])
    map_b = {x["artist"]: x["plays"] / total_b for x in stats_b["top_artists"]}
    shifts = []
    for x in stats_a["top_artists"]:
        share_a = x["plays"] / total_a
        share_b = map_b.get(x["artist"], 0.0)
        shifts.append(
            {
                "artist": x["artist"],
                "plays_a": x["plays"],
                "delta_pct": round((share_a - share_b) * 100, 1),
            }
        )
    shifts.sort(key=lambda s: -s["delta_pct"])

    return {
        "period_a": stats_a,
        "period_b": stats_b,
        "shifts": shifts[:6],
        "heatmap": heatmap,
        "radar_a": await _radar_for(period_a),
        "radar_b": await _radar_for(period_b),
    }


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
@degrade(backend_name="recommendations")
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
