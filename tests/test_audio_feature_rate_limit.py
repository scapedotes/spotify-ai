"""Tests for Spotify API rate limiting in AudioFeatureService."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import httpx
from spotify_ai.enrichment.audio_feature_service import AudioFeatureService


class TestAudioFeatureRateLimiting:
    """Verify rate limiting is applied to Spotify API calls."""

    def test_rate_limiter_semaphore_exists(self):
        """AudioFeatureService has a rate limit semaphore."""
        svc = AudioFeatureService()
        assert hasattr(svc, "_rate_limit_semaphore")
        assert isinstance(svc._rate_limit_semaphore, asyncio.Semaphore)

    def test_rate_limiter_initial_timestamp(self):
        """last_request_time starts at 0.0."""
        svc = AudioFeatureService()
        assert svc._last_request_time == 0.0

    def test_throttle_first_call_passes_immediately(self):
        """The first throttle call should not sleep (no prior request)."""

        async def run():
            svc = AudioFeatureService()
            import time

            start = time.monotonic()
            await svc._throttle_spotify_api()
            elapsed = time.monotonic() - start
            # Should be near-instant (much less than minimum interval of ~0.25s)
            assert elapsed < 0.1

        asyncio.run(run())

    def test_throttle_updates_last_request_time(self):
        """Throttle call updates last_request_time."""

        async def run():
            svc = AudioFeatureService()

            before = svc._last_request_time
            await svc._throttle_spotify_api()
            assert svc._last_request_time >= before
            assert svc._last_request_time > 0.0

        asyncio.run(run())

    def test_rate_limit_applied_in_fetch_loop(self, monkeypatch):
        """fetch_audio_features_spotify calls throttle before each batch.

        With 250 track IDs and batch size of 100, there should be
        3 batch requests -> 3 throttle calls.
        """

        async def run():
            mock_client = AsyncMock(spec=httpx.AsyncClient)
            mock_resp = MagicMock()
            mock_resp.status_code = 200

            # Return empty audio_features for all calls
            def json_side_effect():
                return {"audio_features": [None, None, None]}

            mock_resp.json = json_side_effect
            mock_client.request.return_value = mock_resp

            svc = AudioFeatureService(http_client=mock_client)

            # Track throttle calls
            throttle_count = 0
            original_throttle = svc._throttle_spotify_api

            async def counting_throttle():
                nonlocal throttle_count
                throttle_count += 1
                await original_throttle()

            monkeypatch.setattr(svc, "_throttle_spotify_api", counting_throttle)

            track_ids = [f"spotify:track:{str(i).zfill(22)}" for i in range(250)]
            await svc.fetch_audio_features_spotify("test-token", track_ids)

            assert throttle_count == 3  # 3 batches: 0-99, 100-199, 200-249

        asyncio.run(run())

    def test_empty_track_ids_skips_rate_limit(self, monkeypatch):
        """No throttle call when track_ids is empty."""

        async def run():
            svc = AudioFeatureService()
            throttle_called = False

            async def tracking_throttle():
                nonlocal throttle_called
                throttle_called = True

            monkeypatch.setattr(svc, "_throttle_spotify_api", tracking_throttle)

            result = await svc.fetch_audio_features_spotify("token", [])
            assert not throttle_called
            assert result == {}

        asyncio.run(run())

    def test_no_token_skips_rate_limit(self, monkeypatch):
        """No throttle call when spotify_token is empty."""

        async def run():
            svc = AudioFeatureService()
            throttle_called = False

            async def tracking_throttle():
                nonlocal throttle_called
                throttle_called = True

            monkeypatch.setattr(svc, "_throttle_spotify_api", tracking_throttle)

            await svc.fetch_audio_features_spotify("", ["track1"])
            assert not throttle_called

        asyncio.run(run())
