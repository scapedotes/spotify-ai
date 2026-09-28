"""Analytics service, schemas, and query layer."""

from spotify_ai.analytics.schemas import (
    DailyTrend,
    DashboardSummary,
    GenreDistribution,
    HourlyPattern,
    LibraryCounts,
    LibraryGrid,
    LibraryPlaylist,
    ListeningStats,
    PlatformUsageItem,
    SearchResult,
    TopArtistResponse,
    TopTrackResponse,
    TotalStats,
)
from spotify_ai.analytics.service import AnalyticsService

__all__ = [
    "AnalyticsService",
    "DailyTrend",
    "DashboardSummary",
    "GenreDistribution",
    "HourlyPattern",
    "LibraryCounts",
    "LibraryGrid",
    "LibraryPlaylist",
    "ListeningStats",
    "PlatformUsageItem",
    "SearchResult",
    "TopArtistResponse",
    "TopTrackResponse",
    "TotalStats",
]
