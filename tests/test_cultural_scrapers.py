"""Unit and integration tests for external cultural chart scrapers and cultural API routes."""

from unittest.mock import AsyncMock
import pytest
from fastapi.testclient import TestClient

from spotify_ai.api.main import create_app
from spotify_ai.enrichment.scrapers.billboard import BillboardScraper
from spotify_ai.enrichment.scrapers.pitchfork_bnm import PitchforkBNMScraper
from spotify_ai.enrichment.scrapers.spotify_viral import SpotifyViralScraper


@pytest.fixture
def client(monkeypatch):
    # A developer .env carrying API_KEY would 401 these requests; pin it empty.
    monkeypatch.setenv("API_KEY", "")
    app = create_app()
    return TestClient(app)


def _feed_response(body: str, status_code: int = 200):
    """Build a stub httpx response carrying *body* as RSS XML."""
    resp = AsyncMock()
    resp.status_code = status_code
    resp.text = body
    return resp


_SAMPLE_RSS = """<?xml version="1.0"?>
<rss version="2.0"><channel>
  <item><title>Aphex Twin - Blackbox Life Recorder</title>
        <link>https://example.test/one</link></item>
  <item><title>Boards of Canada - Roygbiv</title>
        <link>https://example.test/two</link></item>
</channel></rss>"""


def _scraper_with_feed(scraper, body: str, status_code: int = 200):
    """Attach a stubbed HTTP client returning *body* to *scraper*."""
    client = AsyncMock()
    client.get = AsyncMock(return_value=_feed_response(body, status_code))
    scraper._client = AsyncMock(return_value=client)
    return scraper


@pytest.mark.asyncio
async def test_billboard_scraper_parses_feed():
    mock_session = AsyncMock()
    mock_session.execute = AsyncMock(return_value=AsyncMock(fetchone=lambda: None))
    scraper = _scraper_with_feed(BillboardScraper(), _SAMPLE_RSS)
    result = await scraper.run(session=mock_session, limit=5)
    assert result.references_found > 0
    assert result.references_stored > 0


@pytest.mark.asyncio
async def test_pitchfork_bnm_scraper_parses_feed():
    mock_session = AsyncMock()
    mock_session.execute = AsyncMock(return_value=AsyncMock(fetchone=lambda: None))
    scraper = _scraper_with_feed(PitchforkBNMScraper(), _SAMPLE_RSS)
    result = await scraper.run(session=mock_session, limit=5)
    assert result.references_found > 0
    assert result.references_stored > 0


@pytest.mark.asyncio
async def test_billboard_outage_stores_nothing():
    """An unreachable feed must report an error, never fabricate rows."""
    mock_session = AsyncMock()
    scraper = _scraper_with_feed(BillboardScraper(), "", status_code=503)
    result = await scraper.run(session=mock_session, limit=5)
    assert result.references_found == 0
    assert result.references_stored == 0
    assert result.errors >= 1
    mock_session.execute.assert_not_called()


@pytest.mark.asyncio
async def test_spotify_viral_never_fabricates_rows():
    """The viral chart has no parseable feed; it must store nothing."""
    mock_session = AsyncMock()
    scraper = SpotifyViralScraper()
    result = await scraper.run(session=mock_session, limit=5)
    assert result.references_stored == 0
    assert result.errors >= 1
    mock_session.execute.assert_not_called()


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
