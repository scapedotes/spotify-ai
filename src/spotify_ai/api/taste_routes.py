"""Taste, learning and ingest routes.

Exposes the results of the learning engine (the current taste profile, ranked
candidates, period snapshots and the job audit trail) and the manual triggers for
recomputing or ingesting.  The scheduler runs the same code paths on its own
timers; these endpoints exist so the UI and the chat can ask for a fresh run.
"""

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.db.models import LearningRun, SyncState, TasteSnapshot
from spotify_ai.db.session import get_db, sync_session_factory
from spotify_ai.services.taste_engine import TasteEngine

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/taste", tags=["taste"])


@router.get("/profile", summary="Current taste profile")
async def taste_profile(
    recompute: bool = Query(False, description="Recompute before returning"),
    lookback_days: int = Query(730, ge=30, le=7300),
) -> dict[str, Any]:
    """Return the latest stored taste profile, optionally recomputing first."""
    if recompute:
        return await _recompute(lookback_days=lookback_days)
    with sync_session_factory() as db:
        profile = TasteEngine.latest_profile(db)
    if profile is None:
        return {
            "status": "empty",
            "message": "No taste profile yet — POST /api/taste/recompute to build one.",
        }
    return {"status": "ok", "profile": profile}


@router.post("/recompute", summary="Recompute the taste profile")
async def recompute_taste(
    lookback_days: int = Query(730, ge=30, le=7300),
    half_life_days: int = Query(180, ge=7, le=1825),
) -> dict[str, Any]:
    """Recompute and persist a new taste profile version."""
    return await _recompute(lookback_days=lookback_days, half_life_days=half_life_days)


async def _recompute(lookback_days: int, half_life_days: int = 180) -> dict[str, Any]:
    """Run the taste engine synchronously in a worker thread."""
    import asyncio

    def _run() -> dict[str, Any]:
        with sync_session_factory() as db:
            return TasteEngine.compute_profile(
                db, lookback_days=lookback_days, half_life_days=half_life_days
            )

    try:
        profile = await asyncio.to_thread(_run)
    except Exception as exc:  # noqa: BLE001 — surface the reason to the caller
        logger.exception("Taste recompute failed")
        raise HTTPException(
            status_code=500, detail=f"Taste recompute failed: {exc}"
        ) from exc
    return {"status": "ok", "profile": profile}


@router.get("/candidates", summary="Tracks ranked against the taste profile")
async def taste_candidates(
    limit: int = Query(25, ge=1, le=100),
    pool: int = Query(400, ge=50, le=2000),
    exclude_recent_days: int = Query(30, ge=0, le=3650),
) -> dict[str, Any]:
    """Return tracks whose acoustic shape and affinity best match the profile."""
    import asyncio

    def _run() -> dict[str, Any]:
        with sync_session_factory() as db:
            profile = TasteEngine.latest_profile(db)
            if profile is None:
                return {
                    "status": "empty",
                    "candidates": [],
                    "message": "No taste profile yet — recompute first.",
                }
            candidates = TasteEngine.rank_candidates(
                db,
                profile,
                limit=limit,
                pool=pool,
                exclude_recent_days=exclude_recent_days,
            )
            return {
                "status": "ok",
                "profile_version": profile.get("version"),
                "profile_narrative": profile.get("narrative"),
                "candidates": candidates,
            }

    return await asyncio.to_thread(_run)


@router.get("/snapshots", summary="Per-period listening snapshots and drift")
async def taste_snapshots(
    db: AsyncSession = Depends(get_db),
    limit: int = Query(24, ge=1, le=200),
) -> dict[str, Any]:
    """Return stored period snapshots newest first, with their drift scores."""
    rows = (
        (
            await db.execute(
                select(TasteSnapshot)
                .order_by(TasteSnapshot.period_start.desc())
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    return {
        "status": "ok",
        "snapshots": [
            {
                "id": row.id,
                "period_start": row.period_start.isoformat(),
                "period_end": row.period_end.isoformat(),
                "plays": row.plays,
                "hours": row.hours,
                "distinct_artists": row.distinct_artists,
                "top_artists": row.top_artists,
                "top_genres": row.top_genres,
                "feature_means": row.feature_means,
                "drift_score": row.drift_score,
                "narrative": row.narrative,
            }
            for row in rows
        ],
    }


@router.post("/snapshots/build", summary="Backfill period snapshots")
async def build_snapshots(
    mode: str = Query("year", pattern="^(year|month)$"),
) -> dict[str, Any]:
    """Rebuild the snapshot chain (drift is chained from the previous period)."""
    import asyncio

    def _run() -> list[dict[str, Any]]:
        with sync_session_factory() as db:
            return TasteEngine.build_snapshots(db, mode=mode)

    snapshots = await asyncio.to_thread(_run)
    return {"status": "ok", "count": len(snapshots), "snapshots": snapshots}


@router.get("/runs", summary="Learning/ingest job audit trail")
async def learning_runs(
    db: AsyncSession = Depends(get_db),
    limit: int = Query(25, ge=1, le=200),
    kind: str | None = Query(None, description="Filter by job kind"),
) -> dict[str, Any]:
    """Return recent job runs with status and processed counts."""
    stmt = select(LearningRun).order_by(LearningRun.started_at.desc()).limit(limit)
    if kind:
        stmt = stmt.where(LearningRun.kind == kind)
    rows = (await db.execute(stmt)).scalars().all()
    return {
        "status": "ok",
        "runs": [
            {
                "id": row.id,
                "kind": row.kind,
                "status": row.status,
                "started_at": row.started_at.isoformat() if row.started_at else None,
                "finished_at": row.finished_at.isoformat() if row.finished_at else None,
                "items_processed": row.items_processed,
                "items_created": row.items_created,
                "details": row.details,
                "error": row.error,
            }
            for row in rows
        ],
    }


@router.get("/sync-state", summary="Per-source ingest cursors")
async def sync_state(db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    """Return the ingest bookkeeping rows (last run, cursor, totals)."""
    rows = (
        (await db.execute(select(SyncState).order_by(SyncState.source))).scalars().all()
    )
    return {
        "status": "ok",
        "sources": [
            {
                "source": row.source,
                "last_run_at": row.last_run_at.isoformat() if row.last_run_at else None,
                "last_status": row.last_status,
                "last_error": row.last_error,
                "items_total": row.items_total,
                "cursor": row.cursor,
                "details": row.details,
            }
            for row in rows
        ],
    }


@router.post("/ingest", summary="Run every ingest job that is due")
async def run_ingest() -> dict[str, Any]:
    """Trigger the continuous ingest pass (recently-played, likes, library, genres)."""
    import asyncio

    def _run() -> dict[str, Any]:
        from spotify_ai.services.ingest_service import SpotifyIngestService

        with sync_session_factory() as db:
            return SpotifyIngestService.run_due(db)

    try:
        return await asyncio.to_thread(_run)
    except ImportError as exc:
        raise HTTPException(
            status_code=503, detail=f"Ingest service unavailable: {exc}"
        ) from exc
    except Exception as exc:  # noqa: BLE001 — report the underlying reason
        logger.exception("Ingest run failed")
        raise HTTPException(
            status_code=500, detail=f"Ingest run failed: {exc}"
        ) from exc
