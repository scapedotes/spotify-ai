"""Tests for Dynamic Tolerance Ceilings (tolerance.py).

Covers skip-rate computation, variety boost, caching, and edge cases.
"""

from unittest.mock import AsyncMock, MagicMock, patch


class TestComputeTolerance:
    """Verify compute_tolerance returns correct values from listening patterns."""

    @staticmethod
    def _make_fake_row(
        skip_count: int, total_count: int, distinct_tracks: int
    ) -> MagicMock:
        """Create a mock row with ._mapping.get returning the given values."""
        fake_row = MagicMock()
        fake_row._mapping.get = lambda key, default=0: {
            "skip_count": skip_count,
            "total_count": total_count,
            "distinct_tracks": distinct_tracks,
        }.get(key, default)
        return fake_row

    @patch("spotify_ai.ai.tolerance.async_session_factory")
    def test_no_skips_high_variety(self, mock_factory):
        """No skips, decent variety -> tolerance should be slightly above 1.0."""
        fake_row = self._make_fake_row(0, 100, 50)
        mock_exec = MagicMock()
        mock_exec.fetchone.return_value = fake_row
        mock_session = AsyncMock()
        mock_session.__aenter__.return_value.execute = AsyncMock(return_value=mock_exec)
        mock_session.__aenter__.return_value.commit = AsyncMock()
        mock_factory.return_value = mock_session

        from spotify_ai.ai.tolerance import compute_tolerance

        async def run():
            tolerance, debug = await compute_tolerance(session_id="test1")
            assert tolerance >= 1.0
            assert debug["skip_rate"] == 0.0
            assert debug["distinct_tracks"] == 50

        import asyncio

        asyncio.run(run())

    @patch("spotify_ai.ai.tolerance.async_session_factory")
    def test_high_skips_low_tolerance(self, mock_factory):
        """High skip rate -> tolerance drops below 1.0."""
        fake_row = self._make_fake_row(80, 100, 5)
        mock_exec = MagicMock()
        mock_exec.fetchone.return_value = fake_row
        mock_session = AsyncMock()
        mock_session.__aenter__.return_value.execute = AsyncMock(return_value=mock_exec)
        mock_session.__aenter__.return_value.commit = AsyncMock()
        mock_factory.return_value = mock_session

        from spotify_ai.ai.tolerance import compute_tolerance

        async def run():
            tolerance, debug = await compute_tolerance(session_id="test2")
            # base = 1.0 - (0.8 * 0.5) = 0.6, variety_boost = min(0.05 * 0.3, 0.3) = 0.015
            # total = 0.615
            assert tolerance < 0.7
            assert debug["skip_rate"] == 0.8
            assert tolerance >= 0.5  # clamped

        import asyncio

        asyncio.run(run())

    @patch("spotify_ai.ai.tolerance.async_session_factory")
    def test_tolerance_clamped_low(self, mock_factory):
        """Extreme skip rate + zero variety -> tolerance clamped to 0.5."""
        fake_row = self._make_fake_row(200, 200, 0)
        mock_exec = MagicMock()
        mock_exec.fetchone.return_value = fake_row
        mock_session = AsyncMock()
        mock_session.__aenter__.return_value.execute = AsyncMock(return_value=mock_exec)
        mock_session.__aenter__.return_value.commit = AsyncMock()
        mock_factory.return_value = mock_session

        from spotify_ai.ai.tolerance import compute_tolerance

        async def run():
            tolerance, debug = await compute_tolerance(session_id="test3")
            assert tolerance == 0.5
            assert debug["skip_rate"] == 1.0

        import asyncio

        asyncio.run(run())

    @patch("spotify_ai.ai.tolerance.async_session_factory")
    def test_tolerance_clamped_high(self, mock_factory):
        """Low skip rate + very high variety -> tolerance may reach ~1.28."""
        fake_row = self._make_fake_row(0, 200, 190)
        mock_exec = MagicMock()
        mock_exec.fetchone.return_value = fake_row
        mock_session = AsyncMock()
        mock_session.__aenter__.return_value.execute = AsyncMock(return_value=mock_exec)
        mock_session.__aenter__.return_value.commit = AsyncMock()
        mock_factory.return_value = mock_session

        from spotify_ai.ai.tolerance import compute_tolerance

        async def run():
            tolerance, debug = await compute_tolerance(session_id="test4")
            # base = 1.0, variety_rate = 0.95, variety_boost = 0.285
            # total = 1.285
            assert tolerance == 1.285
            assert debug["variety_boost"] == 0.285

        import asyncio

        asyncio.run(run())

    @patch("spotify_ai.ai.tolerance.async_session_factory")
    def test_zero_plays_does_not_divide_by_zero(self, mock_factory):
        """No listening history -> skip_rate=0, distinct=0 -> neutral tolerance."""
        fake_row = self._make_fake_row(0, 0, 0)
        mock_exec = MagicMock()
        mock_exec.fetchone.return_value = fake_row
        mock_session = AsyncMock()
        mock_session.__aenter__.return_value.execute = AsyncMock(return_value=mock_exec)
        mock_session.__aenter__.return_value.commit = AsyncMock()
        mock_factory.return_value = mock_session

        from spotify_ai.ai.tolerance import compute_tolerance

        async def run():
            tolerance, debug = await compute_tolerance(session_id="test5")
            assert tolerance == 1.0
            assert debug["skip_rate"] == 0.0
            assert debug["total_count"] == 0

        import asyncio

        asyncio.run(run())

    @patch("spotify_ai.ai.tolerance.async_session_factory")
    def test_cache_returns_cached_value(self, mock_factory):
        """Second call within TTL returns cached result without DB query."""
        from spotify_ai.ai.tolerance import _invalidate_cache, compute_tolerance

        _invalidate_cache()

        fake_row = self._make_fake_row(10, 100, 30)
        mock_exec = MagicMock()
        mock_exec.fetchone.return_value = fake_row
        mock_session = AsyncMock()
        mock_session.__aenter__.return_value.execute = AsyncMock(return_value=mock_exec)
        mock_session.__aenter__.return_value.commit = AsyncMock()
        mock_factory.return_value = mock_session

        async def run():
            t1, d1 = await compute_tolerance(session_id="test_cache")
            # Swap mock data — cache should prevent a second query
            fake_row2 = self._make_fake_row(50, 100, 5)
            mock_exec2 = MagicMock()
            mock_exec2.fetchone.return_value = fake_row2
            mock_session2 = AsyncMock()
            mock_session2.__aenter__.return_value.execute = AsyncMock(
                return_value=mock_exec2
            )
            mock_session2.__aenter__.return_value.commit = AsyncMock()
            mock_factory.return_value = mock_session2
            t2, d2 = await compute_tolerance(session_id="test_cache")
            assert t1 == t2
            assert d1["skip_rate"] == d2["skip_rate"]

        import asyncio

        asyncio.run(run())

    @patch("spotify_ai.ai.tolerance.async_session_factory")
    def test_missing_row_returns_none_defaults(self, mock_factory):
        """If the row is None (no table), count defaults to 0."""
        from spotify_ai.ai.tolerance import compute_tolerance

        mock_exec = MagicMock()
        mock_exec.fetchone.return_value = None
        mock_session = AsyncMock()
        mock_session.__aenter__.return_value.execute = AsyncMock(return_value=mock_exec)
        mock_session.__aenter__.return_value.commit = AsyncMock()
        mock_factory.return_value = mock_session

        async def run():
            tolerance, debug = await compute_tolerance(session_id="test_none")
            assert tolerance == 1.0
            assert debug["skip_rate"] == 0.0
            assert debug["total_count"] == 0

        import asyncio

        asyncio.run(run())
