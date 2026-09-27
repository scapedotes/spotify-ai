"""Server-rendered pages — Jinja2 + HTMX.

The templates in ``web/templates`` are the application's user interface, but
they were shipped without anything that renders them: they extend
``base.html``, read their data from :class:`AnalyticsService` and refresh in
place with HTMX. This module is that missing layer — one route per page, plus
the fragment endpoints the templates point at with ``hx-get``.

Layout::

    GET /                     dashboard (the page the sidebar links to)
    GET /chat|/insights|/recommend|/memory|/explore|/visualizer
    GET /cultural|/compatibility|/quiz|/system-status

    GET /dashboard/stats-bar        fragment: lifetime totals
    GET /dashboard/streak           fragment: current/longest streak
    GET /dashboard/top-artists      fragment: ranked artists
    GET /dashboard/top-tracks       fragment: ranked tracks
    GET /dashboard/genres           fragment: genre distribution
    GET /dashboard/daily-trend      fragment: daily plays line chart
    GET /explore/chart              fragment: bar | line | heatmap

Every page renders the degraded banner (``db_offline``) instead of a 500 when
the database is unreachable, matching the API's degrade policy.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from jinja2 import Environment, FileSystemLoader
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.analytics.schemas import (
    DashboardSummary,
    InsightsSummary,
    TotalStats,
)
from spotify_ai.analytics.service import AnalyticsService
from spotify_ai.config.settings import Settings
from spotify_ai.db.session import get_db

log = logging.getLogger(__name__)

_TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"

# ``jinja2.ext.do`` is required: the chart partials build SVG path strings with
# ``{% do parts.append(...) %}``. Starlette's Jinja2Templates no longer forwards
# Environment options, so the environment is built here and handed over.
_jinja_env = Environment(
    loader=FileSystemLoader(str(_TEMPLATES_DIR)),
    extensions=["jinja2.ext.do"],
    autoescape=True,
)
templates = Jinja2Templates(env=_jinja_env)

router = APIRouter(tags=["pages"])

_settings = Settings()

_EMPTY_TOTAL_STATS = TotalStats(
    total_plays=0,
    total_hours=0.0,
    timespan_years=0.0,
    unique_artists=0,
    unique_tracks=0,
    avg_daily_plays=0.0,
)


def get_service(db: AsyncSession = Depends(get_db)) -> AnalyticsService:
    """FastAPI dependency — the analytics service backing every page."""
    return AnalyticsService(db, data_anchor_date=_settings.effective_data_anchor_date())


ServiceDep = Depends(get_service)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _db_offline(request: Request) -> bool:
    """Whether the lifespan probe failed to reach the database."""
    return not getattr(request.app.state, "db_available", False)


def _render(
    request: Request,
    template: str,
    context: dict[str, Any] | None = None,
    *,
    status_code: int = 200,
) -> HTMLResponse:
    ctx = dict(context or {})
    ctx.setdefault("db_offline", _db_offline(request))
    return templates.TemplateResponse(request, template, ctx, status_code=status_code)


async def _safe(
    request: Request,
    call: Callable[[], Awaitable[Any]],
    fallback: Any,
    *,
    what: str,
) -> Any:
    """Run an analytics query, falling back to *fallback* on any failure.

    A page must never 500 because one aggregate query timed out or the
    database dropped: it renders with empty data and the degraded banner.

    When the startup probe already failed (``db_available`` is False) the query
    is skipped entirely rather than attempted and caught: there is no point
    holding a request open on a database we know is unreachable.
    """
    if _db_offline(request):
        return fallback
    try:
        return await call()
    except Exception as exc:  # noqa: BLE001
        log.warning("page query %s failed (%s) — rendering empty", what, exc)
        return fallback


def _empty_dashboard() -> DashboardSummary:
    return DashboardSummary(
        top_artists=[],
        top_tracks=[],
        total_stats=_EMPTY_TOTAL_STATS,
        hourly_patterns=[],
        platform_breakdown=[],
        recent_trend=[],
    )


def _empty_insights() -> InsightsSummary:
    return InsightsSummary(
        total_stats=_EMPTY_TOTAL_STATS,
        monthly_trend=[],
        day_of_week=[],
        platform_breakdown=[],
        overall_skip_rate=None,
        top_artists_all_time=[],
        top_tracks_all_time=[],
    )


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------


@router.get("/demo/components", response_class=HTMLResponse, include_in_schema=False)
async def page_components(request: Request, theme: str = "dark") -> HTMLResponse:
    """Component gallery for the B-1 token/component set.

    Renders every ``ui-*`` component over both themes so a browser (and the
    design review) can see the whole vocabulary at once.  ``?theme=`` picks
    the palette; anything other than ``dark``/``light`` falls back to dark.
    """
    current = theme if theme in ("dark", "light") else "dark"
    return _render(request, "components.html", {"theme": current})


@router.get("/", response_class=HTMLResponse, include_in_schema=False)
async def page_dashboard(
    request: Request, service: AnalyticsService = ServiceDep
) -> HTMLResponse:
    """Analytics dashboard — lifetime totals, rankings and recent trend."""
    data = await _safe(
        request, service.dashboard_summary, _empty_dashboard(), what="dashboard_summary"
    )
    return _render(request, "dashboard.html", {"data": data, "period": 30})


@router.get("/dashboard", response_class=HTMLResponse, include_in_schema=False)
async def page_dashboard_alias(
    request: Request, service: AnalyticsService = ServiceDep
) -> HTMLResponse:
    """Alias for ``/`` — the sidebar's Dashboard link uses the root path."""
    return await page_dashboard(request, service)


@router.get("/chat", response_class=HTMLResponse, include_in_schema=False)
async def page_chat(request: Request) -> HTMLResponse:
    """Conversational analytics — the page talks to ``/api/chat/*``."""
    return _render(request, "chat.html")


@router.get("/favicon.ico", include_in_schema=False)
async def favicon() -> RedirectResponse:
    """Browsers ask for this even when the page declares an SVG icon.

    Without it every page logs a 404 in the console, which buries the real
    errors.  The declared icon is ``/static/favicon.svg``; this only catches
    clients that still probe the legacy path.
    """
    return RedirectResponse("/static/favicon.svg", status_code=307)


@router.get("/insights", response_class=HTMLResponse, include_in_schema=False)
async def page_insights(
    request: Request, service: AnalyticsService = ServiceDep
) -> HTMLResponse:
    """Lifetime insights: monthly trend, day-of-week, platforms, skip rate."""
    data = await _safe(
        request, service.insights_summary, _empty_insights(), what="insights_summary"
    )
    return _render(request, "insights.html", {"data": data})


@router.get("/recommend", response_class=HTMLResponse, include_in_schema=False)
async def page_recommend(request: Request) -> HTMLResponse:
    """Recommendation workbench — backed by ``/api/ui/recommend/*``."""
    return _render(request, "recommend.html")


@router.get("/memory", response_class=HTMLResponse, include_in_schema=False)
async def page_memory(request: Request) -> HTMLResponse:
    """RAG memory browser — backed by ``/api/memory``."""
    return _render(request, "memory.html")


@router.get("/explore", response_class=HTMLResponse, include_in_schema=False)
async def page_explore(
    request: Request,
    service: AnalyticsService = ServiceDep,
    chart_type: str = Query("bar", pattern="^(bar|line|heatmap)$"),
    period: int = Query(365, ge=1, le=3650),
) -> HTMLResponse:
    """Interactive explorer: pick a chart type and a trailing period."""
    chart_data = await _chart_data(request, service, chart_type, period)
    context: dict[str, Any] = {
        "chart_type": chart_type,
        "period": period,
        "chart_data": chart_data,
        "artists": await _safe(
            request,
            lambda: service.top_artists(period_days=3650, limit=50),
            [],
            what="explore_artists",
        ),
        "genres": await _safe(
            request,
            lambda: service.genre_distribution(period_days=period),
            [],
            what="explore_genres",
        ),
        "platforms": await _safe(
            request, service.platform_breakdown, [], what="explore_platforms"
        ),
    }
    return _render(request, "explore.html", context)


@router.get("/visualizer", response_class=HTMLResponse, include_in_schema=False)
async def page_visualizer(request: Request) -> HTMLResponse:
    """Audio visualiser — samples tracks via ``/api/visualizer/sample-tracks``."""
    return _render(request, "visualizer.html")


@router.get("/cultural", response_class=HTMLResponse, include_in_schema=False)
async def page_cultural(request: Request) -> HTMLResponse:
    """External cultural discovery — backed by ``/api/cultural/*``."""
    return _render(request, "cultural.html")


@router.get("/compatibility", response_class=HTMLResponse, include_in_schema=False)
async def page_compatibility(request: Request) -> HTMLResponse:
    """Taste compatibility / blend — backed by ``/api/compatibility/*``."""
    return _render(request, "compatibility.html")


@router.get("/quiz", response_class=HTMLResponse, include_in_schema=False)
async def page_quiz(request: Request) -> HTMLResponse:
    """Vibe quiz — backed by ``/api/quiz/*``."""
    return _render(request, "quiz.html")


@router.get("/system-status", response_class=HTMLResponse, include_in_schema=False)
async def page_system_status(request: Request) -> HTMLResponse:
    """Observability page — polls ``/api/system/status`` for live telemetry."""
    return _render(request, "system_status.html")


# ---------------------------------------------------------------------------
# HTMX fragments (dashboard)
# ---------------------------------------------------------------------------


@router.get(
    "/dashboard/stats-bar", response_class=HTMLResponse, include_in_schema=False
)
async def fragment_stats_bar(
    request: Request, service: AnalyticsService = ServiceDep
) -> HTMLResponse:
    """Lifetime totals — swapped in every 30 s by the dashboard."""
    stats = await _safe(
        request, service.total_stats, _EMPTY_TOTAL_STATS, what="stats_bar"
    )
    return _render(request, "partials/_stats_bar.html", {"stats": stats})


@router.get("/dashboard/streak", response_class=HTMLResponse, include_in_schema=False)
async def fragment_streak(
    request: Request, service: AnalyticsService = ServiceDep
) -> HTMLResponse:
    """Current and longest listening streak."""
    streak = await _safe(request, service.streak, None, what="streak")
    return _render(request, "partials/_streak.html", {"streak": streak})


@router.get(
    "/dashboard/top-artists", response_class=HTMLResponse, include_in_schema=False
)
async def fragment_top_artists(
    request: Request,
    service: AnalyticsService = ServiceDep,
    period: int = Query(30, ge=1, le=3650),
    limit: int = Query(10, ge=1, le=100),
) -> HTMLResponse:
    """Ranked artists over a trailing period."""
    artists = await _safe(
        request,
        lambda: service.top_artists(period_days=period, limit=limit),
        [],
        what="top_artists",
    )
    return _render(
        request, "partials/_top_artists.html", {"artists": artists, "period": period}
    )


@router.get(
    "/dashboard/top-tracks", response_class=HTMLResponse, include_in_schema=False
)
async def fragment_top_tracks(
    request: Request,
    service: AnalyticsService = ServiceDep,
    period: int = Query(30, ge=1, le=3650),
    limit: int = Query(10, ge=1, le=100),
) -> HTMLResponse:
    """Ranked tracks over a trailing period."""
    tracks = await _safe(
        request,
        lambda: service.top_tracks(period_days=period, limit=limit),
        [],
        what="top_tracks",
    )
    return _render(
        request, "partials/_top_tracks.html", {"tracks": tracks, "period": period}
    )


@router.get("/dashboard/genres", response_class=HTMLResponse, include_in_schema=False)
async def fragment_genres(
    request: Request,
    service: AnalyticsService = ServiceDep,
    period: int = Query(30, ge=1, le=3650),
) -> HTMLResponse:
    """Genre distribution over a trailing period.

    The period must be forwarded: the chart is meaningless at the 30-day
    default when recent listening is quiet (a handful of plays makes one
    genre look dominant), and the surrounding dashboard is usually showing a
    longer window.
    """
    genres = await _safe(
        request,
        lambda: service.genre_distribution(period_days=period),
        [],
        what="genres",
    )
    return _render(
        request, "partials/_genres.html", {"genres": genres, "period": period}
    )


@router.get(
    "/dashboard/daily-trend", response_class=HTMLResponse, include_in_schema=False
)
async def fragment_daily_trend(
    request: Request,
    service: AnalyticsService = ServiceDep,
    days: int = Query(30, ge=1, le=365),
) -> HTMLResponse:
    """Daily play counts for the last *days* days."""
    trend = await _safe(
        request, lambda: service.daily_trend(days=days), [], what="daily_trend"
    )
    return _render(
        request, "partials/_daily_trend.html", {"trend": trend, "days": days}
    )


# ---------------------------------------------------------------------------
# HTMX fragments (explore)
# ---------------------------------------------------------------------------


async def _chart_data(
    request: Request, service: AnalyticsService, chart_type: str, period: int
) -> list[Any]:
    """Resolve the series backing an explore chart type.

    ``bar`` charts top tracks, ``line`` charts daily plays, ``heatmap`` charts
    plays per hour of day (which is a lifetime aggregate, not a period window).
    """
    if chart_type == "bar":
        return await _safe(
            request,
            lambda: service.top_tracks(period_days=period, limit=20),
            [],
            what="explore_bar",
        )
    if chart_type == "line":
        return await _safe(
            request, lambda: service.daily_trend(days=period), [], what="explore_line"
        )
    return await _safe(request, service.hourly_patterns, [], what="explore_heatmap")


@router.get("/explore/chart", response_class=HTMLResponse, include_in_schema=False)
async def fragment_explore_chart(
    request: Request,
    service: AnalyticsService = ServiceDep,
    chart_type: str = Query("bar", pattern="^(bar|line|heatmap)$"),
    period: int = Query(365, ge=1, le=3650),
    artist: str | None = Query(None),
    genre: str | None = Query(None),
    platform: str | None = Query(None),
) -> HTMLResponse:
    """Swappable chart fragment.

    The explorer's filter selects post ``artist``/``genre``/``platform``; the
    aggregates behind this fragment do not support per-dimension filtering yet,
    so the values are accepted (the UI sends them with ``hx-include``) and
    ignored rather than silently changing the series.
    """
    chart_data = await _chart_data(request, service, chart_type, period)
    return _render(
        request,
        "partials/_explore_chart.html",
        {
            "chart_type": chart_type,
            "period": period,
            "chart_data": chart_data,
            "filters": {"artist": artist, "genre": genre, "platform": platform},
        },
    )
