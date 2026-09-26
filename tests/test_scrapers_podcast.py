"""Tests for the Podcast RSS scraper."""

from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from spotify_ai.enrichment.scrapers.podcast_rss import PodcastRssScraper

SAMPLE_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
<channel>
  <item>
    <title>Episode 1: Interview with Radiohead</title>
    <description>We talk about Radiohead and other artists.</description>
    <link>https://podcast.example.com/ep1</link>
  </item>
  <item>
    <title>Episode 2: The Future of Music</title>
    <description>Discussion with Beyoncé and Taylor Swift.</description>
    <link>https://podcast.example.com/ep2</link>
  </item>
  <item>
    <title>Episode 3: No Artists Mentioned</title>
    <description>Just ambient sounds and nature.</description>
    <link>https://podcast.example.com/ep3</link>
  </item>
</channel>
</rss>"""

EMPTY_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel></channel></rss>"""


def _mock_settings(base: type = object) -> MagicMock:
    s = MagicMock(spec=base)
    s.scraper_podcast_feed_urls = "https://podcast.example.com/feed.xml"
    s.scraper_days_lookback = 365
    return s


class TestPodcastRssScraper:
    """Verify podcast RSS scraping and artist matching."""

    # ------------------------------------------------------------------
    # Fixtures
    # ------------------------------------------------------------------

    @pytest.fixture
    def mock_session(self) -> MagicMock:
        session = MagicMock()
        session.execute = AsyncMock()
        session.commit = AsyncMock()
        return session

    @pytest.fixture
    def mock_transport(self) -> httpx.MockTransport:
        def handler(request: httpx.Request) -> httpx.Response:
            if "podcast.example.com/feed.xml" in str(request.url):
                return httpx.Response(200, text=SAMPLE_RSS)
            return httpx.Response(404)

        return httpx.MockTransport(handler)

    @pytest.fixture
    def scraper(
        self,
        mock_transport: httpx.MockTransport,
    ) -> PodcastRssScraper:
        """Return a scraper with mocked HTTP transport."""
        client = httpx.AsyncClient(transport=mock_transport)
        s = _mock_settings()
        return PodcastRssScraper(settings=s, http_client=client)

    # ------------------------------------------------------------------
    # Tests
    # ------------------------------------------------------------------

    @pytest.mark.anyio
    async def test_run_stores_matching_artists(
        self,
        scraper: PodcastRssScraper,
        mock_session: MagicMock,
    ) -> None:
        """Artists that exist in DB get references stored."""
        # "Radiohead" and "Beyoncé" are known; "Taylor Swift" is in the description
        known_artists = ["Radiohead", "Beyoncé", "Taylor Swift"]
        scraper.get_artist_names = AsyncMock(return_value=known_artists)
        scraper.store_reference = AsyncMock(return_value=True)

        result = await scraper.run(session=mock_session, limit=10)

        # All 3 known artists are mentioned across episodes.
        assert result.references_stored >= 3
        assert result.artists_checked == 3
        assert result.errors == 0
        mock_session.commit.assert_awaited_once()

    @pytest.mark.anyio
    async def test_run_no_feeds(self, mock_session: MagicMock) -> None:
        """No feed URLs configured -> early return."""
        s = MagicMock()
        s.scraper_podcast_feed_urls = ""
        no_feed_scraper = PodcastRssScraper(settings=s)
        no_feed_scraper.get_artist_names = AsyncMock()

        result = await no_feed_scraper.run(session=mock_session, limit=10)

        assert result.references_stored == 0
        no_feed_scraper.get_artist_names.assert_not_called()

    @pytest.mark.anyio
    async def test_run_no_matching_artists(
        self,
        scraper: PodcastRssScraper,
        mock_session: MagicMock,
    ) -> None:
        """Artists not in DB -> no references stored."""
        scraper.get_artist_names = AsyncMock(return_value=["Nonexistent Artist"])
        scraper.store_reference = AsyncMock()

        result = await scraper.run(session=mock_session, limit=10)

        assert result.references_stored == 0
        scraper.store_reference.assert_not_called()

    @pytest.mark.anyio
    async def test_run_http_error(
        self,
        mock_session: MagicMock,
    ) -> None:
        """HTTP error fetching feed -> gracefully continues."""
        transport = httpx.MockTransport(lambda _: httpx.Response(500))
        client = httpx.AsyncClient(transport=transport)
        s = _mock_settings()
        error_scraper = PodcastRssScraper(settings=s, http_client=client)
        error_scraper.get_artist_names = AsyncMock(return_value=["Radiohead"])

        result = await error_scraper.run(session=mock_session, limit=10)

        assert result.references_stored == 0
        assert result.errors == 0  # feed-level errors don't count as processing errors

    # ------------------------------------------------------------------
    # unit: _parse_rss
    # ------------------------------------------------------------------

    def test_parse_rss_returns_items(self, scraper: PodcastRssScraper) -> None:
        """_parse_rss extracts item dicts with title, description, link."""
        items = scraper._parse_rss(SAMPLE_RSS, limit=10)
        assert len(items) == 3

        first = items[0]
        assert "Radiohead" in first["title"]
        assert "Radiohead" in first["description"]
        assert "podcast.example.com/ep1" in first["link"]

    def test_parse_rss_limit(self, scraper: PodcastRssScraper) -> None:
        """_parse_rss respects the limit argument."""
        items = scraper._parse_rss(SAMPLE_RSS, limit=2)
        assert len(items) == 2

    def test_parse_rss_empty(self, scraper: PodcastRssScraper) -> None:
        """_parse_rss returns empty list for feed with no items."""
        items = scraper._parse_rss(EMPTY_RSS, limit=10)
        assert items == []

    # ------------------------------------------------------------------
    # unit: _extract_artists_from_text
    # ------------------------------------------------------------------

    def test_extract_artists_found(self) -> None:
        """Known artists mentioned in text are returned."""
        from spotify_ai.enrichment.scrapers.podcast_rss import (
            _extract_artists_from_text,
        )

        artists = {"Radiohead", "Beyoncé"}
        result = _extract_artists_from_text(
            "Interview with Radiohead and Beyoncé",
            artists,
        )
        assert sorted(result) == ["Beyoncé", "Radiohead"]

    def test_extract_artists_empty_text(self) -> None:
        """Empty text returns empty list."""
        from spotify_ai.enrichment.scrapers.podcast_rss import (
            _extract_artists_from_text,
        )

        assert _extract_artists_from_text("", {"radiohead"}) == []

    def test_extract_artists_no_match(self) -> None:
        """Text without known artists returns empty list."""
        from spotify_ai.enrichment.scrapers.podcast_rss import (
            _extract_artists_from_text,
        )

        assert _extract_artists_from_text("Nothing here", {"radiohead"}) == []

    def test_extract_artists_case_insensitive(self) -> None:
        """Matching is case-insensitive; returns original casing from known set."""
        from spotify_ai.enrichment.scrapers.podcast_rss import (
            _extract_artists_from_text,
        )

        result = _extract_artists_from_text("RADIOHEAD", {"Radiohead"})
        assert result == ["Radiohead"]
