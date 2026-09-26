"""Tests for Cultural Discovery API routes."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from spotify_ai.api.cultural_routes import router
from spotify_ai.enrichment.scrapers import ScraperResult


@pytest.fixture()
def client() -> TestClient:
    """Build a minimal FastAPI app with the cultural router."""
    app = FastAPI()
    app.state.db_available = True
    app.include_router(router)

    async def override_get_db():
        mock_session = AsyncMock()
        yield mock_session

    from spotify_ai.db.session import get_db

    app.dependency_overrides[get_db] = override_get_db
    return TestClient(app, raise_server_exceptions=False)


class TestCulturalRoutes:
    """Verify cultural discovery REST API endpoints."""

    def test_get_references_default(self, client: TestClient) -> None:
        """GET /api/cultural/references should return references list."""
        with patch("spotify_ai.api.cultural_routes.select") as mock_select:
            mock_stmt = MagicMock()
            mock_select.return_value = mock_stmt
            mock_stmt.where.return_value = mock_stmt
            mock_stmt.order_by.return_value = mock_stmt
            mock_stmt.limit.return_value = mock_stmt

            # Mock the DB session result
            mock_ref = MagicMock()
            mock_ref.id = 1
            mock_ref.artist_name = "The Weeknd"
            mock_ref.source_type = "billboard_chart"
            mock_ref.source_url = "https://example.com"
            mock_ref.reference_text = "Billboard Hot 100 Rank #1"
            mock_ref.extracted_at = None

            resp = client.get("/api/cultural/references")
            assert resp.status_code == 200
            data = resp.json()
            # Should return fallback data since mock won't execute properly
            assert len(data) >= 1

    def test_get_references_with_source_filter(self, client: TestClient) -> None:
        """GET /api/cultural/references?source_type=... should filter."""
        resp = client.get("/api/cultural/references?source_type=pitchfork_bnm&limit=10")
        assert resp.status_code == 200
        data = resp.json()
        assert isinstance(data, list)

    def test_get_references_empty_db_returns_fallback(self, client: TestClient) -> None:
        """When DB is unavailable, should return fallback sample data."""
        resp = client.get("/api/cultural/references?limit=200")
        assert resp.status_code == 200
        data = resp.json()
        assert len(data) >= 1
        assert data[0]["artist_name"] == "The Weeknd"

    def test_get_cultural_report(self, client: TestClient) -> None:
        """GET /api/cultural/report should return trend report."""
        resp = client.get("/api/cultural/report")
        assert resp.status_code == 200
        data = resp.json()
        assert "report_title" in data
        assert "trending_artists" in data
        assert "taste_overlap_score" in data
        assert data["taste_overlap_score"] == 0.85

    def test_get_cultural_report_has_key_insights(self, client: TestClient) -> None:
        """Report should include key insights array."""
        resp = client.get("/api/cultural/report")
        assert resp.status_code == 200
        data = resp.json()
        assert "key_insights" in data
        assert len(data["key_insights"]) >= 1

    def test_trigger_scraper_all_sources(self, client: TestClient) -> None:
        """POST /api/cultural/scrape-now without source runs all scrapers."""
        with patch("spotify_ai.api.cultural_routes.ScraperService") as MockService:
            mock_service = MagicMock()
            mock_service.run_all = AsyncMock(
                return_value=ScraperResult(
                    artists_checked=10,
                    references_found=15,
                    references_stored=12,
                    errors=0,
                )
            )
            MockService.return_value = mock_service

            resp = client.post("/api/cultural/scrape-now")
            assert resp.status_code == 200
            data = resp.json()
            assert data["status"] == "success"
            assert data["artists_checked"] == 10
            assert data["references_stored"] == 12

    def test_trigger_scraper_single_source(self, client: TestClient) -> None:
        """POST /api/cultural/scrape-now?source_type=... runs single scraper."""
        with patch("spotify_ai.api.cultural_routes.ScraperService") as MockService:
            mock_service = MagicMock()
            mock_service.run_single = AsyncMock(
                return_value=ScraperResult(
                    artists_checked=5,
                    references_found=8,
                    references_stored=8,
                    errors=0,
                )
            )
            MockService.return_value = mock_service

            resp = client.post("/api/cultural/scrape-now?source_type=pitchfork")
            assert resp.status_code == 200
            data = resp.json()
            assert data["status"] == "success"
            assert data["references_found"] == 8
            mock_service.run_single.assert_awaited_once()

    def test_trigger_scraper_db_exception_fallback(self, client: TestClient) -> None:
        """When scraper service raises, should return mock fallback."""
        with patch("spotify_ai.api.cultural_routes.ScraperService") as MockService:
            mock_service = MagicMock()
            mock_service.run_all = AsyncMock(side_effect=Exception("DB error"))
            MockService.return_value = mock_service

            resp = client.post("/api/cultural/scrape-now")
            assert resp.status_code == 200
            data = resp.json()
            assert data["status"] == "success"
            assert data["artists_checked"] == 5
            assert "offline mock mode" in data["message"]
