"""The endpoints an operator (or a scraper) uses — roadmap I-13.

``GET /metrics``
    Counters and latency histograms in the Prometheus text exposition format.
    Every family is declared at import, so a dashboard built against an empty
    registry still sees its series before the first request arrives.

``GET /api/system/traces``
    The correlation ids of the most recent requests, newest first — the index a
    person needs to find the request an alert was about.

``GET /api/system/trace/{correlation_id}``
    Everything recorded about one request: its spans, grouped into the stages the
    roadmap names (web → chat → query → LLM), with the durations and the facts
    each stage learned.  ``404`` when nothing was recorded, because an empty
    answer and an unknown id are different things.

Where these live in the deployment
----------------------------------
``/metrics`` is served by the app, and the app's session gate (``api/session.py``)
applies to it like any other path: with the gate off (the local default) it
answers a bare ``curl``; with the gate on it needs ``X-API-Key`` or a session
cookie.  ``SESSION_EXEMPT_PATHS`` is asserted exactly by
``tests/test_session_auth.py`` precisely so that adding a surface to it is a
decision somebody makes on purpose.  Pointing a scraper at ``/metrics`` — and
deciding how it authenticates — is the owner's deployment step; this item builds
the emission and says so rather than quietly widening the gate.
"""

import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Response

from spotify_ai.observability.metrics import (
    PROMETHEUS_CONTENT_TYPE,
    global_metrics,
)
from spotify_ai.observability.tracing import global_traces

logger = logging.getLogger(__name__)

router = APIRouter(tags=["observability"])

#: Ceiling on a trace listing, so one call cannot dump the whole ring.
MAX_RECENT = 200


@router.get(
    "/metrics",
    summary="Prometheus metrics: request counts and latencies",
    response_class=Response,
    include_in_schema=False,
)
async def metrics() -> Response:
    """Every counter and latency histogram this process publishes."""
    return Response(content=global_metrics.render(), media_type=PROMETHEUS_CONTENT_TYPE)


@router.get("/api/system/traces", summary="Correlation ids of recent requests")
async def recent_traces(
    limit: int = Query(20, ge=1, le=MAX_RECENT),
) -> dict[str, Any]:
    """The newest request ids, so a trace can be found without guessing."""
    ids = global_traces.recent_correlation_ids(limit=limit)
    return {
        "count": len(ids),
        "returned": len(ids),
        "correlation_ids": ids,
        "spans_held": len(global_traces),
    }


@router.get(
    "/api/system/trace/{correlation_id}",
    summary="Every span recorded for one correlation id",
)
async def trace(correlation_id: str) -> dict[str, Any]:
    """One request, traced: web → chat → query → LLM, all under this id."""
    found = global_traces.trace(correlation_id)
    if found is None:
        raise HTTPException(
            status_code=404,
            detail=(
                "no spans recorded for that correlation id (spans are kept in "
                "process, for the most recent requests only)"
            ),
        )
    return found
