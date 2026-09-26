"""Web-triggerable enrichment API — runs the enrichment pipeline in the background.

Endpoints
---------
* ``POST /api/enrich`` — start an enrichment run, returns ``{"job_id": ..., "status": "started"}``
* ``GET  /api/enrich/status/{job_id}`` — poll job progress
* ``GET  /api/enrich/history`` — recent enrichment runs

The enrichment is *async-compatible* and runs as an ``asyncio.Task`` so the
request handler returns immediately — no blocking.
"""

import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import select

from spotify_ai.db.models import EnrichmentJob
from spotify_ai.db.session import async_session_factory
from spotify_ai.enrichment.pipeline import EnrichmentPipeline

router = APIRouter(prefix="/api", tags=["enrich"])

# ---------------------------------------------------------------------------
# Background runner
# ---------------------------------------------------------------------------


async def _run_enrichment(job_id: str, mode: str = "all", limit: int = 100) -> None:
    """Execute the pipeline and store the outcome on the job record."""
    async with async_session_factory() as session:
        try:
            job = await session.get(EnrichmentJob, job_id)
            if job is None:
                return  # Job was deleted before we could start

            job.status = "running"
            job.started_at = datetime.now(UTC)
            await session.commit()

            pipeline = EnrichmentPipeline()
            result = await pipeline.run_all(session=session, mode=mode, limit=limit)

            job.status = "completed"
            job.result = {
                "tracks_processed": result.tracks_processed,
                "lyrics_enriched": result.lyrics_enriched,
                "cultural_enriched": result.cultural_enriched,
                "vibe_enriched": result.vibe_enriched,
                "audio_enriched": result.audio_enriched,
                "errors": result.errors,
                "details": result.details,
            }
        except Exception as exc:
            job.status = "failed"
            job.error = str(exc)
        finally:
            job.completed_at = datetime.now(UTC)
            await session.commit()


# ---------------------------------------------------------------------------
# Request / response schemas
# ---------------------------------------------------------------------------


class EnrichStartRequest(BaseModel):
    """Optional body for ``POST /api/enrich``."""

    mode: str = "all"
    limit: int = 100


class EnrichStartResponse(BaseModel):
    """Response returned immediately when a job is kicked off."""

    job_id: str
    status: str


class EnrichStatusResponse(BaseModel):
    """Polling response for ``GET /api/enrich/status/{job_id}``."""

    job_id: str
    status: str
    started_at: str | None = None
    completed_at: str | None = None
    result: dict[str, Any] | None = None
    error: str | None = None


class EnrichHistoryItem(BaseModel):
    """A single entry in the history list."""

    job_id: str
    status: str
    started_at: str | None = None
    completed_at: str | None = None
    result: dict[str, Any] | None = None
    error: str | None = None


class AudioEnrichmentRequest(BaseModel):
    """Optional body for ``POST /api/enrichment/audio``."""

    limit: int = 100


class AudioEnrichmentResponse(BaseModel):
    """Structured response for audio feature enrichment."""

    status: str = "success"
    tracks_processed: int = 0
    audio_enriched: int = 0
    errors: int = 0
    details: list[dict[str, Any]] = []


# ---------------------------------------------------------------------------
# Helper: convert DB model to response dict
# ---------------------------------------------------------------------------


def _job_to_dict(job: EnrichmentJob) -> dict[str, Any]:
    """Convert an ORM EnrichmentJob to the response shape."""
    return {
        "job_id": job.job_id,
        "status": job.status,
        "started_at": job.started_at.isoformat() if job.started_at else None,
        "completed_at": job.completed_at.isoformat() if job.completed_at else None,
        "result": job.result,
        "error": job.error,
    }


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _require_db(request: Request) -> None:
    """Raise 503 if the database is known to be unavailable."""
    if not getattr(request.app.state, "db_available", True):
        raise HTTPException(status_code=503, detail="Database is not available")


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@router.post("/enrich", response_model=EnrichStartResponse, status_code=202)
async def start_enrichment(
    request: Request, body: EnrichStartRequest | None = None
) -> dict[str, Any]:
    """Start an enrichment pipeline run in the background.

    The request returns immediately with a ``job_id`` that can be used to poll
    ``GET /api/enrich/status/{job_id}`` for progress.
    """
    if body is None:
        body = EnrichStartRequest()
    _require_db(request)
    job_id = str(uuid.uuid4())

    # Persist a pending job record immediately
    async with async_session_factory() as session:
        job = EnrichmentJob(
            job_id=job_id,
            status="pending",
            mode=body.mode,
            limit_tracks=body.limit,
        )
        session.add(job)
        await session.commit()

    # Fire-and-forget in the same event loop — no blocking.
    import asyncio

    asyncio.ensure_future(_run_enrichment(job_id, mode=body.mode, limit=body.limit))

    return {"job_id": job_id, "status": "started"}


@router.post(
    "/enrichment/audio", response_model=AudioEnrichmentResponse, status_code=200
)
async def enrich_audio(
    request: Request, body: AudioEnrichmentRequest | None = None
) -> dict[str, Any]:
    """Run audio feature enrichment synchronously and return structured JSON results."""
    if body is None:
        body = AudioEnrichmentRequest()
    _require_db(request)

    async with async_session_factory() as session:
        pipeline = EnrichmentPipeline()
        result = await pipeline.run_all(
            session=session,
            mode="audio",
            limit=body.limit,
        )

    return {
        "status": "success",
        "tracks_processed": result.tracks_processed,
        "audio_enriched": result.audio_enriched,
        "errors": result.errors,
        "details": result.tracks_audio_details or result.details,
    }


@router.get("/enrich/status/{job_id}", response_model=EnrichStatusResponse)
async def get_enrichment_status(request: Request, job_id: str) -> dict[str, Any]:
    """Return the current status of an enrichment job."""
    _require_db(request)
    async with async_session_factory() as session:
        job = await session.get(EnrichmentJob, job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Job not found")
        return _job_to_dict(job)


@router.get("/enrich/history", response_model=list[EnrichHistoryItem])
async def get_enrichment_history(request: Request) -> list[dict[str, Any]]:
    """Return recent enrichment runs sorted newest-first."""
    _require_db(request)
    async with async_session_factory() as session:
        result = await session.execute(
            select(EnrichmentJob).order_by(EnrichmentJob.created_at.desc()).limit(100)
        )
        jobs = result.scalars().all()
        return [_job_to_dict(job) for job in jobs]
