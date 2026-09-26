"""Tests for the Trap Radio playlist scraper."""

from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from spotify_ai.enrichment.scrapers.trap_radio import TrapRadioScraper

_SAMPLE_HTML = """
<html>
<body>
  <div class="playlist">
    <tr class="track">
      <td class="artist">Drake</td>
      <td class="title">God's Plan</td>
    </tr>
    <tr class="track">
      <td class="artist">Future</td>
      <td class="title">Mask Off</td>
    </tr>
    <div class="entry">
      <span class="performer">Travis Scott</span> - Sicko Mode
    </div>
  </div>
  <div class="ad">Sponsored content</div>
</body>
</html>
"""

_EMPTY_HTML = "<html><body><p>No music here</p></body></html>"


def _mock_settings(base: type = object) -> MagicMock:
    s = MagicMock(spec=base)
    s.scraper_trap_radio_url = "https://trapradio.example.com/playlist"
    s.scraper_days_lookback = 365
    return s


class TestTrapRadioScraper:
    """Verify trap radio HTML scraper."""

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
            if "trapradio.example.com/playlist" in str(request.url):
                return httpx.Response(200, text=_SAMPLE_HTML)
            return httpx.Response(404)

        return httpx.MockTransport(handler)

    @pytest.fixture
    def scraper(
        self,
        mock_transport: httpx.MockTransport,
    ) -> TrapRadioScraper:
        """Return a scraper with mocked HTTP transport."""
        client = httpx.AsyncClient(transport=mock_transport)
        s = _mock_settings()
        return TrapRadioScraper(settings=s, http_client=client)

    # ------------------------------------------------------------------
    # Tests
    # ------------------------------------------------------------------

    @pytest.mark.anyio
    async def test_run_stores_known_artists(
        self,
        scraper: TrapRadioScraper,
        mock_session: MagicMock,
    ) -> None:
        """Artists found in DB get references stored."""
        known_artists = {"drake", "future", "travis scott", "some_other"}

        async def exists_side_effect(_session: object, name: str) -> bool:
            return name.lower() in known_artists

        scraper.artist_exists = AsyncMock(side_effect=exists_side_effect)
        scraper.store_reference = AsyncMock(return_value=True)

        result = await scraper.run(session=mock_session, limit=10)

        # Drake, Future, Travis Scott are found and stored.
        assert result.references_found == 3
        assert result.references_stored == 3
        assert result.errors == 0
        assert len(result.details) == 3
        mock_session.commit.assert_awaited_once()

    @pytest.mark.anyio
    async def test_run_no_url(self, mock_session: MagicMock) -> None:
        """No URL configured -> early return."""
        s = MagicMock()
        s.scraper_trap_radio_url = ""
        no_url_scraper = TrapRadioScraper(settings=s)

        result = await no_url_scraper.run(session=mock_session, limit=10)

        assert result.references_found == 0
        assert result.references_stored == 0

    @pytest.mark.anyio
    async def test_run_no_matches(
        self,
        scraper: TrapRadioScraper,
        mock_session: MagicMock,
    ) -> None:
        """No artists found in DB -> no references stored."""
        scraper.artist_exists = AsyncMock(return_value=False)
        scraper.store_reference = AsyncMock()

        result = await scraper.run(session=mock_session, limit=10)

        assert result.references_stored == 0
        assert result.references_found == 0
        assert result.artists_checked == 3
        scraper.store_reference.assert_not_called()

    @pytest.mark.anyio
    async def test_run_http_error(
        self,
        mock_session: MagicMock,
    ) -> None:
        """HTTP error fetching page -> gracefully returns.
        Note: MockTransport with 200 OK after 500 still works because no real URL hit
        happens — the transport always returns 500 for the configured URL.
        """
        transport = httpx.MockTransport(lambda _: httpx.Response(500))
        client = httpx.AsyncClient(transport=transport)
        s = _mock_settings()
        error_scraper = TrapRadioScraper(settings=s, http_client=client)

        result = await error_scraper.run(session=mock_session, limit=10)

        assert result.references_found == 0
        assert result.references_stored == 0
        assert result.errors == 0

    @pytest.mark.anyio
    async def test_run_skips_sponsored(
        self,
        scraper: TrapRadioScraper,
        mock_session: MagicMock,
    ) -> None:
        """Filtered keywords like 'ad' and 'sponsored' are skipped."""

        # Set up to fail if called for ad/sponsored.
        def fail_on_spam(_session: object, name: str) -> bool:
            if name.lower() in ("ad", "promo", "sponsored"):
                msg = f"Should not check spam term: {name}"
                raise AssertionError(msg)
            return True

        scraper.artist_exists = AsyncMock(side_effect=fail_on_spam)
        scraper.store_reference = AsyncMock(return_value=True)

        result = await scraper.run(session=mock_session, limit=10)

        # Drake, Future, Travis Scott — 3 found, ad skipped.
        assert result.references_found == 3
        assert result.errors == 0

    # ------------------------------------------------------------------
    # unit: _extract_artists_from_html
    # ------------------------------------------------------------------

    def test_extract_artists_from_html_class(self) -> None:
        """Artists in HTML class elements are extracted (strategy 1 & 2)."""
        from spotify_ai.enrichment.scrapers.trap_radio import _extract_artists_from_html

        artists = _extract_artists_from_html(_SAMPLE_HTML)

        assert "Drake" in artists
        assert "Future" in artists
        assert "Travis Scott" in artists
        assert len(artists) == 3

    def test_extract_artists_empty_html(self) -> None:
        """No artist-like content -> empty list."""
        from spotify_ai.enrichment.scrapers.trap_radio import _extract_artists_from_html

        assert _extract_artists_from_html("<html></html>") == []

    def test_extract_artists_fallback_text(self) -> None:
        """Fallback line-by-line extraction for simple text."""
        from spotify_ai.enrichment.scrapers.trap_radio import _extract_artists_from_html

        html = "Drake - God's Plan\nFuture - Mask Off"
        # No HTML classes found, so falls through to strategy 3.
        artists = _extract_artists_from_html(html)
        assert "Drake" in artists
        assert "Future" in artists

    def test_extract_artists_dedup(self) -> None:
        """Duplicate artist names are deduplicated."""
        from spotify_ai.enrichment.scrapers.trap_radio import _extract_artists_from_html

        html = """
        <span class="artist">Drake</span>
        <span class="artist">Drake</span>
        """
        artists = _extract_artists_from_html(html)
        assert artists == ["Drake"]

    def test_extract_artist_from_line(self) -> None:
        """Parser correctly extracts artist from 'Artist - Track'."""
        from spotify_ai.enrichment.scrapers.trap_radio import _extract_artist_from_line

        assert _extract_artist_from_line("Kendrick Lamar - HUMBLE") == "Kendrick Lamar"

    def test_extract_artist_from_line_colon(self) -> None:
        """Parser extracts artist before colon delimiter."""
        from spotify_ai.enrichment.scrapers.trap_radio import _extract_artist_from_line

        assert _extract_artist_from_line("Kendrick Lamar: HUMBLE") == "Kendrick Lamar"

    def test_extract_artist_from_line_empty(self) -> None:
        """Empty line returns None."""
        from spotify_ai.enrichment.scrapers.trap_radio import _extract_artist_from_line

        assert _extract_artist_from_line("") is None
        assert _extract_artist_from_line("   ") is None
