"""Tests for the enrich CLI subcommand."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from spotify_ai.enrichment.cli import _handle_enrich_async, build_enrich_parser


class TestEnrichCLI:
    """Verify CLI subcommand handles arg parsing and delegate to pipeline."""

    def test_build_enrich_parser(self) -> None:
        """Parser has expected arguments."""
        parser = build_enrich_parser()
        args = parser.parse_args(["--mode", "lyrics", "--limit", "20"])
        assert args.mode == "lyrics"
        assert args.limit == 20
        assert args.dry_run is False

    def test_build_enrich_parser_defaults(self) -> None:
        """Parser uses defaults when no flags provided."""
        parser = build_enrich_parser()
        args = parser.parse_args([])
        assert args.mode == "all"
        assert args.limit == 100
        assert args.dry_run is False

    def test_build_enrich_parser_dry_run(self) -> None:
        """Parser accepts --dry-run flag."""
        parser = build_enrich_parser()
        args = parser.parse_args(["--dry-run"])
        assert args.dry_run is True

    @pytest.mark.anyio
    @patch("spotify_ai.enrichment.cli.EnrichmentPipeline")
    async def test_handle_enrich_delegates(self, MockPipeline: MagicMock) -> None:
        """handle_enrich creates pipeline and calls run_all."""
        mock_pipeline = MagicMock()
        mock_pipeline.run_all = AsyncMock(
            return_value=MagicMock(
                tracks_processed=5,
                lyrics_enriched=3,
                cultural_enriched=4,
                errors=0,
            )
        )
        MockPipeline.return_value = mock_pipeline

        parser = build_enrich_parser()
        args = parser.parse_args(["--mode", "all", "--limit", "10"])

        # Call async handler directly (we're already in an event loop)
        with patch("spotify_ai.enrichment.cli.async_session_factory") as mock_sf:
            mock_session = AsyncMock()
            mock_session.__aenter__ = AsyncMock(return_value=mock_session)
            mock_session.__aexit__ = AsyncMock(return_value=None)
            mock_sf.return_value = mock_session

            await _handle_enrich_async(args)

        mock_pipeline.run_all.assert_awaited_once_with(
            session=mock_session,
            mode="all",
            limit=10,
        )

    def test_build_enrich_parser_audio_mode(self) -> None:
        """Parser accepts --mode audio."""
        parser = build_enrich_parser()
        args = parser.parse_args(["--mode", "audio", "--limit", "15"])
        assert args.mode == "audio"
        assert args.limit == 15

    def test_build_enrich_parser_audio_positional(self) -> None:
        """Parser accepts audio as positional subcommand/stage."""
        parser = build_enrich_parser()
        args = parser.parse_args(["audio", "--limit", "10"])
        assert args.stage == "audio"
        assert args.limit == 10

    @pytest.mark.anyio
    @patch("spotify_ai.enrichment.cli.EnrichmentPipeline")
    async def test_handle_enrich_audio_positional_delegates(
        self, MockPipeline: MagicMock
    ) -> None:
        """handle_enrich with positional stage='audio' passes mode='audio' to run_all."""
        mock_pipeline = MagicMock()
        mock_pipeline.run_all = AsyncMock(
            return_value=MagicMock(
                tracks_processed=2,
                lyrics_enriched=0,
                cultural_enriched=0,
                audio_enriched=2,
                errors=0,
                details=[],
                tracks_vibe_details=[],
                tracks_audio_details=[{"track_name": "T1", "artist_name": "A1"}],
                scraper_details=[],
            )
        )
        MockPipeline.return_value = mock_pipeline

        parser = build_enrich_parser()
        args = parser.parse_args(["audio", "--limit", "10"])

        with patch("spotify_ai.enrichment.cli.async_session_factory") as mock_sf:
            mock_session = AsyncMock()
            mock_session.__aenter__ = AsyncMock(return_value=mock_session)
            mock_session.__aexit__ = AsyncMock(return_value=None)
            mock_sf.return_value = mock_session

            await _handle_enrich_async(args)

        mock_pipeline.run_all.assert_awaited_once_with(
            session=mock_session,
            mode="audio",
            limit=10,
        )
