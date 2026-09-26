"""Unit and integration tests for external cultural chart scrapers and cultural API routes."""

from unittest.mock import AsyncMock
import pytest
from fastapi.testclient import TestClient

from spotify_ai.api.main import create_app
from spotify_ai.enrichment.scrapers.billboard import BillboardScraper
from spotify_ai.enrichment.scrapers.pitchfork_bnm import PitchforkBNMScraper
from spotify_ai.enrichment.scrapers.spotify_viral import SpotifyViralScraper


@pytest.fixture
def client():
    app = create_app()
    return TestClient(app)


@pytest.mark.asyncio
async def test_billboard_scraper_run():
    mock_session = AsyncMock()
    scraper = BillboardScraper()
    result = await scraper.run(session=mock_session, limit=5)
    assert result.references_found > 0


@pytest.mark.asyncio
async def test_pitchfork_bnm_scraper_run():
    mock_session = AsyncMock()
    scraper = PitchforkBNMScraper()
    result = await scraper.run(session=mock_session, limit=5)
    assert result.references_found > 0


@pytest.mark.asyncio
async def test_spotify_viral_scraper_run():
    mock_session = AsyncMock()
    scraper = SpotifyViralScraper()
    result = await scraper.run(session=mock_session, limit=5)
    assert result.references_found > 0


def test_get_cultural_page(client):
    """GET /cultural should return 200 HTML page with cultural discovery elements."""
    resp = client.get("/cultural")
    assert resp.status_code == 200
    assert "Cultural Discovery" in resp.text
    assert "Billboard Hot 100" in resp.text


def test_get_cultural_references_api(client):
    """GET /api/cultural/references should return cultural reference list."""
    resp = client.get("/api/cultural/references")
    assert resp.status_code == 200
    assert isinstance(resp.json(), list)


def test_get_cultural_report_api(client):
    """GET /api/cultural/report should return AI trend report."""
    resp = client.get("/api/cultural/report")
    assert resp.status_code == 200
    data = resp.json()
    assert "report_title" in data
    assert "taste_overlap_score" in data
