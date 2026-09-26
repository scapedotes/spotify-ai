"""FastAPI router for System Observability & Telemetry endpoints.

Endpoints:
- `GET /api/system/status` — Return full telemetry metrics & cache health status.
- `POST /api/system/cache/flush` — Manually flush the analytical query cache.
- `GET /api/system/scheduler` — Background enrichment scheduler status.
"""

from typing import Any

from fastapi import APIRouter, Request

from spotify_ai.analytics.cache import global_query_cache
from spotify_ai.analytics.telemetry import global_telemetry

router = APIRouter(prefix="/api/system", tags=["system"])


@router.get("/status", summary="Get system telemetry & cache status")
async def get_system_status(request: Request) -> dict[str, Any]:
    """Return real-time system metrics including LLM costs, DB latency, SSE streams, and cache hit ratios."""
    telemetry_summary = global_telemetry.get_summary()
    cache_summary = global_query_cache.get_stats()
    scheduler_status = (
        request.app.state.scheduler.status()
        if hasattr(request.app.state, "scheduler") and request.app.state.scheduler is not None
        else {"enabled": False, "running": False}
    )

    return {
        "status": "ok",
        "telemetry": telemetry_summary,
        "cache": cache_summary,
        "scheduler": scheduler_status,
    }


@router.post("/cache/flush", summary="Flush analytical query cache")
async def flush_query_cache() -> dict[str, Any]:
    """Flush all stored query entries from the in-memory query cache."""
    cleared_count = global_query_cache.clear()
    return {
        "status": "success",
        "message": f"Successfully flushed {cleared_count} active entries from query cache.",
        "cleared_entries": cleared_count,
    }


@router.get("/scheduler", summary="Get background scheduler status")
async def get_scheduler_status(request: Request) -> dict[str, Any]:
    """Return the background enrichment scheduler's current status."""
    if hasattr(request.app.state, "scheduler") and request.app.state.scheduler is not None:
        return request.app.state.scheduler.status()
    return {"enabled": False, "running": False}
