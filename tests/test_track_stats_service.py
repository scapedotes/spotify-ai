"""Tests for TrackStatsService — album completion and skip ratio backfill."""

from unittest.mock import AsyncMock, MagicMock


from spotify_ai.enrichment.track_stats_service import TrackStatsService


class TestTrackStatsService:
    """Verify TrackStatsService backfill operations."""

    def test_init_defaults(self) -> None:
        svc = TrackStatsService(settings=None)
        assert svc.settings is not None

    def test_init_custom_settings(self) -> None:
        mock_settings = MagicMock()
        svc = TrackStatsService(settings=mock_settings)
        assert svc.settings is mock_settings

    def test_backfill_returns_total_updated(self) -> None:
        svc = TrackStatsService(settings=None)
        mock_session = AsyncMock()

        # Mock execute to return results with rowcount
        mock_result1 = MagicMock()
        mock_result1.rowcount = 100
        mock_result2 = MagicMock()
        mock_result2.rowcount = 50
        mock_session.execute = AsyncMock(side_effect=[mock_result1, mock_result2])

        async def run():
            total = await svc.backfill(mock_session)
            assert total == 150
            assert mock_session.execute.await_count == 2
            mock_session.commit.assert_awaited_once()

        import asyncio

        asyncio.run(run())

    def test_backfill_handles_first_failure(self) -> None:
        """If album_completion_rate fails, continue to skip_ratio."""
        svc = TrackStatsService(settings=None)
        mock_session = AsyncMock()

        # First execute raises, second succeeds
        mock_result2 = MagicMock()
        mock_result2.rowcount = 50
        mock_session.execute = AsyncMock(
            side_effect=[Exception("DB error"), mock_result2]
        )

        async def run():
            total = await svc.backfill(mock_session)
            assert total == 50
            mock_session.commit.assert_awaited_once()

        import asyncio

        asyncio.run(run())

    def test_backfill_handles_second_failure(self) -> None:
        """If skip_ratio fails, still return album_completion_rate count."""
        svc = TrackStatsService(settings=None)
        mock_session = AsyncMock()

        # First succeeds, second raises
        mock_result1 = MagicMock()
        mock_result1.rowcount = 100
        mock_session.execute = AsyncMock(
            side_effect=[mock_result1, Exception("DB error")]
        )

        async def run():
            total = await svc.backfill(mock_session)
            assert total == 100
            mock_session.commit.assert_awaited_once()

        import asyncio

        asyncio.run(run())

    def test_backfill_handles_both_failures(self) -> None:
        """If both operations fail, return 0."""
        svc = TrackStatsService(settings=None)
        mock_session = AsyncMock()

        mock_session.execute = AsyncMock(
            side_effect=[Exception("Error 1"), Exception("Error 2")]
        )

        async def run():
            total = await svc.backfill(mock_session)
            assert total == 0
            mock_session.commit.assert_awaited_once()

        import asyncio

        asyncio.run(run())

    def test_backfill_zero_rows(self) -> None:
        """When no rows match updates, return 0."""
        svc = TrackStatsService(settings=None)
        mock_session = AsyncMock()

        mock_result1 = MagicMock()
        mock_result1.rowcount = 0
        mock_result2 = MagicMock()
        mock_result2.rowcount = 0
        mock_session.execute = AsyncMock(side_effect=[mock_result1, mock_result2])

        async def run():
            total = await svc.backfill(mock_session)
            assert total == 0
            mock_session.commit.assert_awaited_once()

        import asyncio

        asyncio.run(run())

    def test_backfill_calls_commit(self) -> None:
        """backfill should always call session.commit."""
        svc = TrackStatsService(settings=None)
        mock_session = AsyncMock()

        mock_result = MagicMock()
        mock_result.rowcount = 10
        mock_session.execute = AsyncMock(return_value=mock_result)

        async def run():
            total = await svc.backfill(mock_session)
            assert total == 20
            mock_session.commit.assert_awaited_once()

        import asyncio

        asyncio.run(run())
