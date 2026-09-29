"""Tests for the ScraperService orchestrator."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from spotify_ai.enrichment.scrapers.base import ScraperResult
from spotify_ai.enrichment.scrapers.scraper_service import ScraperService


class TestScraperService:
    """Verify ScraperService orchestration."""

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
    def mock_pitchfork(self) -> MagicMock:
        s = MagicMock()
        s.source_type = "pitchfork"
        s.run = AsyncMock(
            return_value=ScraperResult(
                references_stored=2,
                references_found=2,
                artists_checked=2,
                errors=0,
                details=[
                    {
                        "artist_name": "Radiohead",
                        "source_type": "pitchfork",
                        "source_url": "https://pitchfork.com/review/1",
                        "reference_text": "Radiohead: Kid A",
                    },
                ],
            ),
        )
        return s

    @pytest.fixture
    def mock_podcast(self) -> MagicMock:
        s = MagicMock()
        s.source_type = "podcast"
        s.run = AsyncMock(
            return_value=ScraperResult(
                references_stored=1,
                artists_checked=5,
                errors=0,
            ),
        )
        return s

    @pytest.fixture
    def mock_trap_radio(self) -> MagicMock:
        s = MagicMock()
        s.source_type = "trap_radio"
        s.run = AsyncMock(
            return_value=ScraperResult(
                references_stored=0,
                artists_checked=3,
                errors=0,
                details=[],
            ),
        )
        return s

    # ------------------------------------------------------------------
    # Tests
    # ------------------------------------------------------------------

    def test_init_builds_scrapers(self) -> None:
        """ScraperService auto-creates 7 scraper instances."""
        service = ScraperService()
        assert len(service.scrapers) == 7
        types = [type(s).__name__ for s in service.scrapers]
        assert "PitchforkScraper" in types
        assert "PodcastRssScraper" in types
        assert "TrapRadioScraper" in types
        assert "BillboardScraper" in types
        assert "PitchforkBNMScraper" in types
        assert "SpotifyViralScraper" in types
        # F-12's source: the monthly-listener chart, first in the list because it
        # is the one source that matches this library at scale, so a bounded pass
        # spends its budget there before the feeds.
        assert "SpotifyListenersScraper" in types
        assert types[0] == "SpotifyListenersScraper"

    @pytest.mark.anyio
    async def test_run_all_aggregates_results(
        self,
        mock_session: MagicMock,
        mock_pitchfork: MagicMock,
        mock_podcast: MagicMock,
        mock_trap_radio: MagicMock,
    ) -> None:
        """All scraper results are merged into one ScraperResult."""
        service = ScraperService()
        service.scrapers = [mock_pitchfork, mock_podcast, mock_trap_radio]

        result = await service.run_all(session=mock_session, limit=50)

        assert result.references_stored == 3  # 2 + 1 + 0
        assert result.references_found == 2  # 2 + 0 + 0
        assert result.artists_checked == 10  # 2 + 5 + 3
        assert result.errors == 0  # 0 + 0 + 0
        assert len(result.details) == 1

    @pytest.mark.anyio
    async def test_run_all_pitchfork_failure(
        self,
        mock_session: MagicMock,
        mock_pitchfork: MagicMock,
        mock_podcast: MagicMock,
        mock_trap_radio: MagicMock,
    ) -> None:
        """One scraper failure -> continues with others, counts error."""
        mock_pitchfork.run = AsyncMock(side_effect=RuntimeError("Feed unreachable"))
        failed_podcast = MagicMock()
        failed_podcast.source_type = "podcast"
        failed_podcast.run = AsyncMock(
            return_value=ScraperResult(references_stored=1, artists_checked=3),
        )

        service = ScraperService()
        service.scrapers = [mock_pitchfork, failed_podcast, mock_trap_radio]

        result = await service.run_all(session=mock_session, limit=50)

        # pitchfork failed (error counted), podcast succeeded, trap radio ran.
        assert result.errors == 1  # +1 for the RuntimeError
        assert result.references_stored == 1  # only from podcast
        assert service.scrapers[0].run.call_count == 1
        assert service.scrapers[1].run.call_count == 1

    @pytest.mark.anyio
    async def test_run_single(
        self,
        mock_session: MagicMock,
        mock_pitchfork: MagicMock,
        mock_podcast: MagicMock,
        mock_trap_radio: MagicMock,
    ) -> None:
        """run_single by source_type runs only the matching scraper."""
        service = ScraperService()
        service.scrapers = [mock_pitchfork, mock_podcast, mock_trap_radio]

        result = await service.run_single(
            session=mock_session,
            source_type="pitchfork",
            limit=25,
        )

        assert result.references_stored == 2
        mock_pitchfork.run.assert_awaited_once()
        mock_podcast.run.assert_not_awaited()
        mock_trap_radio.run.assert_not_awaited()

    @pytest.mark.anyio
    async def test_run_single_unknown_type(
        self,
        mock_session: MagicMock,
        mock_pitchfork: MagicMock,
    ) -> None:
        """Unknown source_type returns empty ScraperResult."""
        service = ScraperService()
        service.scrapers = [mock_pitchfork]

        result = await service.run_single(
            session=mock_session,
            source_type="nonexistent",
        )

        assert result.references_stored == 0
        assert result.references_found == 0
        mock_pitchfork.run.assert_not_awaited()
