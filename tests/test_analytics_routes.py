"""Tests for Analytics REST API routes."""

from datetime import date
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from spotify_ai.api.analytics_routes import router
from spotify_ai.analytics.schemas import (
    DailyTrend,
    DashboardSummary,
    GenreDistribution,
    HourlyPattern,
    ListeningStats,
    PeriodRange,
    PlatformUsageItem,
    SearchResult,
    TopArtistResponse,
    TopTrackResponse,
    TotalStats,
)


@pytest.fixture()
def client() -> TestClient:
    """Build a minimal FastAPI app with the analytics router."""
    app = FastAPI()
    app.state.db_available = True
    app.include_router(router)

    async def override_get_db():
        mock_session = AsyncMock()
        yield mock_session

    from spotify_ai.db.session import get_db

    app.dependency_overrides[get_db] = override_get_db
    return TestClient(app, raise_server_exceptions=False)


class TestAnalyticsRoutes:
    """Verify analytics REST API endpoints."""

    def test_get_top_artists(self, client: TestClient) -> None:
        with patch("spotify_ai.api.analytics_routes.AnalyticsService") as MockService:
            mock_service = MagicMock()
            mock_service.top_artists = AsyncMock(
                return_value=[
                    TopArtistResponse(name="The Weeknd", plays=150, hours=42.5),
                    TopArtistResponse(name="Daft Punk", plays=120, hours=35.0),
                ]
            )
            MockService.return_value = mock_service
            resp = client.get("/api/top-artists?period=30&limit=20")
            assert resp.status_code == 200
            data = resp.json()
            assert len(data) == 2
            assert data[0]["name"] == "The Weeknd"

    def test_get_top_artists_default_params(self, client: TestClient) -> None:
        with patch("spotify_ai.api.analytics_routes.AnalyticsService") as MockService:
            mock_service = MagicMock()
            mock_service.top_artists = AsyncMock(return_value=[])
            MockService.return_value = mock_service
            resp = client.get("/api/top-artists")
            assert resp.status_code == 200
            mock_service.top_artists.assert_awaited_once_with(period_days=30, limit=20)

    def test_get_top_tracks(self, client: TestClient) -> None:
        with patch("spotify_ai.api.analytics_routes.AnalyticsService") as MockService:
            mock_service = MagicMock()
            mock_service.top_tracks = AsyncMock(
                return_value=[
                    TopTrackResponse(
                        name="Blinding Lights",
                        artist_name="The Weeknd",
                        plays=200,
                        hours=15.0,
                    ),
                ]
            )
            MockService.return_value = mock_service
            resp = client.get("/api/top-tracks?period=30")
            assert resp.status_code == 200
            data = resp.json()
            assert len(data) == 1
            assert data[0]["name"] == "Blinding Lights"

    def test_get_stats(self, client: TestClient) -> None:
        with patch("spotify_ai.api.analytics_routes.AnalyticsService") as MockService:
            mock_service = MagicMock()
            mock_service.listening_stats = AsyncMock(
                return_value=ListeningStats(
                    total_plays=1000,
                    total_hours=120.5,
                    unique_artists=50,
                    unique_tracks=200,
                    period=PeriodRange(
                        from_date=date(2025, 1, 1),
                        to_date=date(2025, 12, 31),
                    ),
                )
            )
            MockService.return_value = mock_service
            resp = client.get("/api/stats?from_date=2025-01-01&to_date=2025-12-31")
            assert resp.status_code == 200
            data = resp.json()
            assert data["total_plays"] == 1000

    def test_get_stats_default_dates(self, client: TestClient) -> None:
        with patch("spotify_ai.api.analytics_routes.AnalyticsService") as MockService:
            mock_service = MagicMock()
            mock_service.listening_stats = AsyncMock(
                return_value=ListeningStats(
                    total_plays=0,
                    total_hours=0.0,
                    unique_artists=0,
                    unique_tracks=0,
                    period=PeriodRange(
                        from_date=date(2025, 1, 1),
                        to_date=date(2025, 1, 1),
                    ),
                )
            )
            MockService.return_value = mock_service
            resp = client.get("/api/stats")
            assert resp.status_code == 200

    def test_get_stats_invalid_date_range(self, client: TestClient) -> None:
        with patch("spotify_ai.api.analytics_routes.AnalyticsService") as MockService:
            MockService.return_value = MagicMock()
            resp = client.get("/api/stats?from_date=2025-12-31&to_date=2025-01-01")
            assert resp.status_code == 422

    def test_get_genres(self, client: TestClient) -> None:
        with patch("spotify_ai.api.analytics_routes.AnalyticsService") as MockService:
            mock_service = MagicMock()
            mock_service.genre_distribution = AsyncMock(
                return_value=[
                    GenreDistribution(genre="Pop", plays=300, percentage=60.0),
                    GenreDistribution(genre="Electronic", plays=200, percentage=40.0),
                ]
            )
            MockService.return_value = mock_service
            resp = client.get("/api/genres?period=30")
            assert resp.status_code == 200
            data = resp.json()
            assert len(data) == 2

    def test_get_hourly_patterns(self, client: TestClient) -> None:
        with patch("spotify_ai.api.analytics_routes.AnalyticsService") as MockService:
            mock_service = MagicMock()
            mock_service.hourly_patterns = AsyncMock(
                return_value=[
                    HourlyPattern(hour=20, plays=150),
                ]
            )
            MockService.return_value = mock_service
            resp = client.get("/api/patterns/hourly")
            assert resp.status_code == 200
            data = resp.json()
            assert len(data) == 1
            assert data[0]["hour"] == 20

    def test_get_daily_trend(self, client: TestClient) -> None:
        with patch("spotify_ai.api.analytics_routes.AnalyticsService") as MockService:
            mock_service = MagicMock()
            mock_service.daily_trend = AsyncMock(
                return_value=[
                    DailyTrend(
                        date=date(2025, 1, 15),
                        plays=50,
                        hours=3.2,
                        skip_rate=0.1,
                    ),
                ]
            )
            MockService.return_value = mock_service
            resp = client.get("/api/trends/daily?days=30")
            assert resp.status_code == 200
            data = resp.json()
            assert len(data) == 1

    def test_get_platform_breakdown(self, client: TestClient) -> None:
        with patch("spotify_ai.api.analytics_routes.AnalyticsService") as MockService:
            mock_service = MagicMock()
            mock_service.platform_breakdown = AsyncMock(
                return_value=[
                    PlatformUsageItem(platform="spotify", plays=800, hours=100.0),
                ]
            )
            MockService.return_value = mock_service
            resp = client.get("/api/platforms")
            assert resp.status_code == 200
            data = resp.json()
            assert data[0]["platform"] == "spotify"

    def test_get_dashboard_summary(self, client: TestClient) -> None:
        with patch("spotify_ai.api.analytics_routes.AnalyticsService") as MockService:
            mock_service = MagicMock()
            mock_service.dashboard_summary = AsyncMock(
                return_value=DashboardSummary(
                    top_artists=[],
                    top_tracks=[],
                    total_stats=TotalStats(
                        total_plays=5000,
                        total_hours=600.0,
                        timespan_years=2.5,
                        unique_artists=100,
                        unique_tracks=500,
                        avg_daily_plays=5.5,
                    ),
                    hourly_patterns=[],
                    platform_breakdown=[],
                    recent_trend=[],
                )
            )
            MockService.return_value = mock_service
            resp = client.get("/api/summary")
            assert resp.status_code == 200
            data = resp.json()
            assert data["total_stats"]["total_plays"] == 5000

    def test_search_tracks(self, client: TestClient) -> None:
        with patch("spotify_ai.api.analytics_routes.AnalyticsService") as MockService:
            mock_service = MagicMock()
            mock_service.search_catalog = AsyncMock(
                return_value=[
                    SearchResult(
                        id=1,
                        name="Blinding Lights",
                        kind="track",
                        artist_name="The Weeknd",
                        subtitle="The Weeknd",
                        display="The Weeknd -- Blinding Lights",
                    ),
                ]
            )
            MockService.return_value = mock_service
            resp = client.get("/api/search?q=blinding")
            assert resp.status_code == 200
            data = resp.json()
            assert len(data) == 1
            assert data[0]["name"] == "Blinding Lights"
            assert data[0]["kind"] == "track"

    def test_search_tracks_empty_query(self, client: TestClient) -> None:
        with patch("spotify_ai.api.analytics_routes.AnalyticsService") as MockService:
            MockService.return_value = MagicMock()
            resp = client.get("/api/search")
            assert resp.status_code == 422
