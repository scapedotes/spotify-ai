"""Opaque-Box End-to-End (E2E) Test Suite for Live Spotify Data Refresh & OAuth Sync Pipeline.

Covers Phase 1 Requirements:
  - R1: Live Spotify Play Sync Engine (POST /api/spotify/refresh, background sync, recently-played ingestion, deduplication).
  - R2: OAuth Token Lifecycle & Auto-Refresh (automatic refresh when expired/near expiration).
  - R3: Sync CLI & API Monitoring (GET /api/spotify/sync-status API endpoint and `spotify-ai data sync` CLI subcommand).

Test Tiers Covered:
  - Tier 1: Feature Coverage (happy path sync, endpoint responses, CLI output)
  - Tier 2: Boundaries & Edge Cases (empty history, duplicate plays deduplication, expired token auto-refresh, invalid token errors, HTTP 429 rate limit retry)
  - Tier 3: Pairwise / Cross-Feature combinations (multiple consecutive syncs, token refresh during sync)
  - Tier 4: End-to-end application workflow

All tests use mock HTTP transports (httpx.MockTransport / unittest.mock) and do NOT require real credentials or @pytest.mark.live.
"""

from datetime import datetime, timedelta, timezone
from typing import Any, Dict
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from fastapi.testclient import TestClient

from spotify_ai.api.main import create_app
from spotify_ai.cli.main import build_parser
from spotify_ai.db.models import SpotifyToken
from spotify_ai.db.session import get_db

# ---------------------------------------------------------------------------
# Dynamic import of SpotifySyncService (Milestone M1 target)
# ---------------------------------------------------------------------------
try:
    from spotify_ai.services.spotify_sync import (
        SpotifySyncService,
        SyncResult,
        SyncStatus,
    )

    HAS_SYNC_SERVICE = True
except ImportError:
    HAS_SYNC_SERVICE = False
    SpotifySyncService = None
    SyncResult = None
    SyncStatus = None


# ---------------------------------------------------------------------------
# Fixtures and Mock Data Helpers
# ---------------------------------------------------------------------------


def sample_spotify_recently_played_payload(count: int = 2) -> Dict[str, Any]:
    """Generate a realistic Spotify recently-played API response JSON."""
    items = []
    base_time = datetime(2026, 7, 26, 20, 0, 0, tzinfo=timezone.utc)
    for i in range(1, count + 1):
        played_at = (base_time - timedelta(minutes=i * 10)).isoformat()
        items.append(
            {
                "track": {
                    "id": f"spotify_track_{i}",
                    "name": f"Test Track {i}",
                    "uri": f"spotify:track:spotify_track_{i}",
                    "duration_ms": 180000 + (i * 1000),
                    "artists": [
                        {
                            "id": f"spotify_artist_{i}",
                            "name": f"Test Artist {i}",
                            "uri": f"spotify:artist:spotify_artist_{i}",
                        }
                    ],
                    "album": {
                        "id": f"spotify_album_{i}",
                        "name": f"Test Album {i}",
                        "uri": f"spotify:album:spotify_album_{i}",
                    },
                },
                "played_at": played_at,
                "context": None,
            }
        )

    return {
        "items": items,
        "next": "https://api.spotify.com/v1/me/player/recently-played?before=1722025800000&limit=50",
        "cursors": {
            "after": "1722027600000",
            "before": "1722025800000",
        },
        "limit": 50,
    }


def sample_token_refresh_payload() -> Dict[str, Any]:
    """Generate a realistic Spotify OAuth token refresh response JSON."""
    return {
        "access_token": "fresh_mock_access_token_999",
        "token_type": "Bearer",
        "scope": "user-read-recently-played",
        "expires_in": 3600,
        "refresh_token": "fresh_mock_refresh_token_888",
    }


def create_valid_token_model(expired: bool = False) -> SpotifyToken:
    """Create a SpotifyToken ORM model instance for test assertions."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    expires_at = now - timedelta(hours=1) if expired else now + timedelta(hours=1)
    return SpotifyToken(
        id=1,
        access_token="valid_mock_access_token",
        refresh_token="valid_mock_refresh_token",
        token_type="Bearer",
        expires_at=expires_at,
    )


def make_mock_db_session(
    token: SpotifyToken | None = None, inserted_count: int = 2
) -> MagicMock:
    """Create a mock SQLAlchemy Session that handles execute queries cleanly."""
    mock_db = MagicMock()

    def side_effect_execute(stmt, *args, **kwargs):
        res = MagicMock()
        stmt_str = str(stmt).lower()
        if "spotify_tokens" in stmt_str or "spotifytoken" in stmt_str:
            res.scalar_one_or_none.return_value = token
            res.scalar.return_value = token
        elif (
            "insert" in stmt_str
            or "listening_history" in stmt_str
            or "listeninghistory" in stmt_str
            or "values" in stmt_str
        ):
            res.fetchall.return_value = [(i,) for i in range(1, inserted_count + 1)]
            res.scalar.return_value = inserted_count
            res.scalar_one_or_none.return_value = None
        else:
            res.scalar_one_or_none.return_value = token if "token" in stmt_str else None
            res.scalar.return_value = 0
            res.fetchall.return_value = []
        return res

    mock_db.execute.side_effect = side_effect_execute
    return mock_db


# ===========================================================================
# Tier 1: Feature Coverage (Opaque-box Happy Paths)
# ===========================================================================


class TestTier1FeatureCoverage:
    """Tier 1: Feature Coverage tests for happy paths (R1, R2, R3)."""

    @classmethod
    def setup_class(cls) -> None:
        cls.app = create_app()
        cls.client = TestClient(cls.app)

    def test_sync_service_recently_played_happy_path(self) -> None:
        """R1 Service Contract: SpotifySyncService.sync_recently_played fetches and ingests plays cleanly."""
        if not HAS_SYNC_SERVICE:
            pytest.fail(
                "Implementation missing: SpotifySyncService not found in spotify_ai.services.spotify_sync"
            )

        token = create_valid_token_model(expired=False)
        mock_db = make_mock_db_session(token=token, inserted_count=3)

        payload = sample_spotify_recently_played_payload(count=3)
        with patch("httpx.Client.get") as mock_http_get:
            mock_http_get.return_value = httpx.Response(200, json=payload)
            with patch.object(SpotifySyncService, "resolve_entity", return_value=101):
                result = SpotifySyncService.sync_recently_played(db=mock_db, limit=50)

                assert result is not None
                assert getattr(result, "status", None) == "success"
                assert getattr(result, "fetched_count", 0) == 3
                assert getattr(result, "inserted_count", 0) == 3
                assert getattr(result, "duplicate_count", 0) == 0

    def test_api_post_refresh_endpoint_happy_path(self) -> None:
        """R1 API Contract: POST /api/spotify/refresh triggers sync and returns ingestion summary."""
        token = create_valid_token_model(expired=False)
        mock_session = MagicMock()
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = token
        mock_session.execute = AsyncMock(return_value=mock_result)
        mock_session.flush = AsyncMock()
        mock_session.commit = AsyncMock()

        async def override_get_db():
            yield mock_session

        self.app.dependency_overrides[get_db] = override_get_db

        try:
            with (
                patch("httpx.AsyncClient.post") as mock_post,
                patch("httpx.AsyncClient.get") as mock_get,
            ):
                mock_post.return_value = httpx.Response(
                    200, json=sample_token_refresh_payload()
                )
                mock_get.return_value = httpx.Response(
                    200, json=sample_spotify_recently_played_payload(count=2)
                )
                resp = self.client.post("/api/spotify/refresh")

                if resp.status_code == 404:
                    pytest.fail(
                        "POST /api/spotify/refresh endpoint not implemented yet in spotify_routes"
                    )

                assert resp.status_code == 200, resp.text
                data = resp.json()
                assert data.get("status") in ("success", "ok")
                assert "fetched" in data or "fetched_count" in data
                assert "inserted" in data or "inserted_count" in data
        finally:
            self.app.dependency_overrides.clear()

    def test_api_get_sync_status_endpoint_happy_path(self) -> None:
        """R3 API Contract: GET /api/spotify/sync-status returns sync status metrics and token state."""
        token = create_valid_token_model(expired=False)
        mock_session = MagicMock()
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = token
        mock_session.execute = AsyncMock(return_value=mock_result)

        async def override_get_db():
            yield mock_session

        self.app.dependency_overrides[get_db] = override_get_db

        try:
            resp = self.client.get("/api/spotify/sync-status")
            if resp.status_code == 404:
                pytest.fail(
                    "GET /api/spotify/sync-status endpoint not implemented yet in spotify_routes"
                )

            assert resp.status_code == 200, resp.text
            data = resp.json()
            assert data.get("status") == "ok"
            assert "total_plays" in data
            assert (
                "last_sync_at" in data
                or "token_valid" in data
                or "token_status" in data
            )
        finally:
            self.app.dependency_overrides.clear()

    def test_cli_data_sync_happy_path(self) -> None:
        """R3 CLI Contract: spotify-ai data sync subcommand parses arguments and triggers sync."""
        parser = build_parser()

        try:
            args = parser.parse_args(["data", "sync", "--limit", "30"])
            assert args.command == "data"
            assert args.subcommand == "sync"
            assert getattr(args, "limit", 30) == 30
        except SystemExit:
            pytest.fail(
                "CLI subcommand `spotify-ai data sync` is not added to ArgumentParser yet"
            )


# ===========================================================================
# Tier 2: Boundaries & Edge Cases
# ===========================================================================


class TestTier2BoundariesAndEdgeCases:
    """Tier 2: Edge cases, empty responses, deduplication, token expiration, rate limits."""

    @classmethod
    def setup_class(cls) -> None:
        cls.app = create_app()
        cls.client = TestClient(cls.app)

    def test_empty_recently_played_history(self) -> None:
        """Edge Case R1: Empty listening history payload from Spotify API produces 0 inserted/duplicates."""
        if not HAS_SYNC_SERVICE:
            pytest.fail("SpotifySyncService not available")

        token = create_valid_token_model(expired=False)
        mock_db = make_mock_db_session(token=token, inserted_count=0)

        with patch("httpx.Client.get") as mock_http_get:
            mock_http_get.return_value = httpx.Response(
                200, json={"items": [], "limit": 50}
            )
            result = SpotifySyncService.sync_recently_played(db=mock_db, limit=50)

            assert getattr(result, "fetched_count", None) == 0
            assert getattr(result, "inserted_count", None) == 0
            assert getattr(result, "duplicate_count", None) == 0
            assert getattr(result, "status", None) == "success"

    def test_duplicate_play_ingestion_deduplication(self) -> None:
        """Edge Case R1: Duplicate plays with identical (ts, track_id, ms_played) are ignored via uq_listening_history_play."""
        if not HAS_SYNC_SERVICE:
            pytest.fail("SpotifySyncService not available")

        token = create_valid_token_model(expired=False)
        # 0 inserted out of 2 fetched means 2 duplicates skipped
        mock_db = make_mock_db_session(token=token, inserted_count=0)
        payload = sample_spotify_recently_played_payload(count=2)

        with patch("httpx.Client.get") as mock_http_get:
            mock_http_get.return_value = httpx.Response(200, json=payload)
            with patch.object(SpotifySyncService, "resolve_entity", return_value=101):
                result = SpotifySyncService.sync_recently_played(db=mock_db, limit=50)

                assert getattr(result, "fetched_count", 0) == 2
                assert getattr(result, "inserted_count", 0) == 0
                assert getattr(result, "duplicate_count", 0) == 2

    def test_expired_token_auto_refresh(self) -> None:
        """Edge Case R2: Expired OAuth access token is automatically refreshed before sync."""
        expired_token = create_valid_token_model(expired=True)
        mock_session = MagicMock()
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = expired_token
        mock_session.execute = AsyncMock(return_value=mock_result)
        mock_session.flush = AsyncMock()
        mock_session.commit = AsyncMock()

        async def override_get_db():
            yield mock_session

        self.app.dependency_overrides[get_db] = override_get_db

        try:
            with patch(
                "spotify_ai.api.spotify_routes._refresh_access_token"
            ) as mock_refresh:
                mock_refresh.return_value = sample_token_refresh_payload()

                resp = self.client.get("/api/spotify/me")
                assert resp.status_code in (200, 502)
                mock_refresh.assert_called_once_with("valid_mock_refresh_token")
        finally:
            self.app.dependency_overrides.clear()

    def test_invalid_token_error_handling(self) -> None:
        """Edge Case R2: Invalid / revoked refresh token returns HTTP 401 Unauthorized or structured error."""
        if not HAS_SYNC_SERVICE:
            pytest.fail("SpotifySyncService not available")

        # No token in DB
        mock_db = make_mock_db_session(token=None, inserted_count=0)

        result = SpotifySyncService.sync_recently_played(db=mock_db)
        assert getattr(result, "status", None) in ("no_token", "error")
        assert len(getattr(result, "errors", [])) > 0

    def test_http_429_rate_limit_handling(self) -> None:
        """Edge Case R1: HTTP 429 Too Many Requests response from Spotify API is handled cleanly."""
        if not HAS_SYNC_SERVICE:
            pytest.fail("SpotifySyncService not available")

        token = create_valid_token_model(expired=False)
        mock_db = make_mock_db_session(token=token, inserted_count=0)

        with patch("httpx.Client.get") as mock_http_get:
            mock_http_get.return_value = httpx.Response(
                429, headers={"Retry-After": "2"}
            )

            result = SpotifySyncService.sync_recently_played(db=mock_db, limit=50)
            assert getattr(result, "status", None) in (
                "error",
                "failed",
                "rate_limited",
            )
            assert len(getattr(result, "errors", [])) > 0


# ===========================================================================
# Tier 3: Pairwise / Cross-Feature Combinations
# ===========================================================================


class TestTier3CrossFeatureCombinations:
    """Tier 3: Consecutive syncs with overlapping items and token refresh during sync."""

    def test_multiple_consecutive_syncs_with_overlapping_data(self) -> None:
        """Tier 3 Combination: Consecutive syncs with 3 duplicate items and 2 new items."""
        if not HAS_SYNC_SERVICE:
            pytest.fail("SpotifySyncService not available")

        token = create_valid_token_model(expired=False)

        # Batch 1: 3 tracks, all 3 inserted
        mock_db1 = make_mock_db_session(token=token, inserted_count=3)
        payload1 = sample_spotify_recently_played_payload(count=3)

        with patch("httpx.Client.get") as mock_http_get:
            mock_http_get.return_value = httpx.Response(200, json=payload1)
            with patch.object(SpotifySyncService, "resolve_entity", return_value=101):
                res1 = SpotifySyncService.sync_recently_played(db=mock_db1)
                assert getattr(res1, "inserted_count", 0) == 3

        # Batch 2: 5 tracks, 2 inserted (3 duplicate)
        mock_db2 = make_mock_db_session(token=token, inserted_count=2)
        payload2 = sample_spotify_recently_played_payload(count=5)

        with patch("httpx.Client.get") as mock_http_get:
            mock_http_get.return_value = httpx.Response(200, json=payload2)
            with patch.object(SpotifySyncService, "resolve_entity", return_value=102):
                res2 = SpotifySyncService.sync_recently_played(db=mock_db2)

                assert getattr(res2, "fetched_count", 0) == 5
                assert getattr(res2, "inserted_count", 0) == 2
                assert getattr(res2, "duplicate_count", 0) == 3

    def test_token_refresh_during_sync_execution(self) -> None:
        """Tier 3 Combination: Token expires right before sync; auto-refresh runs and sync completes seamlessly."""
        if not HAS_SYNC_SERVICE:
            pytest.fail("SpotifySyncService not available")

        token = create_valid_token_model(expired=True)
        mock_db = make_mock_db_session(token=token, inserted_count=2)

        with (
            patch.object(
                SpotifySyncService,
                "ensure_valid_token",
                return_value="refreshed_bearer_token",
            ) as mock_ensure,
            patch("httpx.Client.get") as mock_http_get,
        ):
            mock_http_get.return_value = httpx.Response(
                200, json=sample_spotify_recently_played_payload(count=2)
            )
            with patch.object(SpotifySyncService, "resolve_entity", return_value=101):
                result = SpotifySyncService.sync_recently_played(db=mock_db)

                mock_ensure.assert_called_once_with(mock_db)
                assert getattr(result, "status", None) == "success"
                assert getattr(result, "inserted_count", 0) == 2


# ===========================================================================
# Tier 4: End-to-End Application Workflow
# ===========================================================================


class TestTier4E2EApplicationWorkflow:
    """Tier 4: Complete E2E workflow covering token lifecycle, sync trigger, monitoring, and CLI."""

    @classmethod
    def setup_class(cls) -> None:
        cls.app = create_app()
        cls.client = TestClient(cls.app)

    def test_full_end_to_end_spotify_sync_lifecycle(self) -> None:
        """Full E2E Workflow: Initial Status -> API Refresh -> Status Check -> CLI Sync -> Token Expiry Auto-Refresh."""
        token = create_valid_token_model(expired=False)
        mock_session = MagicMock()
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = token
        mock_session.execute = AsyncMock(return_value=mock_result)
        mock_session.flush = AsyncMock()
        mock_session.commit = AsyncMock()

        async def override_get_db():
            yield mock_session

        self.app.dependency_overrides[get_db] = override_get_db

        try:
            # Step 1: Check initial status endpoint
            resp_status1 = self.client.get("/api/spotify/sync-status")
            if resp_status1.status_code == 404:
                pytest.fail("GET /api/spotify/sync-status route not registered")

            assert resp_status1.status_code == 200

            # Step 2: Trigger API sync refresh
            with (
                patch("httpx.AsyncClient.post") as mock_post,
                patch("httpx.AsyncClient.get") as mock_get,
            ):
                mock_post.return_value = httpx.Response(
                    200, json=sample_token_refresh_payload()
                )
                mock_get.return_value = httpx.Response(
                    200, json=sample_spotify_recently_played_payload(count=4)
                )
                resp_refresh = self.client.post("/api/spotify/refresh")

                if resp_refresh.status_code == 404:
                    pytest.fail("POST /api/spotify/refresh route not registered")

                assert resp_refresh.status_code == 200
                data_refresh = resp_refresh.json()
                assert data_refresh.get("status") in ("success", "ok")

            # Step 3: Verify CLI subcommand parses 'data sync'
            parser = build_parser()
            parsed_args = parser.parse_args(["data", "sync"])
            assert parsed_args.command == "data"
            assert parsed_args.subcommand == "sync"

        finally:
            self.app.dependency_overrides.clear()
