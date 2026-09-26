"""Tests for the EnrichmentPipeline orchestrator."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from spotify_ai.enrichment.pipeline import EnrichmentPipeline, EnrichmentResult
from spotify_ai.enrichment.scrapers.base import ScraperResult


def _mock_row(data: dict) -> MagicMock:
    """Return a MagicMock that behaves like a SQLAlchemy Row with _asdict()."""
    row = MagicMock()
    row._asdict.return_value = data
    return row


class TestEnrichmentPipeline:
    """Verify orchestrator processes tracks through enrichment services."""

    @pytest.fixture
    def mock_session(self) -> MagicMock:
        """Return a mock async SQLAlchemy session."""
        return MagicMock()

    @pytest.fixture
    def mock_lyrics_service(self) -> MagicMock:
        """Mock LyricsService that always returns a score."""
        svc = MagicMock()
        svc.enrich_track = AsyncMock(return_value=(0.5, "some lyrics"))
        return svc

    @pytest.fixture
    def mock_cultural_service(self) -> MagicMock:
        """Mock CulturalService that always returns tags."""
        svc = MagicMock()
        svc.enrich_artist = AsyncMock(return_value=["news_highlight"])
        return svc

    @pytest.mark.anyio
    async def test_run_all_no_tracks(self, mock_session: MagicMock) -> None:
        """No tracks needing enrichment -> zero counts."""
        result_mock = MagicMock()
        result_mock.fetchall.return_value = []
        mock_session.execute = AsyncMock(return_value=result_mock)
        mock_session.commit = AsyncMock()

        pipeline = EnrichmentPipeline(
            lyrics_service=MagicMock(),
            cultural_service=MagicMock(),
        )
        result = await pipeline.run_all(
            session=mock_session,
            mode="all",
            limit=100,
        )

        assert isinstance(result, EnrichmentResult)
        assert result.tracks_processed == 0
        assert result.lyrics_enriched == 0
        assert result.cultural_enriched == 0
        assert result.errors == 0

    @pytest.mark.anyio
    async def test_run_all_with_tracks(
        self,
        mock_session: MagicMock,
        mock_lyrics_service: MagicMock,
        mock_cultural_service: MagicMock,
    ) -> None:
        """Tracks found -> both services called, DB updated."""
        result_mock = MagicMock()
        result_mock.fetchall.return_value = [
            _mock_row(
                {
                    "id": 1,
                    "track_name": "Song A",
                    "artist_name": "Artist A",
                    "lyrical_sentiment_score": None,
                    "cultural_relevance_tags": None,
                    "last_external_sync": None,
                }
            ),
            _mock_row(
                {
                    "id": 2,
                    "track_name": "Song B",
                    "artist_name": "Artist B",
                    "lyrical_sentiment_score": None,
                    "cultural_relevance_tags": None,
                    "last_external_sync": None,
                }
            ),
        ]
        mock_session.execute = AsyncMock(return_value=result_mock)
        mock_session.commit = AsyncMock()

        pipeline = EnrichmentPipeline(
            lyrics_service=mock_lyrics_service,
            cultural_service=mock_cultural_service,
        )
        result = await pipeline.run_all(
            session=mock_session,
            mode="all",
            limit=100,
        )

        assert result.tracks_processed == 2
        assert result.lyrics_enriched == 2
        assert result.cultural_enriched == 2
        assert result.errors == 0
        assert mock_session.execute.call_count >= 3  # SELECT + 2 UPDATEs
        mock_session.commit.assert_awaited()

    @pytest.mark.anyio
    async def test_run_all_with_errors(
        self,
        mock_session: MagicMock,
        mock_cultural_service: MagicMock,
    ) -> None:
        """Service error for one track, success for another -> partial result."""
        lyrics_with_error = MagicMock()
        lyrics_with_error.enrich_track = AsyncMock()
        lyrics_with_error.enrich_track.side_effect = [
            (0.5, "lyrics"),  # track 1 succeeds
            Exception("API error"),  # track 2 fails
        ]

        result_mock = MagicMock()
        result_mock.fetchall.return_value = [
            _mock_row(
                {
                    "id": 1,
                    "track_name": "Song A",
                    "artist_name": "Artist A",
                    "lyrical_sentiment_score": None,
                    "cultural_relevance_tags": None,
                    "last_external_sync": None,
                }
            ),
            _mock_row(
                {
                    "id": 2,
                    "track_name": "Song B",
                    "artist_name": "Artist B",
                    "lyrical_sentiment_score": None,
                    "cultural_relevance_tags": None,
                    "last_external_sync": None,
                }
            ),
        ]
        mock_session.execute = AsyncMock(return_value=result_mock)
        mock_session.commit = AsyncMock()

        pipeline = EnrichmentPipeline(
            lyrics_service=lyrics_with_error,
            cultural_service=mock_cultural_service,
        )
        result = await pipeline.run_all(
            session=mock_session,
            mode="all",
            limit=100,
        )

        assert result.tracks_processed == 2
        assert result.lyrics_enriched == 1
        assert result.cultural_enriched == 2
        assert result.errors == 1  # one error from track 2 lyrics


class TestEnrichmentPipelineScraperMode:
    """Verify scraper integration in the enrichment pipeline."""

    @pytest.fixture
    def mock_session(self) -> MagicMock:
        session = MagicMock()
        session.execute = AsyncMock()
        session.commit = AsyncMock()
        return session

    @pytest.fixture
    def mock_scraper_service(self) -> MagicMock:
        """Mock ScraperService that returns a predictable result."""
        svc = MagicMock()
        svc.run_all = AsyncMock(
            return_value=ScraperResult(
                references_stored=3,
                references_found=3,
                artists_checked=10,
                errors=1,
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
        return svc

    @pytest.mark.anyio
    async def test_run_all_scraper_mode(
        self,
        mock_session: MagicMock,
        mock_scraper_service: MagicMock,
    ) -> None:
        """ "scraper" mode runs the scraper service and populates scraper counts."""
        pipeline = EnrichmentPipeline(
            lyrics_service=MagicMock(),
            cultural_service=MagicMock(),
            scraper_service=mock_scraper_service,
        )
        result = await pipeline.run_all(session=mock_session, mode="scraper", limit=50)

        assert result.scraper_references_stored == 3
        assert result.scraper_errors == 1
        assert len(result.scraper_details) == 1
        assert result.scraper_details[0]["artist_name"] == "Radiohead"
        # Non-scraper counts should be zero.
        assert result.tracks_processed == 0
        assert result.lyrics_enriched == 0
        mock_scraper_service.run_all.assert_awaited_once_with(
            session=mock_session,
            limit=50,
        )

    @pytest.mark.anyio
    async def test_run_all_includes_scraper(
        self,
        mock_session: MagicMock,
        mock_scraper_service: MagicMock,
    ) -> None:
        """ "all" mode includes the scraper phase alongside other enrichment."""
        # No tracks needing enrichment, so only scraper runs.
        result_mock = MagicMock()
        result_mock.fetchall.return_value = []
        mock_session.execute = AsyncMock(return_value=result_mock)

        pipeline = EnrichmentPipeline(
            lyrics_service=MagicMock(),
            cultural_service=MagicMock(),
            scraper_service=mock_scraper_service,
        )
        result = await pipeline.run_all(session=mock_session, mode="all", limit=50)

        assert result.scraper_references_stored == 3
        mock_scraper_service.run_all.assert_awaited_once()

    @pytest.mark.anyio
    async def test_run_all_scraper_service_failure(
        self,
        mock_session: MagicMock,
        mock_scraper_service: MagicMock,
    ) -> None:
        """Scraper service failure increments errors, other enrichment unaffected."""
        result_mock = MagicMock()
        result_mock.fetchall.return_value = []
        mock_session.execute = AsyncMock(return_value=result_mock)
        mock_scraper_service.run_all = AsyncMock(
            side_effect=RuntimeError("Scraper crash"),
        )

        pipeline = EnrichmentPipeline(
            lyrics_service=MagicMock(),
            cultural_service=MagicMock(),
            scraper_service=mock_scraper_service,
        )
        result = await pipeline.run_all(session=mock_session, mode="scraper", limit=50)

        assert result.scraper_references_stored == 0
        assert result.errors == 1


class TestEnrichmentPipelineAudioMode:
    """Verify audio feature integration in the enrichment pipeline."""

    @pytest.fixture
    def mock_session(self) -> MagicMock:
        session = MagicMock()
        session.commit = AsyncMock()
        return session

    @pytest.fixture
    def mock_audio_service(self) -> MagicMock:
        svc = MagicMock()
        svc.enrich_track = AsyncMock(
            return_value={"features": {}, "feature_vector": [0.5] * 12}
        )
        return svc

    @pytest.mark.anyio
    async def test_run_all_audio_mode(
        self,
        mock_session: MagicMock,
        mock_audio_service: MagicMock,
    ) -> None:
        """ "audio" mode executes AudioFeatureService on pending tracks."""
        result_mock = MagicMock()
        result_mock.fetchall.return_value = [
            _mock_row(
                {
                    "id": 10,
                    "track_name": "Audio Song",
                    "artist_name": "Audio Artist",
                    "spotify_uri": "spotify:track:123",
                }
            )
        ]
        mock_session.execute = AsyncMock(return_value=result_mock)

        pipeline = EnrichmentPipeline(
            audio_feature_service=mock_audio_service,
        )
        result = await pipeline.run_all(session=mock_session, mode="audio", limit=10)

        assert result.audio_enriched == 1
        assert len(result.tracks_audio_details) == 1
        assert result.tracks_audio_details[0]["track_id"] == 10
        assert result.errors == 0
        mock_audio_service.enrich_track.assert_awaited_once_with(
            track_id=10,
            track_name="Audio Song",
            artist_name="Audio Artist",
            session=mock_session,
            spotify_token=None,
            spotify_uri="spotify:track:123",
        )

    @pytest.mark.anyio
    async def test_run_all_audio_mode_error(
        self,
        mock_session: MagicMock,
        mock_audio_service: MagicMock,
    ) -> None:
        """Errors in audio feature enrichment increment error count."""
        result_mock = MagicMock()
        result_mock.fetchall.return_value = [
            _mock_row(
                {
                    "id": 10,
                    "track_name": "Failing Song",
                    "artist_name": "Audio Artist",
                    "spotify_uri": None,
                }
            )
        ]
        mock_session.execute = AsyncMock(return_value=result_mock)
        mock_audio_service.enrich_track.side_effect = RuntimeError(
            "Audio service error"
        )

        pipeline = EnrichmentPipeline(
            audio_feature_service=mock_audio_service,
        )
        result = await pipeline.run_all(session=mock_session, mode="audio", limit=10)

        assert result.audio_enriched == 0
        assert result.errors == 1
