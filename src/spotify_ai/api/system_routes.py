"""FastAPI router for System Observability & Telemetry endpoints.

Endpoints:
- `GET /api/system/status` — Return full telemetry metrics & cache health status.
- `GET /api/system/cost` — The month's cost, the budget alerts and the spend brake.
- `POST /api/system/cache/flush` — Manually flush the analytical query cache.
- `GET /api/system/scheduler` — Background enrichment scheduler status.
"""

import asyncio
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from spotify_ai.ai import runtime_llm
from spotify_ai.analytics.cache import global_query_cache
from spotify_ai.analytics.telemetry import global_telemetry
from spotify_ai.api.streaming import stream_connections
from spotify_ai.caching import cache_inventory, data_generation, invalidate_all
from spotify_ai.db.session import sync_session_factory
from spotify_ai.services.cost_guardrails import CostGuardrails

router = APIRouter(prefix="/api/system", tags=["system"])


@router.get("/status", summary="Get system telemetry & cache status")
async def get_system_status(request: Request) -> dict[str, Any]:
    """Return real-time system metrics including LLM costs, DB latency, SSE streams, and cache hit ratios.

    ``streams`` is the roadmap-I-12 connection accounting for the streamed chat
    path: ``active`` must return to zero after a client aborts (that is the leak
    check), ``total_aborted`` counts detected mid-stream disconnects, and
    ``recent`` lists how the last few streams ended.

    ``cache`` is the analytics cache's health plus the I-10 registry: every
    cache with its TTL and its invalidation path, and the data generation — how
    many times a write has invalidated the derived caches in this process.  A
    dashboard that stamps the generation next to its totals can be checked
    against this number.
    """
    telemetry_summary = global_telemetry.get_summary()
    cache_summary = {
        **global_query_cache.get_stats(),
        "generation": data_generation(),
        "inventory": cache_inventory(),
    }
    scheduler_status = (
        request.app.state.scheduler.status()
        if hasattr(request.app.state, "scheduler")
        and request.app.state.scheduler is not None
        else {"enabled": False, "running": False}
    )

    # Resolve active LLM provider and model metadata from runtime selection first
    llm_provider = "unknown"
    llm_model = "unknown"
    chat_services = getattr(request.app.state, "chat_services", None)
    settings_obj = getattr(request.app.state, "session_settings", None)
    if (
        settings_obj is None
        and chat_services is not None
        and hasattr(chat_services, "llm")
    ):
        settings_obj = getattr(chat_services.llm, "settings", None)
    if settings_obj is None:
        try:
            from spotify_ai.config.settings import Settings

            settings_obj = Settings()
        except Exception:
            settings_obj = None

    if settings_obj is not None:
        try:
            active_sel = runtime_llm.current_selection(settings_obj)
            if active_sel is not None:
                llm_provider = active_sel.provider
                llm_model = active_sel.model
        except Exception:
            pass

    if (
        (llm_provider == "unknown" or llm_model == "unknown")
        and chat_services is not None
        and hasattr(chat_services, "llm")
    ):
        try:
            info = chat_services.llm._provider_info()
            llm_provider = info.get("provider", "unknown")
            llm_model = info.get("model", "unknown")
        except Exception:
            pass

    if llm_provider == "unknown" or llm_model == "unknown":
        if settings_obj is not None:
            llm_provider = getattr(settings_obj, "llm_provider", "unknown")
            try:
                cfg = settings_obj.get_llm_config()
                llm_model = (
                    cfg.get("model")
                    or cfg.get("model_id")
                    or getattr(settings_obj, "llm_model", "unknown")
                )
            except Exception:
                llm_model = getattr(settings_obj, "llm_model", "unknown")

    db_connected = bool(getattr(request.app.state, "db_available", False))

    try:
        from spotify_ai.ai.rail_circuit import global_rail_circuit
        from spotify_ai.services import spotify_rate_limit

        llm_rail_circuit = global_rail_circuit.snapshot()
        spotify_quota = spotify_rate_limit.quota_state()
    except Exception:  # noqa: BLE001
        llm_rail_circuit = {}
        spotify_quota = {}

    return {
        "status": "ok",
        "llm_provider": llm_provider,
        "llm_model": llm_model,
        "db_connected": db_connected,
        "telemetry": telemetry_summary,
        "streams": stream_connections.snapshot(),
        "cache": cache_summary,
        "scheduler": scheduler_status,
        "llm_rail_circuit": llm_rail_circuit,
        "spotify_quota": spotify_quota,
    }


@router.get("/build", summary="Build date, roadmap progress and critic gate")
async def get_build_info() -> dict[str, Any]:
    """Return the same build/roadmap summary the header pill shows."""
    from spotify_ai.web.build_info import build_info

    return build_info()


@router.get("/cost", summary="The month's cost, the budget alerts and the spend brake")
async def get_cost_report(
    budget: float | None = Query(
        None, gt=0, description="Monthly budget in USD (default: MONTHLY_BUDGET_USD)"
    ),
) -> dict[str, Any]:
    """Return the cost guardrails report (roadmap H-8).

    Read-only: the numbers are the list prices stated in
    ``docs/deployment-status.md`` plus ``learning_runs.details->>'cost_usd'``,
    the month's measured LLM spend.  Firing an alert is deliberately *not* this
    endpoint's job — a ``GET`` that writes is a scrape away from a false alarm;
    the scheduled ``spotify-ai job cost`` fires them, and the CLI does it on
    purpose.
    """

    def _run() -> dict[str, Any]:
        with sync_session_factory() as db:
            return CostGuardrails(budget_usd=budget).report(db)

    return {"status": "ok", **await asyncio.to_thread(_run)}


@router.post("/cache/flush", summary="Flush analytical query cache")
async def flush_query_cache() -> dict[str, Any]:
    """Flush every cache the registry can clear from here (I-10).

    Goes through ``spotify_ai.caching.invalidate_all`` so the button and the
    registry cannot disagree about what "flush the cache" means — before I-10
    this endpoint cleared the analytics query cache and silently left the
    tolerance cache and the data anchor serving pre-import values.  The response
    keeps its original shape (``cleared_entries`` is the total) and now names
    what each cache released.
    """
    result = invalidate_all("api.system.cache.flush")
    cleared = result["cleared"]
    return {
        "status": "success",
        "message": (
            f"Successfully flushed {len(cleared)} caches "
            f"({sum(cleared.values())} entries)."
        ),
        "cleared_entries": sum(cleared.values()),
        "cleared_by_cache": cleared,
        "generation": result["generation"],
    }


@router.get("/scheduler", summary="Get background scheduler status")
async def get_scheduler_status(request: Request) -> dict[str, Any]:
    """Return the background enrichment scheduler's current status."""
    if (
        hasattr(request.app.state, "scheduler")
        and request.app.state.scheduler is not None
    ):
        return request.app.state.scheduler.status()
    return {"enabled": False, "running": False}


@router.get("/learning", summary="Get the continuous learning loop status")
async def get_learning_status(request: Request) -> dict[str, Any]:
    """Return per-job state for the ingest/enrich/taste/snapshot loop."""
    scheduler = getattr(request.app.state, "learning_scheduler", None)
    if scheduler is None:
        return {"enabled": False, "running": False, "jobs": {}}
    return scheduler.status()


@router.post("/learning/run/{job}", summary="Run one learning job now")
async def run_learning_job(job: str, request: Request) -> dict[str, Any]:
    """Trigger a single learning job immediately (ingest/enrich/taste/snapshots)."""
    scheduler = getattr(request.app.state, "learning_scheduler", None)
    if scheduler is None:
        raise HTTPException(status_code=503, detail="Learning scheduler is not running")
    try:
        return await scheduler.run_job(job)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
