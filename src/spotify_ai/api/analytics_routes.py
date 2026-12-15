"""FastAPI router exposing the AnalyticsService as a REST API.

All endpoints return Pydantic response models and expect an ``AsyncSession``
injected via FastAPI dependency injection.
"""

import csv
from datetime import date
from io import StringIO
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.analytics.schemas import (
    DailyTrend,
    DashboardSummary,
    GenreDistribution,
    HourlyPattern,
    ListeningStats,
    PlatformFamilyItem,
    PlatformUsageItem,
    SearchResult,
    TopArtistResponse,
    TopTrackResponse,
)
from spotify_ai.analytics.service import AnalyticsService
from spotify_ai.services.period import DEFAULT_PERIOD, parse_period, resolve_period

from spotify_ai.config import Settings
from spotify_ai.db.session import get_db
from spotify_ai.api.degrade_policy import degrade


def _days(period: str | int | None) -> int:
    """The window in days, resolved by the one table in :mod:`spotify_ai.services.period`.

    The API accepts the same five values as every other surface - a slug (``90d``) or a day count
    (``90``) - and an unrecognised value resolves to the default instead of a 422, so a client with
    a stale link still gets numbers (C-1).
    """
    return parse_period(period)[0].days


router = APIRouter(prefix="/api", tags=["analytics"])

_settings = Settings()


# ---------------------------------------------------------------------------
# Dependency shortcut
# ---------------------------------------------------------------------------


def _service(db: AsyncSession = Depends(get_db)) -> AnalyticsService:
    """FastAPI dependency: build an ``AnalyticsService`` from the DB session."""
    return AnalyticsService(db, data_anchor_date=_settings.effective_data_anchor_date())


SessionDep = Depends(get_db)
ServiceDep = Depends(_service)


# ---------------------------------------------------------------------------
# GET /api/top-artists
# ---------------------------------------------------------------------------


@router.get(
    "/top-artists",
    response_model=list[TopArtistResponse],
    summary="Top artists for a trailing period",
)
@degrade(backend_name="analytics")
async def get_top_artists(
    service: AnalyticsService = ServiceDep,
    period: str = Query(
        default=DEFAULT_PERIOD.slug,
        description="Trailing window: one of 7d/30d/90d/1y/all, or a day count",
    ),
    limit: int = Query(default=20, ge=1, le=100, description="Max results"),
) -> list[TopArtistResponse]:
    """Return artists ranked by play count over the last *period* days."""
    return await service.top_artists(period_days=_days(period), limit=limit)


# ---------------------------------------------------------------------------
# GET /api/top-tracks
# ---------------------------------------------------------------------------


@router.get(
    "/top-tracks",
    response_model=list[TopTrackResponse],
    summary="Top tracks for a trailing period",
)
@degrade(backend_name="analytics")
async def get_top_tracks(
    service: AnalyticsService = ServiceDep,
    period: str = Query(
        default=DEFAULT_PERIOD.slug,
        description="Trailing window: one of 7d/30d/90d/1y/all, or a day count",
    ),
    limit: int = Query(default=20, ge=1, le=100, description="Max results"),
) -> list[TopTrackResponse]:
    """Return tracks ranked by play count over the last *period* days."""
    return await service.top_tracks(period_days=_days(period), limit=limit)


# ---------------------------------------------------------------------------
# GET /api/stats
# ---------------------------------------------------------------------------


@router.get(
    "/stats",
    response_model=ListeningStats,
    summary="Aggregated listening stats for a date range",
)
@degrade(backend_name="analytics")
async def get_stats(
    service: AnalyticsService = ServiceDep,
    from_date: Annotated[
        str | None, Query(description="Start date (ISO, inclusive)")
    ] = None,
    to_date: Annotated[
        str | None, Query(description="End date (ISO, inclusive)")
    ] = None,
) -> ListeningStats:
    """Return plays, hours, unique artists/tracks for an arbitrary date range.

    Defaults to the trailing 30 days when neither *from_date* nor *to_date*
    is provided.
    """
    today = date.today()
    fd = date.fromisoformat(from_date) if from_date else today.replace(day=1)
    td = date.fromisoformat(to_date) if to_date else today

    if fd > td:
        raise HTTPException(
            status_code=422,
            detail=f"from_date ({fd}) must not be after to_date ({td})",
        )
    return await service.listening_stats(from_date=fd, to_date=td)


# ---------------------------------------------------------------------------
# GET /api/genres
# ---------------------------------------------------------------------------


@router.get(
    "/genres",
    response_model=list[GenreDistribution],
    summary="Genre distribution for a trailing period",
)
@degrade(backend_name="analytics")
async def get_genres(
    service: AnalyticsService = ServiceDep,
    period: str = Query(
        default=DEFAULT_PERIOD.slug,
        description="Trailing window: one of 7d/30d/90d/1y/all, or a day count",
    ),
) -> list[GenreDistribution]:
    """Return play counts broken down by genre tag."""
    return await service.genre_distribution(period_days=_days(period))


# ---------------------------------------------------------------------------
# GET /api/patterns/hourly
# ---------------------------------------------------------------------------


@router.get(
    "/patterns/hourly",
    response_model=list[HourlyPattern],
    summary="Hourly listening patterns",
)
@degrade(backend_name="analytics")
async def get_hourly_patterns(
    service: AnalyticsService = ServiceDep,
) -> list[HourlyPattern]:
    """Return listening volume per hour-of-day across all platforms."""
    return await service.hourly_patterns()


# ---------------------------------------------------------------------------
# GET /api/trends/daily
# ---------------------------------------------------------------------------


@router.get(
    "/trends/daily",
    response_model=list[DailyTrend],
    summary="Daily listening trend",
)
@degrade(backend_name="analytics")
async def get_daily_trend(
    service: AnalyticsService = ServiceDep,
    days: int = Query(default=30, ge=1, le=3650, description="Trailing days"),
) -> list[DailyTrend]:
    """Return daily plays, hours, and skip rates over the trailing *days*."""
    return await service.daily_trend(days=days)


# ---------------------------------------------------------------------------
# GET /api/platforms
# ---------------------------------------------------------------------------


@router.get(
    "/platforms",
    response_model=list[PlatformUsageItem],
    summary="Platform usage breakdown",
)
@degrade(backend_name="analytics")
async def get_platform_breakdown(
    service: AnalyticsService = ServiceDep,
) -> list[PlatformUsageItem]:
    """Return aggregate listening metrics per platform."""
    return await service.platform_breakdown()


@router.get(
    "/platforms/families",
    response_model=list[PlatformFamilyItem],
    summary="Platform usage grouped into device families",
)
@degrade(backend_name="analytics")
async def get_platform_families(
    service: AnalyticsService = ServiceDep,
) -> list[PlatformFamilyItem]:
    """Return platform usage grouped into normalized families with raw devices."""
    return await service.platform_families()


# ---------------------------------------------------------------------------
# GET /api/summary
# ---------------------------------------------------------------------------


@router.get(
    "/summary",
    response_model=DashboardSummary,
    summary="Dashboard summary — combined stats for the overview page",
)
@degrade(backend_name="analytics")
async def get_dashboard_summary(
    service: AnalyticsService = ServiceDep,
) -> DashboardSummary:
    """Combine top artists, top tracks, lifetime totals, hourly patterns,
    platform breakdown, and 30-day trend into a single response.

    This is the primary endpoint for the dashboard frontend.
    """
    return await service.dashboard_summary()


# ---------------------------------------------------------------------------
# GET /api/search
# ---------------------------------------------------------------------------


@router.get(
    "/search",
    response_model=list[SearchResult],
    summary="Search tracks, artists, albums and playlists",
)
@degrade(backend_name="analytics")
async def search_catalog(
    service: AnalyticsService = ServiceDep,
    q: str = Query(..., min_length=1, description="Search query"),
    limit: int = Query(default=20, ge=1, le=100, description="Max results"),
) -> list[SearchResult]:
    """One ranked search across tracks, artists, albums and playlists (E-9).

    Ranked by match quality first — an exact title match outranks a title
    prefix, which outranks a substring — then by kind, popularity and name.
    The library header (``insights.html``) is the caller.
    """
    return await service.search_catalog(query=q, limit=limit)


# ---------------------------------------------------------------------------
# GET /api/export?format=csv&period=365&limit=100
# ---------------------------------------------------------------------------


@router.get(
    "/export",
    response_class=StreamingResponse,
    include_in_schema=False,
)
@degrade(backend_name="analytics")
async def export_csv(
    service: AnalyticsService = ServiceDep,
    format: str = Query(default="csv", pattern="^(csv)$"),
    period: str = Query(
        default=resolve_period("1y").slug,
        description="Trailing window: one of 7d/30d/90d/1y/all, or a day count",
    ),
    limit: int = Query(default=100, ge=1, le=1000, description="Max results"),
) -> StreamingResponse:
    """Export raw play history as CSV."""
    if format == "csv":
        # Create a StringIO object to act as an in-memory text file
        output = StringIO()
        writer = csv.writer(output)

        # Write header
        writer.writerow(["track_name", "artist_name", "platform", "played_at"])

        # Fetch data
        records = await service.export_history(period_days=_days(period), limit=limit)
        for record in records:
            writer.writerow(
                [
                    record.track_name,
                    record.artist_name,
                    record.platform,
                    record.played_at.isoformat(),
                ]
            )

        # Prepare the response
        output.seek(0)
        return StreamingResponse(
            iter([output.getvalue()]),
            media_type="text/csv",
            headers={"Content-Disposition": "attachment; filename=history.csv"},
        )
    else:
        raise HTTPException(status_code=400, detail="Unsupported format")
