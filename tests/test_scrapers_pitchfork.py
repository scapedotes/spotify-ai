"""Tests for the Pitchfork RSS scraper."""

from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from spotify_ai.enrichment.scrapers.pitchfork import PitchforkScraper

# Sample RSS feed with 2 reviews.
_SAMPLE_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
<channel>
  <item>
    <title>Radiohead: Kid A Mnesia</title>
    <link>https://pitchfork.com/reviews/albums/radiohead-kid-a-mnesia/</link>
    <pubDate>Tue, 15 Nov 2022 11:00:00 +0000</pubDate>
  </item>
  <item>
    <title>Unknown Artist: New Album</title>
    <link>https://pitchfork.com/reviews/albums/unknown-artist-new-album/</link>
    <pubDate>Mon, 10 Jul 2023 09:00:00 +0000</pubDate>
  </item>
</channel>
</rss>"""

_EMPTY_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel></channel></rss>"""


def _mock_session() -> MagicMock:
    """Return a mock async session."""
    session = MagicMock()
    session.execute = AsyncMock()
    session.commit = AsyncMock()
    return session


def _mock_settings(base: type = object) -> MagicMock:
    """Mock settings with scraper config."""
    s = MagicMock(spec=base)
    s.scraper_pitchfork_feed_url = "https://pitchfork.com/rss/reviews/albums/"
    s.scraper_days_lookback = 365
    return s


class TestPitchforkScraper:
    """Verify Pitchfork RSS scraping logic."""

    # ------------------------------------------------------------------
    # Fixtures
    # ------------------------------------------------------------------

    @pytest.fixture
    def mock_session(self) -> MagicMock:
        return _mock_session()

    @pytest.fixture
    def mock_transport(self) -> httpx.MockTransport:
        """Return a transport that serves _SAMPLE_RSS."""

        def handler(request: httpx.Request) -> httpx.Response:
            if "pitchfork.com/rss/reviews" in str(request.url):
                return httpx.Response(200, text=_SAMPLE_RSS)
            return httpx.Response(404)

        return httpx.MockTransport(handler)

    @pytest.fixture
    def scraper(self, mock_transport: httpx.MockTransport) -> PitchforkScraper:
        """Return a scraper with mocked HTTP transport."""
        client = httpx.AsyncClient(transport=mock_transport)
        s = _mock_settings()
        return PitchforkScraper(settings=s, http_client=client)

    # ------------------------------------------------------------------
    # Tests
    # ------------------------------------------------------------------

    @pytest.mark.anyio
    async def test_run_stores_reference_for_known_artist(
        self,
        scraper: PitchforkScraper,
        mock_session: MagicMock,
    ) -> None:
        """Radiohead is in the DB -> a reference is stored."""

        # Radiohead exists in artists table.
        async def exists_side_effect(_session: object, name: str) -> bool:
            return name.lower() == "radiohead"

        scraper.artist_exists = AsyncMock(side_effect=exists_side_effect)
        scraper.store_reference = AsyncMock(return_value=True)
        # Sample dates are from 2022/2023 — set an effectively unbounded lookback.
        scraper._lookback_days = 9999

        result = await scraper.run(session=mock_session, limit=10)

        assert result.references_found == 1
        assert result.references_stored == 1
        assert result.errors == 0
        assert len(result.details) == 1
        assert result.details[0]["artist_name"] == "Radiohead"
        assert result.details[0]["source_type"] == "pitchfork"
        mock_session.commit.assert_awaited_once()

    @pytest.mark.anyio
    async def test_run_skips_unknown_artist(
        self,
        scraper: PitchforkScraper,
        mock_session: MagicMock,
    ) -> None:
        """Unknown Artist is not in the DB -> no references stored."""
        scraper.artist_exists = AsyncMock(return_value=False)
        scraper.store_reference = AsyncMock()

        result = await scraper.run(session=mock_session, limit=10)

        assert result.references_found == 0
        assert result.references_stored == 0
        assert result.errors == 0
        scraper.store_reference.assert_not_called()

    @pytest.mark.anyio
    async def test_run_empty_feed(
        self,
        mock_session: MagicMock,
    ) -> None:
        """Empty RSS feed -> no references stored."""
        transport = httpx.MockTransport(lambda _: httpx.Response(200, text=_EMPTY_RSS))
        client = httpx.AsyncClient(transport=transport)
        s = _mock_settings()
        s.scraper_days_lookback = 365
        empty_scraper = PitchforkScraper(settings=s, http_client=client)
        empty_scraper.artist_exists = AsyncMock()
        empty_scraper.store_reference = AsyncMock()

        result = await empty_scraper.run(session=mock_session, limit=10)

        assert result.references_found == 0
        assert result.references_stored == 0
        empty_scraper.store_reference.assert_not_called()

    @pytest.mark.anyio
    async def test_run_http_error(
        self,
        mock_session: MagicMock,
    ) -> None:
        """HTTP error fetching feed -> gracefully returns empty result."""
        transport = httpx.MockTransport(lambda _: httpx.Response(500))
        client = httpx.AsyncClient(transport=transport)
        s = _mock_settings()
        error_scraper = PitchforkScraper(settings=s, http_client=client)

        result = await error_scraper.run(session=mock_session, limit=10)

        assert result.references_found == 0
        assert result.references_stored == 0
        assert result.errors == 0  # error is logged, not counted as processing error

    @pytest.mark.anyio
    async def test_run_skips_outside_lookback(
        self,
        scraper: PitchforkScraper,
        mock_session: MagicMock,
    ) -> None:
        """Items older than lookback window are skipped."""
        scraper._lookback_days = 1  # Only items from last day.
        scraper.artist_exists = AsyncMock(return_value=True)
        scraper.store_reference = AsyncMock()

        result = await scraper.run(session=mock_session, limit=10)

        # Both items are from 2022/2023 — much older than 1 day.
        assert result.references_found == 0
        assert result.references_stored == 0
        scraper.store_reference.assert_not_called()

    # ------------------------------------------------------------------
    # unit: _parse_rss
    # ------------------------------------------------------------------

    def test_parse_rss_returns_items(self, scraper: PitchforkScraper) -> None:
        """_parse_rss extracts item dicts from valid XML."""
        items = scraper._parse_rss(_SAMPLE_RSS, limit=10)
        assert len(items) == 2

        first = items[0]
        assert "Radiohead" in first["title"]
        assert "pitchfork.com/reviews/albums/radiohead" in first["link"]
        assert "2022" in first["pubDate"]

    def test_parse_rss_empty(self, scraper: PitchforkScraper) -> None:
        """_parse_rss returns empty list for feed with no items."""
        items = scraper._parse_rss(_EMPTY_RSS, limit=10)
        assert items == []

    def test_parse_rss_limit(self, scraper: PitchforkScraper) -> None:
        """_parse_rss respects the limit argument."""
        items = scraper._parse_rss(_SAMPLE_RSS, limit=1)
        assert len(items) == 1

    # ------------------------------------------------------------------
    # unit: _extract_artist_from_title
    # ------------------------------------------------------------------

    def test_extract_artist_colon(self) -> None:
        """Artist: Album format is parsed correctly."""
        from spotify_ai.enrichment.scrapers.pitchfork import _extract_artist_from_title

        assert _extract_artist_from_title("Radiohead: Kid A") == "Radiohead"

    def test_extract_artist_dash(self) -> None:
        """Artist - Album format is parsed correctly."""
        from spotify_ai.enrichment.scrapers.pitchfork import _extract_artist_from_title

        assert _extract_artist_from_title("Beyoncé \u2013 Renaissance") == "Beyoncé"

    def test_extract_artist_no_match(self) -> None:
        """Title without delimiter returns None."""
        from spotify_ai.enrichment.scrapers.pitchfork import _extract_artist_from_title

        assert _extract_artist_from_title("Some Random Title") is None

    def test_extract_artist_empty(self) -> None:
        """Empty title returns None."""
        from spotify_ai.enrichment.scrapers.pitchfork import _extract_artist_from_title

        assert _extract_artist_from_title("") is None


class TestPitchforkParseDatetime:
    """Verify RFC 822 / RFC 2822 date parsing."""

    @pytest.mark.parametrize(
        ("date_str", "expected_year"),
        [
            ("Tue, 15 Nov 2022 11:00:00 +0000", 2022),
            ("Mon, 10 Jul 2023 09:00:00 +0000", 2023),
        ],
    )
    def test_valid_rfc_822(self, date_str: str, expected_year: int) -> None:
        """RFC 822 dates are parsed correctly."""
        from spotify_ai.enrichment.scrapers.pitchfork import _parse_datetime

        dt = _parse_datetime(date_str)
        assert dt is not None
        assert dt.year == expected_year

    def test_none(self) -> None:
        """None returns None."""
        from spotify_ai.enrichment.scrapers.pitchfork import _parse_datetime

        assert _parse_datetime(None) is None

    def test_invalid(self) -> None:
        """Invalid string returns None."""
        from spotify_ai.enrichment.scrapers.pitchfork import _parse_datetime

        assert _parse_datetime("garbage date") is None
